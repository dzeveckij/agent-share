"""Discover, toggle, remove and share MCP servers, skills, agents and plugins
across Claude Code, Codex, Antigravity (agy), Pi and the CLIs described by the
FileHarness subclasses.

Every resource is a plain dict:

    id, cliId, cliLabel, kind, name, enabled, scope, path, realPath, openPath,
    linked, details, control

`control` describes how the owning harness stores the resource, which decides how
it is toggled and removed:

    stash          a file, folder or config entry with no native on/off switch;
                   disabling moves it into ~/.agent-share/stash
    stashed        a resource currently parked in the stash
    json-mcp       an MCP entry in a JSON file (flag: "enabled", "disabled" or None)
    toml-mcp       a Codex or Grok Build [mcp_servers.<name>] table
    codex-skill    a Codex skill, toggled via [[skills.config]]
    codex-plugin   a Codex plugin, toggled via [plugins."name@marketplace"]
    pi-skill       a Pi skill, toggled via "-<path>" in settings.json "skills"
    pi-package     a Pi package from settings.json "packages"
    agy-plugin     an Antigravity plugin, toggled in ~/.gemini/config/config.json
    claude-plugin  a Claude Code plugin, managed through `claude plugin ...`
    skill-list     a skill switched off by listing its name in the CLI's settings
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .utils import (
    ConfigError,
    compact_path,
    dump_toml,
    edit_toml_file,
    expand_user,
    frontmatter_name,
    is_dir,
    is_within,
    name_from_path,
    parse_frontmatter,
    read_json,
    read_toml,
    remove_path,
    render_frontmatter,
    scandir,
    toml_text_append,
    toml_text_drop_key,
    toml_text_remove,
    toml_text_set,
    toml_value,
    update_json,
    write_json,
    write_text_atomic,
)

KINDS = ["mcp", "skill", "agent", "plugin"]
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
COPY_IGNORE = shutil.ignore_patterns(".git", "node_modules", ".in_use", ".DS_Store", "__pycache__")


class ActionError(Exception):
    pass


class Context:
    def __init__(self, options: Optional[dict] = None):
        opts = options or {}
        self.home = os.path.abspath(opts.get("homeDir") or os.path.expanduser("~"))
        self.cwd = os.path.abspath(opts.get("cwd") or os.getcwd())
        self.app_dir = opts.get("appDir") or os.path.join(self.home, ".agent-share")
        self.use_cli = opts.get("useCli", True)
        self.runner: Callable[..., subprocess.CompletedProcess] = opts.get("runner") or _run

    def h(self, *parts) -> str:
        return os.path.join(self.home, *parts)

    def p(self, *parts) -> str:
        return os.path.join(self.cwd, *parts)

    @property
    def has_project(self) -> bool:
        return self.cwd != self.home

    def project_dirs(self) -> List[str]:
        """cwd and its ancestors up to the repository root (or just cwd)."""
        if not self.has_project:
            return []
        dirs, cur = [], self.cwd
        while True:
            dirs.append(cur)
            if os.path.exists(os.path.join(cur, ".git")):
                return dirs
            parent = os.path.dirname(cur)
            if parent == cur or parent == self.home:
                return [self.cwd]
            cur = parent

    def short(self, path: str) -> str:
        return compact_path(path, self.home)

    def which(self, tool: str) -> Optional[str]:
        return shutil.which(tool) if self.use_cli else None


def _run(cmd: List[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def run_cli(ctx: Context, cmd: List[str], timeout: int = 60) -> str:
    try:
        proc = ctx.runner(cmd, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ActionError(f"`{' '.join(cmd[:3])}` failed: {err}")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise ActionError(f"`{' '.join(cmd[:3])}` failed: {detail[-1] if detail else proc.returncode}")
    return proc.stdout


def make_resource(cli: "Harness", kind: str, name: str, path: str, scope: str, control: dict, **extra) -> dict:
    real = os.path.realpath(path) if os.path.exists(path) else path
    res = {
        "id": f"{cli.id}:{kind}:{scope}:{name}:{path}",
        "cliId": cli.id,
        "cliLabel": cli.label,
        "kind": kind,
        "name": name,
        "enabled": True,
        "scope": scope,
        "path": path,
        "realPath": real,
        "openPath": path,
        "linked": os.path.islink(path),
        "details": {},
        "control": control,
    }
    res.update(extra)
    return res


def via_link(root: str, path: str) -> bool:
    parent = os.path.dirname(path)
    while parent != root and is_within(parent, root):
        if os.path.islink(parent):
            return True
        parent = os.path.dirname(parent)
    return False


def check_not_via_link(ctx: "Context", res: dict, action: str):
    if res.get("viaLink"):
        raise ActionError(f"{res['name']} sits inside a symlinked folder; {action} the link at {ctx.short(os.path.dirname(res['path']))} instead")


def skill_md(path: str) -> str:
    return os.path.join(path, "SKILL.md") if is_dir(path) else path


def find_skill_dirs(root: str, recursive: bool, root_markdown: bool = False) -> List[str]:
    """Skill folders (containing SKILL.md) under root. Symlinked folders are followed."""
    found: List[str] = []
    seen: set = set()

    def walk(directory: str, depth: int):
        for entry in scandir(directory):
            if entry.name.startswith(".") or entry.name in SKIP_DIRS:
                continue
            path = entry.path
            if is_dir(path):
                real = os.path.realpath(path)
                if real in seen:
                    continue
                seen.add(real)
                if os.path.isfile(os.path.join(path, "SKILL.md")):
                    found.append(path)
                elif recursive and depth < 6:
                    walk(path, depth + 1)
            elif root_markdown and depth == 0 and entry.name.endswith(".md") and entry.is_file():
                found.append(path)

    if is_dir(root):
        walk(root, 0)
    return found


def skill_name(path: str) -> str:
    return frontmatter_name(skill_md(path)) or name_from_path(path)


def find_files(root: str, suffixes: Tuple[str, ...], recursive: bool = True) -> List[str]:
    out: List[str] = []
    for entry in scandir(root):
        if entry.name.startswith(".") or entry.name in SKIP_DIRS:
            continue
        if entry.is_file() and entry.name.endswith(suffixes):
            out.append(entry.path)
        elif recursive and is_dir(entry.path):
            out.extend(find_files(entry.path, suffixes, recursive))
    return out


def get_in(data: Any, key_path: List[str]) -> Any:
    for key in key_path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


_ENV_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_BEARER_REF = re.compile(r"^Bearer \$\{([A-Za-z_][A-Za-z0-9_]*)\}$")


_FOREIGN_ENV_REF = re.compile(r"\$?\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
_UPPER_ENV_REF = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")
ENV_STYLES = {
    **dict.fromkeys(("cursor", "windsurf", "cline", "devin", "vscode"), "${env:%s}"),
    **dict.fromkeys(("opencode", "kilo"), "{env:%s}"),
}
TRANSPORT_NAMES = {
    **dict.fromkeys(("copilot", "droid", "crush", "vscode", "augment"), ("type", "stdio", "http", "sse")),
    **dict.fromkeys(("devin", "kimi"), ("transport", "stdio", "http", "sse")),
    **dict.fromkeys(("opencode", "kilo"), ("type", "local", "remote", "remote")),
    "cline": ("type", "stdio", "streamableHttp", "sse"),
    "gemini": ("type", None, "http", "sse"),
    "openclaw": ("transport", None, "streamable-http", "sse"),
}


def _sub_refs(pattern: "re.Pattern", style: str, value: Any) -> Any:
    return json.loads(pattern.sub(lambda m: style % m.group(1), json.dumps(value)))


def mcp_common(cfg: Any, source: str = "") -> dict:
    """Normalize an MCP server entry from any harness into a common shape."""
    if not isinstance(cfg, dict):
        raise ActionError("MCP entry is not an object")
    cfg = _sub_refs(_FOREIGN_ENV_REF, "${%s}", cfg)
    out: Dict[str, Any] = {}
    url = cfg.get("url") or cfg.get("serverUrl") or cfg.get("httpUrl")
    if cfg.get("command"):
        command, env = cfg["command"], cfg.get("env") or cfg.get("environment")
        words = command if isinstance(command, list) else [command]
        out["transport"] = "stdio"
        out["command"] = words[0]
        args = words[1:] + list(cfg.get("args") or [])
        if args:
            out["args"] = [str(a) for a in args]
        if env:
            out["env"] = {str(k): str(v) for k, v in env.items()}
        if cfg.get("cwd"):
            out["cwd"] = cfg["cwd"]
    elif url:
        sse = "sse" in (cfg.get("type"), cfg.get("transport")) or (source == "qwen" and not cfg.get("httpUrl"))
        out["transport"] = "sse" if sse else "http"
        out["url"] = url
        headers = dict(cfg.get("headers") or cfg.get("http_headers") or {})
        for header, var in (cfg.get("env_http_headers") or {}).items():
            headers[header] = "${" + var + "}"
        bearer = cfg.get("bearer_token_env_var") or cfg.get("bearerTokenEnvVar")
        if bearer:
            headers["Authorization"] = "Bearer ${" + bearer + "}"
        if headers:
            out["headers"] = {str(k): str(v) for k, v in headers.items()}
    else:
        raise ActionError("MCP entry has neither `command` nor `url`")
    if cfg.get("description"):
        out["description"] = cfg["description"]
    return out


def mcp_render(common: dict, target: str) -> dict:
    """Render a common MCP entry in the target harness's dialect."""
    stdio = common["transport"] == "stdio"
    if target == "codex":
        if stdio:
            out = {"command": common["command"]}
            for key in ("args", "env", "cwd"):
                if common.get(key):
                    out[key] = common[key]
            return out
        out = {"url": common["url"]}
        headers = dict(common.get("headers") or {})
        auth = headers.get("Authorization", "")
        if (m := _BEARER_REF.match(auth)):
            out["bearer_token_env_var"] = m.group(1)
            headers.pop("Authorization")
        env_headers = {k: _ENV_REF.match(v).group(1) for k, v in headers.items() if _ENV_REF.match(v)}
        static = {k: v for k, v in headers.items() if k not in env_headers}
        if static:
            out["http_headers"] = static
        if env_headers:
            out["env_http_headers"] = env_headers
        return out
    if target == "claude":
        if stdio:
            out = {"type": "stdio", "command": common["command"], "args": common.get("args", []), "env": common.get("env", {})}
            if common.get("cwd"):
                out["cwd"] = common["cwd"]
            return out
        out = {"type": common["transport"], "url": common["url"]}
        if common.get("headers"):
            out["headers"] = common["headers"]
        return out
    out = {k: common[k] for k in ("command", "args", "env", "cwd", "url", "headers") if common.get(k)}
    if target == "pi" and common.get("description"):
        out["description"] = common["description"]
    key, *names = TRANSPORT_NAMES.get(target, ("", None, None, None))
    name = names[("stdio", "http", "sse").index(common["transport"])]
    if name:
        out = {key: name, **out}
    if target in ("opencode", "kilo") and stdio:
        out["command"] = [out["command"], *out.pop("args", [])]
        if "env" in out:
            out["environment"] = out.pop("env")
    elif target == "copilot":
        out["tools"] = ["*"]
    elif target == "zed":
        out["source"] = "custom"
    elif target == "windsurf" and not stdio:
        out["serverUrl"] = out.pop("url")
    elif target == "qwen" and common["transport"] == "http":
        out["httpUrl"] = out.pop("url")
    elif target == "kimi" and (m := _BEARER_REF.match(out.get("headers", {}).get("Authorization", ""))):
        out["bearerTokenEnvVar"] = m.group(1)
        out["headers"] = {k: v for k, v in out["headers"].items() if k != "Authorization"}
        if not out["headers"]:
            del out["headers"]
    return _sub_refs(_UPPER_ENV_REF, ENV_STYLES[target], out) if target in ENV_STYLES else out


AGY_TOOL_MAP = {
    "Read": ["read_file"], "Glob": ["read_file"], "Grep": ["read_file"], "LS": ["read_file"],
    "Edit": ["edit_file"], "MultiEdit": ["edit_file"], "Write": ["write_file"],
    "Bash": ["run_command", "manage_task"], "WebSearch": ["search_web"], "WebFetch": ["search_web"],
}
WRITE_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit", "Bash"}
AGY_ALL_TOOLS = ["read_file", "edit_file", "write_file", "run_command", "manage_task", "search_web"]


def agent_common(path: str) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith(".toml"):
        data = read_toml(path)
        return {
            "name": data.get("name") or name_from_path(path),
            "description": data.get("description", ""),
            "prompt": data.get("developer_instructions", ""),
            "tools": None,
        }
    fields, body = parse_frontmatter(text)
    tools = fields.get("tools")
    if isinstance(tools, str):
        tools = [t.strip() for t in tools.split(",") if t.strip()]
    return {
        "name": str(fields.get("name") or name_from_path(path)),
        "description": str(fields.get("description", "")),
        "prompt": body.strip(),
        "tools": tools or None,
    }


def toml_multiline(text: str) -> str:
    if "'''" not in text:
        return "'''\n" + text + "\n'''"
    return json.dumps(text, ensure_ascii=False)


def agent_render(common: dict, target: str) -> Tuple[str, str]:
    """Return (file extension, file content) for the target harness."""
    name, desc, prompt = common["name"], common["description"] or f"{common['name']} agent", common["prompt"]
    if target == "codex":
        body = (
            f"name = {toml_value(name)}\n"
            f"description = {toml_value(desc)}\n"
            f"developer_instructions = {toml_multiline(prompt or desc)}\n"
        )
        return ".toml", body
    if target == "agy":
        tools: List[str] = []
        for tool in common.get("tools") or []:
            for mapped in AGY_TOOL_MAP.get(tool, [tool] if tool in AGY_ALL_TOOLS else []):
                if mapped not in tools:
                    tools.append(mapped)
        fields = {"name": name, "description": desc, "subagent": True, "mainAgent": False, "tools": tools or AGY_ALL_TOOLS}
        return ".md", render_frontmatter(fields, prompt + "\n")
    if target in ("opencode", "kilo"):
        return ".md", render_frontmatter({"description": desc, "mode": "subagent"}, prompt + "\n")
    tools = [t for t in (common.get("tools") or []) if t[:1].isupper()]
    fields = {"name": name, "description": desc}
    if tools and target == "cursor":
        fields["readonly"] = not WRITE_TOOLS & set(tools)
    elif tools and target in ("claude", "pi", "grok", "kimi"):
        fields["tools"] = ", ".join(tools)
    elif target == "kiro":
        fields["tools"] = ["*"] if not tools or WRITE_TOOLS & set(tools) else ["read"]
    return ".md", render_frontmatter(fields, prompt + "\n")


def stash_index_path(ctx: Context) -> str:
    return os.path.join(ctx.app_dir, "stash.json")


def read_stash(ctx: Context) -> List[dict]:
    try:
        entries = read_json(stash_index_path(ctx), {"entries": []}).get("entries", [])
    except (ConfigError, AttributeError):
        return []
    return [e for e in entries if isinstance(e, dict) and e.get("key")]


def write_stash(ctx: Context, entries: List[dict]):
    write_json(stash_index_path(ctx), {"version": 1, "entries": entries})


def stash_resource(ctx: Context, res: dict):
    entry = {
        "key": uuid.uuid4().hex[:12],
        "cliId": res["cliId"],
        "kind": res["kind"],
        "name": res["name"],
        "scope": res["scope"],
        "origin": res["path"],
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    ctl = res["control"]
    if ctl.get("config"):
        cfg = ctl["config"]
        data = read_json(cfg["file"])
        parent = get_in(data, cfg["keyPath"])
        if not isinstance(parent, dict) or cfg["name"] not in parent:
            raise ActionError(f"{res['name']} is no longer in {ctx.short(cfg['file'])}")
        entry["config"] = {**cfg, "value": parent[cfg["name"]]}
        entries = read_stash(ctx) + [entry]
        write_stash(ctx, entries)

        def drop(d):
            get_in(d, cfg["keyPath"]).pop(cfg["name"], None)

        update_json(cfg["file"], drop, ctx.app_dir)
        return
    stash_dir = os.path.join(ctx.app_dir, "stash", res["cliId"], res["kind"], entry["key"])
    os.makedirs(stash_dir, exist_ok=True)
    entry["stashPath"] = os.path.join(stash_dir, os.path.basename(res["path"]))
    shutil.move(res["path"], entry["stashPath"])
    write_stash(ctx, read_stash(ctx) + [entry])


def unstash_resource(ctx: Context, res: dict):
    entry = res["control"]["entry"]
    if entry.get("config"):
        cfg = entry["config"]

        def put(d):
            node = d
            for key in cfg["keyPath"]:
                node = node.setdefault(key, {})
            if cfg["name"] in node:
                raise ActionError(f"{cfg['name']} already exists in {ctx.short(cfg['file'])}")
            node[cfg["name"]] = cfg["value"]

        update_json(cfg["file"], put, ctx.app_dir)
    else:
        if os.path.lexists(entry["origin"]):
            raise ActionError(f"Cannot restore: {ctx.short(entry['origin'])} already exists")
        os.makedirs(os.path.dirname(entry["origin"]), exist_ok=True)
        shutil.move(entry["stashPath"], entry["origin"])
        shutil.rmtree(os.path.dirname(entry["stashPath"]), ignore_errors=True)
    write_stash(ctx, [e for e in read_stash(ctx) if e["key"] != entry["key"]])


def drop_stashed(ctx: Context, res: dict):
    entry = res["control"]["entry"]
    if entry.get("stashPath"):
        shutil.rmtree(os.path.dirname(entry["stashPath"]), ignore_errors=True)
    write_stash(ctx, [e for e in read_stash(ctx) if e["key"] != entry["key"]])


def stashed_resources(ctx: Context, cli: "Harness") -> List[dict]:
    out = []
    for entry in read_stash(ctx):
        if entry["cliId"] != cli.id:
            continue
        cfg = entry.get("config")
        path = cfg["file"] if cfg else entry["origin"]
        res = make_resource(cli, entry["kind"], entry["name"], path, entry.get("scope", "user"), {"type": "stashed", "entry": entry})
        res.update(enabled=False, openPath=entry.get("stashPath") or path, linked=False)
        if entry.get("stashPath"):
            res["realPath"] = os.path.realpath(entry["stashPath"])
        if cfg:
            res["details"] = cfg["value"] if isinstance(cfg["value"], dict) else {}
        out.append(res)
    return out


def stash_control(_path: str) -> dict:
    return {"type": "stash"}


def codex_skill_control(path: str) -> dict:
    return {"type": "codex-skill", "skillMd": skill_md(path)}


def pi_skill_control(path: str) -> dict:
    return {"type": "pi-skill", "path": path}


NATIVE_SKILLS = ("codex-skill", "pi-skill", "skill-list")
PI_RESOURCE_TYPES = ("extensions", "skills", "prompts", "themes")


def package_source(pkg: Any) -> Optional[str]:
    if isinstance(pkg, str):
        return pkg
    return pkg.get("source") if isinstance(pkg, dict) else None


class Harness:
    id = ""
    label = ""
    short = ""
    accepts: List[str] = ["mcp", "skill", "agent"]
    agent_ext = ".md"
    mcp_key: Tuple[str, ...] = ("mcpServers",)

    def __init__(self, ctx: Context):
        self.ctx = ctx

    def base_dirs(self) -> List[str]:
        return []

    def configured(self) -> bool:
        return any(os.path.exists(p) for p in self.base_dirs())

    def info(self, found: List[dict]) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "short": self.short,
            "accepts": self.accepts_kinds(),
            "status": "configured" if self.configured() else "missing",
            "count": len(found),
            "paths": self.base_dirs(),
        }

    def accepts_kinds(self) -> List[str]:
        return list(self.accepts)

    def scan(self, errors: List[str]) -> List[dict]:
        resources: List[dict] = []
        for step in (self.scan_mcp, self.scan_skills, self.scan_agents, self.scan_plugins):
            try:
                resources.extend(step())
            except (ConfigError, ActionError, OSError) as err:
                errors.append(f"{self.label}: {err}")
        resources.extend(stashed_resources(self.ctx, self))
        unique: Dict[str, dict] = {}
        for res in resources:
            unique.setdefault(res["id"], res)
        return list(unique.values())

    def scan_mcp(self) -> List[dict]:
        return []

    def scan_skills(self) -> List[dict]:
        return []

    def scan_plugins(self) -> List[dict]:
        return []

    def mcp_resources(self, servers: Any, file: str, scope: str, control: Callable[[str], dict]) -> List[dict]:
        if not isinstance(servers, dict):
            return []
        out = []
        for name, cfg in servers.items():
            cfg = cfg if isinstance(cfg, dict) else {}
            res = make_resource(self, "mcp", name, file, scope, control(name), details=cfg)
            res["enabled"] = cfg.get("enabled") is not False and cfg.get("disabled") is not True
            out.append(res)
        return out

    def json_mcp(self, file: str, key_path: List[str], scope: str, flag: Optional[str]) -> List[dict]:
        servers = get_in(read_json(file), key_path) if os.path.exists(file) else None
        return self.mcp_resources(servers, file, scope, lambda name: {
            "type": "json-mcp", "flag": flag, "config": {"file": file, "format": "json", "keyPath": key_path, "name": name},
        })

    def skills_in(self, root: str, scope: str, recursive: bool, control: Callable[[str], dict], root_markdown: bool = False) -> List[dict]:
        broken = [
            make_resource(
                self, "skill", entry.name, entry.path, scope, {"type": "broken"},
                enabled=False, broken=True, linked=True, openPath=root,
                realPath=os.path.normpath(os.path.join(root, os.readlink(entry.path))),
            )
            for entry in scandir(root)
            if entry.is_symlink() and not os.path.exists(entry.path) and not entry.name.startswith(".")
        ]
        return broken + [
            make_resource(self, "skill", skill_name(path), path, scope, control(path), openPath=skill_md(path), viaLink=via_link(root, path))
            for path in find_skill_dirs(root, recursive, root_markdown)
        ]

    def local(self, *parts: str) -> List[Tuple[str, str]]:
        return [(self.ctx.p(*parts), "project")] if self.ctx.has_project else []

    def agent_dirs(self) -> List[Tuple[str, str]]:
        return []

    def scan_agents(self) -> List[dict]:
        return [r for root, scope in self.agent_dirs() for r in self.agents_in(root, scope)]

    def agents_in(self, root: str, scope: str) -> List[dict]:
        out = []
        for path in find_files(root, (self.agent_ext,)):
            name = (read_toml(path).get("name") if path.endswith(".toml") else frontmatter_name(path)) or os.path.basename(path)[: -len(self.agent_ext)]
            out.append(make_resource(self, "agent", str(name), path, scope, {"type": "stash"}, viaLink=via_link(root, path)))
        return out

    def skill_root(self) -> str:
        raise NotImplementedError

    def agent_root(self) -> str:
        return self.agent_dirs()[0][0]

    def mcp_target(self) -> str:
        raise NotImplementedError

    def mcp_name(self, name: str) -> str:
        return name

    def add_mcp(self, name: str, common: dict):
        name = self.mcp_name(name)

        def put(data):
            servers = data
            for key in self.mcp_key:
                servers = servers.setdefault(key, {})
            if name in servers:
                raise ActionError(f"MCP server {name} already exists in {self.label}")
            servers[name] = mcp_render(common, self.id)

        update_json(self.mcp_target(), put, self.ctx.app_dir)

    def add_plugin(self, res: dict):
        raise ActionError(f"{self.label} cannot install plugins from other tools")

    def set_enabled(self, res: dict, enabled: bool):
        ctl = res["control"]
        kind = ctl["type"]
        if kind == "broken":
            raise ActionError(f"{res['name']} is a broken link; press f to repair it or d to delete it")
        if kind == "stashed":
            if enabled:
                unstash_resource(self.ctx, res)
        elif kind == "stash" or (kind == "json-mcp" and not ctl.get("flag")):
            if not enabled:
                check_not_via_link(self.ctx, res, "move")
                stash_resource(self.ctx, res)
        elif kind == "json-mcp":
            cfg, flag = ctl["config"], ctl["flag"]

            def mutate(data):
                entry = get_in(data, cfg["keyPath"]).get(cfg["name"])
                if not isinstance(entry, dict):
                    raise ActionError(f"{cfg['name']} is not an object")
                if flag == "disabled":
                    entry.pop("enabled", None)
                    if enabled:
                        entry.pop("disabled", None)
                    else:
                        entry["disabled"] = True
                else:
                    entry.pop("disabled", None)
                    if enabled:
                        entry.pop("enabled", None)
                    else:
                        entry["enabled"] = False

            update_json(cfg["file"], mutate, self.ctx.app_dir)
        else:
            self.set_native_enabled(res, enabled)

    def set_native_enabled(self, res: dict, enabled: bool):
        raise ActionError(f"Cannot toggle {res['name']}")

    def remove(self, res: dict):
        check_not_via_link(self.ctx, res, "delete")
        ctl = res["control"]
        if ctl["type"] == "stashed":
            drop_stashed(self.ctx, res)
        elif ctl.get("config"):
            cfg = ctl["config"]
            update_json(cfg["file"], lambda d: (get_in(d, cfg["keyPath"]) or {}).pop(cfg["name"], None), self.ctx.app_dir)
        elif ctl["type"] in ("stash", "broken"):
            remove_path(res["path"])
        elif ctl["type"] in NATIVE_SKILLS:
            remove_path(res["path"])
            self.set_native_enabled(res, True)
        else:
            self.remove_native(res)

    def remove_native(self, res: dict):
        raise ActionError(f"Cannot remove {res['name']}")


class ClaudeCode(Harness):
    id, label, short = "claude", "Claude Code", "Claude"

    def base_dirs(self):
        return [self.ctx.h(".claude"), self.ctx.h(".claude.json")]

    def scan_mcp(self):
        ctx, cfg_file = self.ctx, self.ctx.h(".claude.json")
        out = self.json_mcp(cfg_file, ["mcpServers"], "user", None)
        if ctx.has_project:
            out += self.json_mcp(cfg_file, ["projects", ctx.cwd, "mcpServers"], "local", None)
            out += self.json_mcp(ctx.p(".mcp.json"), ["mcpServers"], "project", None)
        return out

    def scan_skills(self):
        roots = [(self.skill_root(), "user")] + self.local(".claude", "skills")
        return [r for root, scope in roots for r in self.skills_in(root, scope, False, stash_control)]

    def agent_dirs(self):
        return [(self.ctx.h(".claude", "agents"), "user")] + self.local(".claude", "agents")

    def scan_plugins(self):
        claude = self.ctx.which("claude")
        if claude:
            try:
                listed = json.loads(run_cli(self.ctx, [claude, "plugin", "list", "--json"], timeout=30) or "[]")
            except (ActionError, json.JSONDecodeError):
                listed = None
            if isinstance(listed, list):
                return [self._plugin(p) for p in listed if isinstance(p, dict) and not str(p.get("id", "")).endswith("@builtin")]
        return self._plugins_from_files()

    def _plugin(self, item: dict) -> dict:
        plugin_id = item["id"]
        path = item.get("installPath") or self.ctx.h(".claude", "settings.json")
        res = make_resource(
            self, "plugin", plugin_id.split("@")[0], path, item.get("scope", "user"),
            {"type": "claude-plugin", "pluginId": plugin_id, "scope": item.get("scope")},
            details={k: item[k] for k in ("id", "version", "scope") if k in item},
        )
        res["enabled"] = item.get("enabled", True) is not False
        return res

    def _plugins_from_files(self) -> List[dict]:
        installed = read_json(self.ctx.h(".claude", "plugins", "installed_plugins.json"), {}).get("plugins", {})
        enabled = read_json(self.ctx.h(".claude", "settings.json"), {}).get("enabledPlugins", {}) or {}
        out = []
        for plugin_id, installs in installed.items():
            install = installs[0] if isinstance(installs, list) and installs else {}
            out.append(self._plugin({
                "id": plugin_id, "installPath": install.get("installPath"), "scope": install.get("scope", "user"),
                "version": install.get("version"), "enabled": enabled.get(plugin_id, False),
            }))
        return out

    def set_native_enabled(self, res, enabled):
        claude = self.ctx.which("claude")
        if not claude:
            raise ActionError("The `claude` CLI is needed to toggle Claude Code plugins")
        ctl = res["control"]
        cmd = [claude, "plugin", "enable" if enabled else "disable", ctl["pluginId"]]
        if ctl.get("scope") in ("user", "project", "local"):
            cmd += ["--scope", ctl["scope"]]
        run_cli(self.ctx, cmd)

    def remove_native(self, res):
        claude, ctl = self.ctx.which("claude"), res["control"]
        if ctl.get("scope") not in ("user", "project", "local"):
            raise ActionError(f"{res['name']} is a {ctl.get('scope')} plugin managed by Claude; disable it instead")
        if not claude:
            raise ActionError("The `claude` CLI is needed to uninstall Claude Code plugins")
        run_cli(self.ctx, [claude, "plugin", "uninstall", ctl["pluginId"], "--scope", ctl["scope"]])

    def skill_root(self):
        return self.ctx.h(".claude", "skills")

    def mcp_target(self):
        return self.ctx.h(".claude.json")


CODEX_DEFAULT_MARKETS = {"openai-bundled", "openai-primary-runtime"}
CODEX_DEFAULT_PLUGINS = {
    f"{name}@openai-curated-remote"
    for name in ("openai-templates", "pages", "plugin-management", "sites", "video-tool", "visualize", "work-pets")
}


class TomlMcp(Harness):
    @property
    def config_file(self) -> str:
        return os.path.join(self.base_dirs()[0], "config.toml")

    def mcp_target(self):
        return self.config_file

    def scan_mcp(self):
        out = self._toml_mcp(self.config_file, "user")
        if self.ctx.has_project:
            out += self._toml_mcp(self.ctx.p(os.path.basename(self.base_dirs()[0]), "config.toml"), "project")
        return out

    def _toml_mcp(self, file: str, scope: str) -> List[dict]:
        servers = read_toml(file).get("mcp_servers")
        out = self.mcp_resources(servers, file, scope, lambda name: {"type": "toml-mcp", "file": file, "name": name})
        for res in out:
            res["default"] = res["name"] == "node_repl" and "/cua_node/" in str(res["details"].get("command"))
        return out

    def add_mcp(self, name, common):
        name = self.mcp_name(name)
        if name in (read_toml(self.config_file).get("mcp_servers") or {}):
            raise ActionError(f"MCP server {name} already exists in {self.label}")
        entry = mcp_render(common, self.id)
        edit_toml_file(
            self.config_file,
            lambda t: toml_text_append(t, dump_toml(entry, ("mcp_servers", name))),
            lambda d: d.setdefault("mcp_servers", {}).__setitem__(name, entry),
            self.ctx.app_dir,
        )

    def set_native_enabled(self, res, enabled):
        ctl = res["control"]
        if ctl["type"] != "toml-mcp":
            return super().set_native_enabled(res, enabled)
        table = ("mcp_servers", ctl["name"])

        def data_op(d):
            entry = d["mcp_servers"][ctl["name"]]
            if enabled:
                entry.pop("enabled", None)
            else:
                entry["enabled"] = False

        def text_op(text):
            if enabled:
                return toml_text_drop_key(text, table, "enabled")
            return toml_text_set(text, table, "enabled", False)

        edit_toml_file(ctl["file"], text_op, data_op, self.ctx.app_dir)

    def remove_native(self, res):
        ctl = res["control"]
        if ctl["type"] != "toml-mcp":
            return super().remove_native(res)
        table = ("mcp_servers", ctl["name"])
        edit_toml_file(ctl["file"], lambda t: toml_text_remove(t, table), lambda d: d["mcp_servers"].pop(ctl["name"], None), self.ctx.app_dir)


class Codex(TomlMcp):
    id, label, short = "codex", "Codex", "Codex"
    agent_ext = ".toml"

    def base_dirs(self):
        return [self.ctx.h(".codex")]

    def _skill_states(self) -> Dict[str, bool]:
        items = (read_toml(self.config_file).get("skills") or {}).get("config") or []
        states = {}
        for item in items:
            if isinstance(item, dict) and item.get("path"):
                states[os.path.realpath(skill_md(expand_user(item["path"], self.ctx.home)))] = item.get("enabled") is not False
        return states

    def scan_skills(self):
        ctl = codex_skill_control
        out = self.skills_in(self.ctx.h(".agents", "skills"), "user", True, ctl)
        out += self.skills_in(self.ctx.h(".codex", "skills"), "user", True, ctl)
        for directory in self.ctx.project_dirs():
            out += self.skills_in(os.path.join(directory, ".agents", "skills"), "project", True, ctl)
        known = {os.path.realpath(r["control"]["skillMd"]) for r in out if not r.get("broken")}
        states = self._skill_states()
        for path, state in states.items():
            if path not in known and os.path.isfile(path):
                folder = os.path.dirname(path)
                out.append(make_resource(self, "skill", skill_name(folder), folder, "config", ctl(folder), openPath=path))
        for res in out:
            if not res.get("broken"):
                res["enabled"] = states.get(os.path.realpath(res["control"]["skillMd"]), True)
        return out

    def agent_dirs(self):
        return [(self.ctx.h(".codex", "agents"), "user")] + self.local(".codex", "agents")

    def scan_plugins(self):
        cache = self.ctx.h(".codex", "plugins", "cache")
        states = read_toml(self.config_file).get("plugins") or {}
        out = []
        for market in scandir(cache):
            if market.name.startswith(".") or not market.is_dir():
                continue
            for plugin in scandir(market.path):
                if plugin.name.startswith(".") or not plugin.is_dir():
                    continue
                versions = [v for v in scandir(plugin.path) if v.is_dir() and not v.name.startswith(".")]
                versions.sort(key=lambda v: v.stat().st_mtime, reverse=True)
                version = next((v for v in versions if os.path.isfile(os.path.join(v.path, ".codex-plugin", "plugin.json"))), None)
                if not version:
                    continue
                manifest = read_json(os.path.join(version.path, ".codex-plugin", "plugin.json"), {})
                key = f"{plugin.name}@{market.name}"
                res = make_resource(
                    self, "plugin", str(manifest.get("name") or plugin.name), version.path, "user",
                    {"type": "codex-plugin", "key": key, "cacheDir": plugin.path},
                    details={"id": key, "version": manifest.get("version") or version.name},
                )
                state = states.get(key)
                res["enabled"] = not isinstance(state, dict) or state.get("enabled") is not False
                res["default"] = market.name in CODEX_DEFAULT_MARKETS or key in CODEX_DEFAULT_PLUGINS
                out.append(res)
        return out

    def set_native_enabled(self, res, enabled):
        ctl, ctx = res["control"], self.ctx
        if ctl["type"] == "codex-skill":
            self._set_skill(ctl["skillMd"], enabled)
        elif ctl["type"] == "codex-plugin":
            table = ("plugins", ctl["key"])
            edit_toml_file(
                self.config_file,
                lambda t: toml_text_set(t, table, "enabled", enabled),
                lambda d: d.setdefault("plugins", {}).setdefault(ctl["key"], {}).__setitem__("enabled", enabled),
                ctx.app_dir,
            )
        else:
            super().set_native_enabled(res, enabled)

    def _set_skill(self, md: str, enabled: bool):
        real = os.path.realpath(md)

        def match(item) -> bool:
            return isinstance(item, dict) and bool(item.get("path")) and os.path.realpath(skill_md(expand_user(item["path"], self.ctx.home))) == real

        items = (read_toml(self.config_file).get("skills") or {}).get("config") or []
        existing = next((i for i in items if match(i)), None)
        if enabled and existing is None:
            return
        if enabled and set(existing) <= {"path", "enabled"}:
            def data_op(d):
                d["skills"]["config"] = [i for i in d["skills"]["config"] if not match(i)]
                if not d["skills"]["config"]:
                    del d["skills"]["config"]
                if not d["skills"]:
                    del d["skills"]
            edit_toml_file(self.config_file, lambda t: toml_text_remove(t, ("skills", "config"), match), data_op, self.ctx.app_dir)
        elif existing is not None:
            def data_op(d):
                for item in d["skills"]["config"]:
                    if match(item):
                        item["enabled"] = enabled
            edit_toml_file(self.config_file, lambda t: toml_text_set(t, ("skills", "config"), "enabled", enabled, match), data_op, self.ctx.app_dir)
        else:
            entry = {"path": md, "enabled": False}
            edit_toml_file(
                self.config_file,
                lambda t: toml_text_append(t, f"[[skills.config]]\npath = {toml_value(md)}\nenabled = false\n"),
                lambda d: d.setdefault("skills", {}).setdefault("config", []).append(entry),
                self.ctx.app_dir,
            )

    def remove_native(self, res):
        ctl = res["control"]
        if ctl["type"] == "codex-plugin":
            states = read_toml(self.config_file).get("plugins") or {}
            if ctl["key"] in states:
                edit_toml_file(self.config_file, lambda t: toml_text_remove(t, ("plugins", ctl["key"])), lambda d: d["plugins"].pop(ctl["key"], None), self.ctx.app_dir)
            remove_path(ctl["cacheDir"])
        else:
            super().remove_native(res)

    def skill_root(self):
        return self.ctx.h(".codex", "skills")


class Antigravity(Harness):
    id, label, short = "agy", "Antigravity", "Agy"

    @property
    def root(self) -> str:
        return self.ctx.h(".gemini", "config")

    def base_dirs(self):
        return [self.root]

    def accepts_kinds(self):
        return self.accepts + (["plugin"] if self.ctx.which("agy") else [])

    def scan_mcp(self):
        return self.json_mcp(self.mcp_target(), ["mcpServers"], "user", "disabled")

    def _declared_dirs(self, config_file: str) -> List[str]:
        """Directories listed in a skills.json / plugins.json `entries` array."""
        if not os.path.exists(config_file):
            return []
        base = self.ctx.cwd
        dirs = []
        for entry in read_json(config_file, {}).get("entries", []) or []:
            if isinstance(entry, dict) and entry.get("path"):
                path = expand_user(entry["path"], self.ctx.home)
                dirs.append(path if os.path.isabs(path) else os.path.join(base, path))
        return dirs

    def scan_skills(self):
        stash = stash_control
        out = self.skills_in(os.path.join(self.root, "skills"), "user", False, stash)
        for directory in self._declared_dirs(os.path.join(self.root, "skills.json")):
            out += self.skills_in(directory, "declared", False, stash)
        for directory in self.ctx.project_dirs():
            out += self.skills_in(os.path.join(directory, ".agents", "skills"), "project", False, stash)
            out += [
                r
                for d in self._declared_dirs(os.path.join(directory, ".agents", "skills.json"))
                for r in self.skills_in(d, "declared", False, stash)
            ]
        return out

    def agent_dirs(self):
        return [(os.path.join(self.root, "agents"), "user")] + [(os.path.join(d, ".agents", "agents"), "project") for d in self.ctx.project_dirs()]

    def scan_plugins(self):
        states = read_json(os.path.join(self.root, "config.json"), {}).get("plugins") or {}
        roots = [(os.path.join(self.root, "plugins"), "user")]
        roots += [(d, "declared") for d in self._declared_dirs(os.path.join(self.root, "plugins.json"))]
        roots += [(os.path.join(d, ".agents", "plugins"), "project") for d in self.ctx.project_dirs()]
        out = []
        for root, scope in roots:
            for entry in scandir(root):
                if entry.name.startswith(".") or not is_dir(entry.path):
                    continue
                manifest_path = next(
                    (os.path.join(entry.path, m) for m in ("plugin.json", ".antigravity-plugin/plugin.json", ".gemini-plugin/plugin.json")
                     if os.path.isfile(os.path.join(entry.path, m))),
                    None,
                )
                if not manifest_path:
                    continue
                manifest = read_json(manifest_path, {})
                res = make_resource(
                    self, "plugin", str(manifest.get("name") or entry.name), entry.path, scope,
                    {"type": "agy-plugin", "dirName": entry.name}, details={"version": manifest.get("version")},
                )
                state = states.get(entry.name)
                if isinstance(state, dict) and "enabled" in state:
                    res["enabled"] = state["enabled"] is not False
                else:
                    res["enabled"] = manifest.get("disabled") is not True
                out.append(res)
        return out

    def set_native_enabled(self, res, enabled):
        dir_name = res["control"]["dirName"]
        update_json(
            os.path.join(self.root, "config.json"),
            lambda d: d.setdefault("plugins", {}).setdefault(dir_name, {}).__setitem__("enabled", enabled),
            self.ctx.app_dir,
        )

    def remove_native(self, res):
        dir_name = res["control"]["dirName"]
        remove_path(res["path"])
        config = os.path.join(self.root, "config.json")
        if dir_name in (read_json(config, {}).get("plugins") or {}):
            update_json(config, lambda d: d["plugins"].pop(dir_name, None), self.ctx.app_dir)

    def skill_root(self):
        return os.path.join(self.root, "skills")

    def mcp_target(self):
        return os.path.join(self.root, "mcp_config.json")

    def add_plugin(self, res):
        agy = self.ctx.which("agy")
        if not agy:
            raise ActionError("The `agy` CLI is needed to install plugins into Antigravity")
        if not is_dir(res["realPath"]):
            raise ActionError(f"{res['name']} has no plugin folder to install from")
        run_cli(self.ctx, [agy, "plugin", "install", res["realPath"]], timeout=180)


class Pi(Harness):
    id, label, short = "pi", "Pi", "Pi"

    @property
    def root(self) -> str:
        return self.ctx.h(".pi", "agent")

    @property
    def settings_file(self) -> str:
        return os.path.join(self.root, "settings.json")

    def base_dirs(self):
        return [self.root]

    def scan_mcp(self):
        out = self.json_mcp(self.mcp_target(), ["mcpServers"], "user", "enabled")
        if self.ctx.has_project:
            out += self.json_mcp(self.ctx.p(".pi", "mcp.json"), ["mcpServers"], "project", "enabled")
        return out

    def _skill_overrides(self) -> List[str]:
        return [s for s in read_json(self.settings_file, {}).get("skills", []) or [] if isinstance(s, str)]

    def scan_skills(self):
        ctl = pi_skill_control
        out = self.skills_in(os.path.join(self.root, "skills"), "user", True, ctl, root_markdown=True)
        out += self.skills_in(self.ctx.h(".agents", "skills"), "user", True, ctl)
        if self.ctx.has_project:
            out += self.skills_in(self.ctx.p(".pi", "skills"), "project", True, ctl, root_markdown=True)
        for directory in self.ctx.project_dirs():
            out += self.skills_in(os.path.join(directory, ".agents", "skills"), "project", True, ctl)
        overrides = self._skill_overrides()
        for entry in overrides:
            if entry[:1] in "+-!" or "*" in entry or "?" in entry:
                continue
            path = expand_user(entry, self.ctx.home)
            path = path if os.path.isabs(path) else os.path.join(self.root, path)
            if os.path.isfile(os.path.join(path, "SKILL.md")) or path.endswith(".md"):
                out.append(make_resource(self, "skill", skill_name(path), path, "settings", ctl(path), openPath=skill_md(path)))
            else:
                out += self.skills_in(path, "settings", True, ctl, root_markdown=True)
        excluded = {os.path.normpath(expand_user(e[1:], self.ctx.home)) for e in overrides if e.startswith("-")}
        for res in out:
            res["enabled"] = os.path.normpath(res["path"]) not in excluded and os.path.normpath(skill_md(res["path"])) not in excluded
        return out

    def agent_dirs(self):
        return [(os.path.join(self.root, "agents"), "user")] + self.local(".pi", "agents")

    def scan_plugins(self):
        out = []
        for pkg in read_json(self.settings_file, {}).get("packages", []) or []:
            source = package_source(pkg)
            if not source:
                continue
            res = make_resource(self, "plugin", self._package_name(source), self._package_path(source), "user", {"type": "pi-package", "source": source}, details={"source": source})
            res["enabled"] = not (isinstance(pkg, dict) and all(pkg.get(k) == [] for k in PI_RESOURCE_TYPES))
            out.append(res)
        return out

    @staticmethod
    def _package_name(source: str) -> str:
        if source.startswith("npm:"):
            return re.sub(r"(?<=.)@[^@/]*$", "", source[4:])
        return os.path.basename(source.rstrip("/").split("@")[0]) or source

    def _package_path(self, source: str) -> str:
        if source.startswith("npm:"):
            path = os.path.join(self.root, "npm", "node_modules", self._package_name(source))
        elif source.startswith(("git:", "http://", "https://")):
            path = self.settings_file
        else:
            path = expand_user(source, self.ctx.home)
            path = path if os.path.isabs(path) else os.path.join(self.root, path)
        return path if os.path.exists(path) else self.settings_file

    def set_native_enabled(self, res, enabled):
        ctl = res["control"]
        if ctl["type"] == "pi-skill":
            target = os.path.normpath(res["path"])

            def mutate(data):
                skills = [s for s in data.get("skills", []) or [] if isinstance(s, str)]
                skills = [s for s in skills if not (s[:1] in "+-" and os.path.normpath(expand_user(s[1:], self.ctx.home)) in (target, os.path.join(target, "SKILL.md")))]
                if not enabled:
                    skills.append("-" + target)
                if skills:
                    data["skills"] = skills
                else:
                    data.pop("skills", None)

            update_json(self.settings_file, mutate, self.ctx.app_dir)
        elif ctl["type"] == "pi-package":
            def mutate(data):
                packages = data.get("packages", []) or []
                for i, pkg in enumerate(packages):
                    source = package_source(pkg)
                    if source != ctl["source"]:
                        continue
                    if enabled:
                        if isinstance(pkg, dict):
                            rest = {k: v for k, v in pkg.items() if not (k in PI_RESOURCE_TYPES and v == [])}
                            packages[i] = source if set(rest) == {"source"} else rest
                    else:
                        base = pkg if isinstance(pkg, dict) else {"source": source}
                        packages[i] = {**base, **{k: [] for k in PI_RESOURCE_TYPES}}

            update_json(self.settings_file, mutate, self.ctx.app_dir)

    def remove_native(self, res):
        source = res["control"]["source"]
        pi = self.ctx.which("pi")
        if pi:
            run_cli(self.ctx, [pi, "remove", source], timeout=180)
            return
        update_json(
            self.settings_file,
            lambda d: d.__setitem__("packages", [p for p in d.get("packages", []) if package_source(p) != source]),
            self.ctx.app_dir,
        )

    def skill_root(self):
        return os.path.join(self.root, "skills")

    def mcp_target(self):
        return os.path.join(self.root, "mcp.json")

    def mcp_name(self, name):
        return re.sub(r"[^A-Za-z0-9_-]", "_", name)


class FileHarness(Harness):
    home = ""
    project = ""
    mcp: Tuple[str, ...] = ()
    project_mcp: Tuple[str, ...] = ()
    flag: Optional[str] = None
    skills: Optional[Tuple[str, ...]] = None
    shared_skills = True
    nested_skills = False
    agents = ""
    off: Dict[str, Tuple[str, Tuple[str, ...]]] = {}

    def base_dirs(self):
        return [self.ctx.h(self.home)]

    def accepts_kinds(self):
        return [kind for kind, has in (("mcp", self.mcp), ("skill", self.skill_dirs()), ("agent", self.agents)) if has]

    def scan(self, errors):
        return super().scan(errors) if self.configured() else stashed_resources(self.ctx, self)

    def key_for(self, file: str) -> Tuple[Tuple[str, ...], Optional[str]]:
        return self.mcp_key, self.flag

    def scan_mcp(self):
        files = [(self.ctx.h(f), "user") for f in self.mcp] + [r for f in self.project_mcp for r in self.local(f)]
        out = []
        for file, scope in files:
            key, flag = self.key_for(file)
            out += self.json_mcp(file, list(key), scope, flag)
        return self.mark_off(out, "mcp")

    def mcp_target(self):
        files = [self.ctx.h(f) for f in self.mcp]
        return next((f for f in files if os.path.exists(f)), files[0])

    def add_mcp(self, name, common):
        super().add_mcp(name, common)
        self.set_off("mcp", self.mcp_name(name), False)

    def skill_dirs(self) -> Tuple[str, ...]:
        return (self.home + "/skills",) if self.skills is None else self.skills

    def skill_root(self):
        return self.ctx.h(self.skill_dirs()[0])

    def scan_skills(self):
        roots = [(self.ctx.h(d), "user") for d in self.skill_dirs()]
        if self.project:
            roots += self.local(self.project, "skills")
        if self.shared_skills:
            roots.append((self.ctx.h(*SHARED_STORE), "user"))
            roots += [(os.path.join(d, *SHARED_STORE), "project") for d in self.ctx.project_dirs()]
        control = {"type": "skill-list" if "skill" in self.off else "stash"}
        found = [r for root, scope in roots for r in self.skills_in(root, scope, self.nested_skills, lambda _: dict(control))]
        return self.mark_off(found, "skill")

    def agent_dirs(self):
        if not self.agents:
            return []
        return [(self.ctx.h(self.home, self.agents), "user")] + (self.local(self.project, self.agents) if self.project else [])

    def names_off(self, kind: str) -> List[str]:
        if kind not in self.off:
            return []
        file, keys = self.off[kind]
        path = self.ctx.h(self.home, file)
        names = get_in(read_toml(path) if file.endswith(".toml") else read_json(path), list(keys))
        return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []

    def mark_off(self, found: List[dict], kind: str) -> List[dict]:
        names = {n.lower() for n in self.names_off(kind)}
        for res in found:
            if res["name"].lower() in names:
                res["enabled"] = False
        return found

    def set_off(self, kind: str, name: str, off: bool):
        before = self.names_off(kind)
        names = [n for n in before if n.lower() != name.lower()] + [name] * off
        if names == before:
            return
        file, keys = self.off[kind]
        path = self.ctx.h(self.home, file)

        def put(data):
            for key in keys[:-1]:
                data = data.setdefault(key, {})
            data[keys[-1]] = names

        if file.endswith(".toml"):
            edit_toml_file(path, lambda t: toml_text_set(t, keys[:-1], keys[-1], names), put, self.ctx.app_dir)
        else:
            update_json(path, put, self.ctx.app_dir)

    def set_enabled(self, res, enabled):
        ctl = res["control"]
        if res["kind"] == "mcp" and "mcp" in self.off and ctl["type"] != "stashed":
            if enabled or not ctl.get("flag"):
                self.set_off("mcp", res["name"], not enabled)
            if not enabled and not ctl.get("flag"):
                return
        super().set_enabled(res, enabled)

    def set_native_enabled(self, res, enabled):
        if res["control"]["type"] != "skill-list":
            return super().set_native_enabled(res, enabled)
        self.set_off("skill", res["name"], not enabled)

    def remove(self, res):
        super().remove(res)
        if res["kind"] == "mcp" and res["control"]["type"] != "stashed":
            self.set_off("mcp", res["name"], False)


class Cursor(FileHarness):
    id, label, short = "cursor", "Cursor", "Cursor"
    home = project = ".cursor"
    mcp = project_mcp = (".cursor/mcp.json",)
    agents = "agents"


class GeminiCli(FileHarness):
    id, label, short = "gemini", "Gemini CLI", "Gemini"
    home = project = ".gemini"
    mcp = project_mcp = (".gemini/settings.json",)
    agents = "agents"
    off = {"mcp": ("settings.json", ("mcp", "excluded")), "skill": ("settings.json", ("skills", "disabled"))}

    def base_dirs(self):
        return [self.ctx.h(".gemini", "settings.json")]


class CopilotCli(FileHarness):
    id, label, short = "copilot", "GitHub Copilot CLI", "Copilot"
    home, project = ".copilot", ".github"
    mcp, project_mcp = (".copilot/mcp-config.json",), (".github/mcp.json",)
    agents, agent_ext = "agents", ".agent.md"
    off = {"mcp": ("settings.json", ("disabledMcpServers",)), "skill": ("settings.json", ("disabledSkills",))}


class OpenCode(FileHarness):
    id, label, short = "opencode", "OpenCode", "OpenCode"
    home, project = ".config/opencode", ".opencode"
    mcp = (".config/opencode/opencode.jsonc", ".config/opencode/opencode.json")
    project_mcp = ("opencode.jsonc", "opencode.json", ".opencode/opencode.jsonc", ".opencode/opencode.json")
    agents = "agents"

    def key_for(self, file):
        servers = get_in(read_json(file), ["mcp", "servers"])
        native = isinstance(servers, dict) and not {"type", "command", "url"} & set(servers)
        return (("mcp", "servers"), "disabled") if native else (("mcp",), "enabled")

    @property
    def mcp_key(self):
        return self.key_for(self.mcp_target())[0]


class KiloCode(FileHarness):
    id, label, short = "kilo", "Kilo Code", "Kilo"
    home, project = ".config/kilo", ".kilo"
    mcp = (".config/kilo/kilo.jsonc", ".config/kilo/kilo.json")
    project_mcp = (".kilo/kilo.jsonc", ".kilo/kilo.json")
    mcp_key, flag = ("mcp",), "enabled"
    skills = (".kilo/skills", ".kilocode/skills")
    agents = "agents"


VSCODE_USER = "Library/Application Support/Code/User" if sys.platform == "darwin" else ".config/Code/User"


class VSCode(FileHarness):
    id, label, short = "vscode", "VS Code", "VSCode"
    home, project = VSCODE_USER, ""
    mcp, project_mcp = (VSCODE_USER + "/mcp.json",), (".vscode/mcp.json",)
    mcp_key = ("servers",)
    skills, shared_skills = (), False


class Cline(FileHarness):
    id, label, short = "cline", "Cline", "Cline"
    home, project = ".cline", ".cline"
    extension = VSCODE_USER + "/globalStorage/saoudrizwan.claude-dev"
    mcp = (".cline/data/settings/cline_mcp_settings.json", extension + "/settings/cline_mcp_settings.json")
    flag = "disabled"

    def base_dirs(self):
        return [self.ctx.h(self.home), self.ctx.h(self.extension)]


class Windsurf(FileHarness):
    id, label, short = "windsurf", "Windsurf", "Windsurf"
    home, project = ".codeium/windsurf", ".windsurf"
    mcp, flag = (".codeium/windsurf/mcp_config.json",), "disabled"


class Zed(FileHarness):
    id, label, short = "zed", "Zed", "Zed"
    home = ".config/zed"
    mcp, project_mcp = (".config/zed/settings.json",), (".zed/settings.json",)
    mcp_key, flag = ("context_servers",), "enabled"
    skills = ()


class Amp(FileHarness):
    id, label, short = "amp", "Amp", "Amp"
    home = ".config/amp"
    mcp, project_mcp = (".config/amp/settings.json", ".config/amp/settings.jsonc"), (".amp/settings.json",)
    mcp_key = ("amp.mcpServers",)
    skills = (".config/amp/skills", ".config/agents/skills")


class Droid(FileHarness):
    id, label, short = "droid", "Factory Droid", "Droid"
    home = project = ".factory"
    mcp = project_mcp = (".factory/mcp.json",)
    flag, agents, nested_skills = "disabled", "droids", True
    off = {"skill": ("settings.json", ("disabledSkills",))}


class Kiro(FileHarness):
    id, label, short = "kiro", "Kiro", "Kiro"
    home = project = ".kiro"
    mcp = project_mcp = (".kiro/settings/mcp.json",)
    flag, agents = "disabled", "agents"


class QwenCode(FileHarness):
    id, label, short = "qwen", "Qwen Code", "Qwen"
    home = project = ".qwen"
    mcp = project_mcp = (".qwen/settings.json",)
    agents = "agents"
    off = {"mcp": ("settings.json", ("mcp", "excluded")), "skill": ("settings.json", ("skills", "disabled"))}


class KimiCode(FileHarness):
    id, label, short = "kimi", "Kimi Code", "Kimi"
    home = project = ".kimi-code"
    mcp = project_mcp = (".kimi-code/mcp.json",)
    flag, agents = "enabled", "agents"


class GrokBuild(FileHarness, TomlMcp):
    id, label, short = "grok", "Grok Build", "Grok"
    home = project = ".grok"
    mcp, agents = (".grok/config.toml",), "agents"
    off = {"mcp": ("config.toml", ("disabled_mcp_servers",)), "skill": ("config.toml", ("skills", "disabled"))}

    def scan_mcp(self):
        return self.mark_off(TomlMcp.scan_mcp(self), "mcp")

    def mcp_name(self, name):
        return re.sub(r"[^A-Za-z0-9_-]", "_", name)


class OhMyPi(FileHarness):
    id, label, short = "omp", "OMP", "OMP"
    home, project = ".omp/agent", ".omp"
    mcp, project_mcp = (".omp/agent/mcp.json",), (".omp/mcp.json",)
    flag, agents = "enabled", "agents"
    off = {"mcp": ("mcp.json", ("disabledServers",))}


class Crush(FileHarness):
    id, label, short = "crush", "Crush", "Crush"
    home, project = ".config/crush", ".crush"
    mcp, project_mcp = (".config/crush/crush.json",), ("crush.json", ".crush.json")
    mcp_key, flag = ("mcp",), "disabled"
    off = {"skill": ("crush.json", ("options", "disabled_skills"))}


class Junie(FileHarness):
    id, label, short = "junie", "Junie", "Junie"
    home = project = ".junie"
    mcp = project_mcp = (".junie/mcp/mcp.json",)
    agents = "agents"


class Devin(FileHarness):
    id, label, short = "devin", "Devin", "Devin"
    home, project = ".config/devin", ".devin"
    mcp, project_mcp = (".config/devin/mcp_config.json",), (".devin/mcp_config.json",)
    flag = "disabled"


class Auggie(FileHarness):
    id, label, short = "augment", "Augment", "Augment"
    home = project = ".augment"
    mcp = project_mcp = (".augment/settings.json",)
    agents = "agents"


class OpenClaw(FileHarness):
    id, label, short = "openclaw", "OpenClaw", "OpenClaw"
    home = ".openclaw"
    mcp = (".openclaw/openclaw.json",)
    mcp_key, flag = ("mcp", "servers"), "enabled"


class OpenHands(FileHarness):
    id, label, short = "openhands", "OpenHands", "OpenHands"
    home = project = ".openhands"
    mcp, flag = (".openhands/mcp.json",), "enabled"




class Goose(FileHarness):
    id, label, short = "goose", "Goose", "Goose"
    home, project = ".config/goose", ".goose"


class Hermes(FileHarness):
    id, label, short = "hermes", "Hermes", "Hermes"
    home = ".hermes"
    shared_skills, nested_skills = False, True

    def scan_skills(self):
        found = super().scan_skills()
        manifest = Path(self.ctx.h(".hermes/skills/.bundled_manifest"))
        bundled = {line.split(":")[0] for line in manifest.read_text("utf-8").splitlines()} if manifest.is_file() else set()
        for res in found:
            res["default"] = res["name"] in bundled
        return found


class MistralVibe(FileHarness):
    id, label, short = "vibe", "Mistral Vibe", "Vibe"
    home = project = ".vibe"


class CommandCode(FileHarness):
    id, label, short = "commandcode", "Command Code", "CmdCode"
    home = project = ".commandcode"


class Qoder(FileHarness):
    id, label, short = "qoder", "Qoder", "Qoder"
    home = project = ".qoder"


class Continue(FileHarness):
    id, label, short = "continue", "Continue", "Continue"
    home = project = ".continue"
    shared_skills = False


class Trae(FileHarness):
    id, label, short = "trae", "Trae", "Trae"
    home = project = ".trae"
    shared_skills = False


class CodeBuddy(FileHarness):
    id, label, short = "codebuddy", "CodeBuddy", "CodeBuddy"
    home = project = ".codebuddy"
    shared_skills = False


HARNESSES = [
    ClaudeCode, Codex, Antigravity, Pi,
    Cursor, GeminiCli, CopilotCli, OpenCode, KiloCode, VSCode, Cline, Windsurf, Zed, Amp, Droid, Kiro, QwenCode,
    KimiCode, GrokBuild, OhMyPi, Crush, Junie, Devin, Auggie, OpenClaw, OpenHands,
    Goose, Hermes, MistralVibe, CommandCode, Qoder, Continue, Trae, CodeBuddy,
]


def harnesses(ctx: Context) -> List[Harness]:
    return [cls(ctx) for cls in HARNESSES]


def harness(ctx: Context, cli_id: str) -> Harness:
    for h in harnesses(ctx):
        if h.id == cli_id:
            return h
    raise ActionError(f"Unknown CLI: {cli_id}")


def settings_file(options: Optional[dict] = None) -> str:
    return os.path.join(Context(options).app_dir, "settings.json")


def load_settings(options: Optional[dict] = None, errors: Optional[List[str]] = None) -> dict:
    try:
        data = read_json(settings_file(options))
        if not isinstance(data, dict):
            raise ConfigError(f"{compact_path(settings_file(options))}: expected a JSON object")
        return data
    except (ConfigError, OSError, ValueError) as err:
        if errors is not None:
            errors.append(f"settings: {err}")
        return {}


def save_settings(options: Optional[dict] = None, **changes):
    # No app_dir, so no backup: our own preferences must not rotate real config backups away.
    update_json(settings_file(options), lambda data: data.update(changes))


def shown_clis(inv: dict) -> List[dict]:
    """CLIs the user has not hidden. Hidden ones are still scanned, so safety checks see them."""
    return [cli for cli in inv["clis"] if not cli.get("hidden")]


def inventory(options: Optional[dict] = None) -> dict:
    ctx = Context(options)
    clis, resources, errors = [], [], []
    hidden = load_settings(options, errors).get("hiddenClis")
    hidden = hidden if isinstance(hidden, list) else []
    for h in harnesses(ctx):
        found = h.scan(errors)
        if isinstance(h, FileHarness) and not found and not h.configured():
            continue
        resources.extend(found)
        clis.append({**h.info(found), "hidden": h.id in hidden})
    shared_paths: Dict[str, set] = {}
    for res in resources:
        shared_paths.setdefault(res["realPath"], set()).add(res["cliId"])
    for res in resources:
        res["sharedWith"] = sorted(shared_paths.get(res["realPath"], set()) - {res["cliId"]}) if res["kind"] in ("skill", "agent") else []
    return {"clis": clis, "errors": errors, "resources": resources}


def tool_display_name(cli_label: str) -> str:
    return {cls.label: cls.short for cls in HARNESSES}.get(cli_label, cli_label)


def resource_key(res: dict) -> Tuple[str, str]:
    return res["kind"], res["name"]


def matching_resources(inv: dict, cli_id: str, selected: List[dict]) -> List[dict]:
    keys = {resource_key(r) for r in selected}
    return [r for r in inv["resources"] if r["cliId"] == cli_id and resource_key(r) in keys]


def set_enabled(res: dict, enabled: bool, inv: dict, options: Optional[dict] = None) -> str:
    ctx = Context(options)
    if res["enabled"] == enabled:
        return f"{res['name']} already {'enabled' if enabled else 'disabled'}"
    ctl = res["control"]
    if ctl["type"] == "stash" and not enabled and not res["linked"] and not res.get("wholeFolder"):
        others = [r["cliLabel"] for r in inv["resources"] if r["realPath"] == res["realPath"] and r["id"] != res["id"]]
        if others:
            raise ActionError(f"{res['name']} lives in a folder shared with {', '.join(sorted(set(others)))}; {res['cliLabel']} cannot hide it on its own")
    harness(ctx, res["cliId"]).set_enabled(res, enabled)
    return f"{'Enabled' if enabled else 'Disabled'} {res['name']} in {res['cliLabel']}"


def disable_plan(selected: List[dict], inv: dict) -> List[dict]:
    chosen = {r["id"] for r in selected}
    plan, parked = [], set()
    for res in selected:
        users = [r for r in inv["resources"] if r["realPath"] == res["realPath"] and r["kind"] == res["kind"]]
        owner = next((r for r in users if not r["linked"] and r["control"]["type"] == "stash"), None)
        if res["linked"] or not owner or len(users) == 1 or any(r["id"] not in chosen for r in users):
            plan.append(res)
        elif res["realPath"] not in parked:
            parked.add(res["realPath"])
            plan.append({**owner, "wholeFolder": True})
    return plan


def remove_resources(selected: List[dict], inv: dict, options: Optional[dict] = None) -> List[str]:
    """Remove resources. Shared skill folders are only deleted when every tool that
    sees them is selected; otherwise the tool hides its copy instead."""
    ctx = Context(options)
    messages: List[str] = []
    selected_ids = {r["id"] for r in selected}
    deleted_real: set = set()
    for res in selected:
        check_not_via_link(ctx, res, "delete")
    for res in selected:
        owner = harness(ctx, res["cliId"])
        if res["kind"] in ("skill", "agent") and not res["linked"] and res["control"]["type"] != "stashed":
            users = [r for r in inv["resources"] if r["realPath"] == res["realPath"] and r["kind"] == res["kind"]]
            if any(r["id"] not in selected_ids for r in users):
                same_folder = [r for r in users if r["path"] == res["path"] and r["id"] not in selected_ids]
                if same_folder and res["control"]["type"] in NATIVE_SKILLS:
                    owner.set_native_enabled(res, False)
                    messages.append(f"Hid shared {res['name']} from {res['cliLabel']}")
                    continue
                others = sorted({r["cliLabel"] for r in users if r["id"] not in selected_ids})
                raise ActionError(f"{res['name']} at {ctx.short(res['path'])} is also used by {', '.join(others)}; select those too to delete it")
            if res["realPath"] not in deleted_real:
                deleted_real.add(res["realPath"])
                for link in [r for r in users if r["linked"]]:
                    if os.path.islink(link["path"]):
                        os.unlink(link["path"])
        owner.remove(res)
        messages.append(f"Removed {res['name']} from {res['cliLabel']}")
    return messages


SHARED_STORE = (".agents", "skills")


def in_shared_store(ctx: Context, path: str) -> bool:
    """True for folders inside ~/.agents/skills, the store several CLIs read directly."""
    return is_within(os.path.realpath(path), os.path.realpath(ctx.h(*SHARED_STORE)))


def transfer(res: dict, target_id: str, inv: dict, options: Optional[dict] = None) -> str:
    """Make `res` available in the target harness."""
    ctx = Context(options)
    target = harness(ctx, target_id)
    if res.get("broken"):
        raise ActionError(f"{res['name']} is a broken link and cannot be shared")
    if res["kind"] not in target.accepts_kinds():
        raise ActionError(f"{target.label} does not accept {res['kind']}s")
    existing = matching_resources(inv, target_id, [res])
    for dead in [r for r in existing if r.get("broken")]:
        os.unlink(dead["path"])
    existing = [r for r in existing if not r.get("broken")]
    if existing:
        if not any(r["enabled"] for r in existing):
            return set_enabled(existing[0], True, inv, options)
        return f"{res['name']} already in {target.label}"
    if res["kind"] == "mcp":
        value = res["details"]
        if res["control"]["type"] == "stashed":
            value = res["control"]["entry"]["config"]["value"]
        target.add_mcp(res["name"], mcp_common(value, res["cliId"]))
    elif res["kind"] == "skill":
        transfer_skill(ctx, res, target)
    elif res["kind"] == "agent":
        transfer_agent(ctx, res, target)
    else:
        target.add_plugin(res)
    return f"Added {res['name']} to {target.label}"


def repair_candidates(res: dict, inv: dict) -> List[str]:
    """Existing skill folders a broken link could point to (same name or folder name)."""
    found = {
        r["realPath"]
        for r in inv["resources"]
        if r["kind"] == "skill"
        and not r.get("broken")
        and r["control"]["type"] != "stashed"
        and is_dir(r["realPath"])
        and res["name"] in (r["name"], os.path.basename(r["realPath"]))
    }
    return sorted(found)


def repair_link(res: dict, inv: dict, options: Optional[dict] = None) -> str:
    """Point a broken skill link at the one existing folder with the same name."""
    ctx = Context(options)
    if not res.get("broken"):
        raise ActionError(f"{res['name']} is not a broken link")
    candidates = repair_candidates(res, inv)
    if not candidates:
        raise ActionError(f"no skill named {res['name']} found to relink to; press d to delete the link")
    if len(candidates) > 1:
        raise ActionError(f"{res['name']} matches several folders ({', '.join(ctx.short(c) for c in candidates)}); fix it by hand")
    os.unlink(res["path"])
    os.symlink(candidates[0], res["path"])
    return f"Relinked {ctx.short(res['path'])} -> {ctx.short(candidates[0])}"


def skill_plan(ctx: Context, res: dict, target: Harness) -> Tuple[str, bool]:
    """(destination, whether it is a symlink to the source rather than a copy)."""
    source = res["realPath"]
    base = os.path.basename(res["path"]) if is_dir(source) else res["name"]
    return os.path.join(target.skill_root(), base), is_dir(source) and (in_shared_store(ctx, source) or res["linked"])


def agent_plan(res: dict, target: Harness) -> Tuple[str, str]:
    """(destination, file content) in the target's agent format."""
    source = res["realPath"]
    common = {**agent_common(source), "name": res["name"]}
    if isinstance(target, FileHarness):
        common["name"] = re.sub(r"[^a-z0-9_-]+", "-", res["name"].lower())
    same_format = {target.id, res["cliId"]} == {"claude", "pi"}
    body = Path(source).read_text(encoding="utf-8") if same_format else agent_render(common, target.id)[1]
    stem = re.sub(r"[^A-Za-z0-9_.-]", "-", common["name"]) or name_from_path(source)
    return os.path.join(target.agent_root(), stem + target.agent_ext), body


def transfer_skill(ctx: Context, res: dict, target: Harness):
    source = res["realPath"]
    if not os.path.exists(source):
        raise ActionError(f"{res['name']}: source {ctx.short(source)} is missing")
    destination, link = skill_plan(ctx, res, target)
    if os.path.lexists(destination):
        raise ActionError(f"{ctx.short(destination)} already exists")
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    if link:
        os.symlink(source, destination)
    elif is_dir(source):
        shutil.copytree(source, destination, ignore=COPY_IGNORE, symlinks=True)
    else:
        os.makedirs(destination)
        shutil.copyfile(source, os.path.join(destination, "SKILL.md"))


def transfer_agent(ctx: Context, res: dict, target: Harness):
    destination, body = agent_plan(res, target)
    if os.path.lexists(destination):
        raise ActionError(f"{ctx.short(destination)} already exists")
    write_text_atomic(destination, body)


def transfer_preview(res: dict, target_id: str, options: Optional[dict] = None) -> str:
    """Where a transfer would land (for display only)."""
    ctx = Context(options)
    try:
        target = harness(ctx, target_id)
        if res["kind"] == "mcp":
            return target.mcp_target()
        if res["kind"] == "skill":
            dest, link = skill_plan(ctx, res, target)
            return dest + (" -> " + ctx.short(res["realPath"]) if link else "")
        if res["kind"] == "agent":
            return agent_plan(res, target)[0]
        return "agy plugin install" if target_id == "agy" else ""
    except (ActionError, NotImplementedError, KeyError, OSError, ValueError):
        return ""


def compact_resource_location(res: dict, home: Optional[str] = None) -> str:
    path = res["path"]
    if res["kind"] == "skill" and not res["control"]["type"] == "stashed":
        path = os.path.dirname(path) + os.sep
    return compact_path(path, home)
