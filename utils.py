"""Shared helpers: paths, config file IO, frontmatter, TOML and terminal input."""

import copy
import datetime as _dt
import json
import os
import re
import select
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


def scandir(dir_path: str) -> List[os.DirEntry]:
    try:
        return sorted(os.scandir(dir_path), key=lambda e: e.name)
    except OSError:
        return []


def is_dir(path: str) -> bool:
    try:
        return os.path.isdir(path)
    except OSError:
        return False


def compact_path(location: str, home: Optional[str] = None) -> str:
    home = home or os.path.expanduser("~")
    if location == home:
        return "~"
    if location.startswith(home + os.sep):
        return "~" + location[len(home) :]
    return location


def expand_user(path: str, home: str) -> str:
    if path == "~":
        return home
    if path.startswith("~/"):
        return os.path.join(home, path[2:])
    return path


def name_from_path(file_path: str) -> str:
    p = Path(file_path)
    return p.stem if p.suffix and not is_dir(file_path) else p.name


def is_within(path: str, root: str) -> bool:
    path, root = os.path.abspath(path), os.path.abspath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def remove_path(path: str):
    """Delete a file, directory or symlink. Symlinks are unlinked, never followed."""
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


_BACKED_UP: set = set()
BACKUP_KEEP = 30


def backup_root(app_dir: str) -> str:
    return os.path.join(app_dir, "backups")


_SESSION_STAMP = time.strftime("%Y%m%d-%H%M%S")


def backup_file(file_path: str, app_dir: Optional[str]):
    """Copy a config file into the app backup folder once per session."""
    if not app_dir or file_path in _BACKED_UP or not os.path.isfile(file_path):
        return
    _BACKED_UP.add(file_path)
    target_dir = os.path.join(backup_root(app_dir), _SESSION_STAMP)
    os.makedirs(target_dir, exist_ok=True)
    flat = os.path.abspath(file_path).strip(os.sep).replace(os.sep, "%")
    shutil.copy2(file_path, os.path.join(target_dir, flat))
    sessions = sorted(scandir(backup_root(app_dir)), key=lambda e: e.name)
    for old in sessions[:-BACKUP_KEEP]:
        shutil.rmtree(old.path, ignore_errors=True)


def write_text_atomic(file_path: str, body: str, app_dir: Optional[str] = None):
    """Write a file atomically, keeping its permissions and backing it up first."""
    target = os.path.realpath(file_path) if os.path.islink(file_path) else file_path
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    backup_file(target, app_dir)
    mode = os.stat(target).st_mode & 0o7777 if os.path.exists(target) else None
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target) or ".", prefix=".agent-share-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def strip_json_comments(text: str) -> str:
    """Remove // and /* */ comments and trailing commas outside of strings."""
    chunks, i, n = [], 0, len(text)
    while i < n:
        if text[i] == '"':
            end = i + 1
            while end < n and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            chunks.append(text[i:end + 1])
            i = end + 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            if text[i] in "}]":
                j = len(chunks) - 1
                while j >= 0 and chunks[j].isspace():
                    j -= 1
                if j >= 0 and chunks[j] == ",":
                    del chunks[j]
            chunks.append(text[i])
            i += 1
    return "".join(chunks)


class ConfigError(Exception):
    pass


def read_json(file_path: str, default: Any = None) -> Any:
    """Read JSON (comments and trailing commas tolerated). Missing file -> default."""
    fallback = {} if default is None else default
    if not os.path.exists(file_path):
        return fallback
    text = Path(file_path).read_text(encoding="utf-8")
    if not text.strip():
        return fallback
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        try:
            return json.loads(strip_json_comments(text))
        except json.JSONDecodeError as err:
            raise ConfigError(f"{compact_path(file_path)}: invalid JSON ({err})")


def write_json(file_path: str, data: Any, app_dir: Optional[str] = None):
    write_text_atomic(file_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", app_dir)


def read_toml(file_path: str) -> dict:
    if not os.path.exists(file_path):
        return {}
    try:
        return tomllib.loads(Path(file_path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{compact_path(file_path)}: invalid TOML ({err})")


def update_json(file_path: str, mutate: Callable[[Any], Any], app_dir: Optional[str] = None):
    data = read_json(file_path)
    if not isinstance(data, dict):
        raise ConfigError(f"{compact_path(file_path)}: expected a JSON object")
    mutate(data)
    write_json(file_path, data, app_dir)


_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def toml_key(key: Any) -> str:
    text = str(key)
    return text if _BARE_KEY.match(text) else json.dumps(text, ensure_ascii=False)


def toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value != value:
            return "nan"
        if isinstance(value, float) and value in (float("inf"), float("-inf")):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(x) for x in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{toml_key(k)} = {toml_value(v)}" for k, v in value.items()) + " }"
    raise TypeError(f"Cannot write {type(value).__name__} to TOML")


def _is_table_array(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(x, dict) for x in value)


def dump_toml(data: dict, prefix: Tuple[str, ...] = ()) -> str:
    """Serialize a dict as TOML using standard and array tables."""
    lines: List[str] = []

    def emit(path: Tuple[str, ...], table: dict, header: Optional[str]):
        scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict) and not _is_table_array(v)]
        if header is not None and (scalars or not any(isinstance(v, dict) for v in table.values())):
            if lines:
                lines.append("")
            lines.append(header)
        for k, v in scalars:
            lines.append(f"{toml_key(k)} = {toml_value(v)}")
        for k, v in table.items():
            sub = path + (str(k),)
            dotted = ".".join(toml_key(x) for x in sub)
            if isinstance(v, dict):
                emit(sub, v, f"[{dotted}]")
            elif _is_table_array(v):
                for item in v:
                    if lines:
                        lines.append("")
                    lines.append(f"[[{dotted}]]")
                    emit(sub, item, None)

    emit(prefix, data, None if not prefix else "[" + ".".join(toml_key(x) for x in prefix) + "]")
    return "\n".join(lines).strip() + "\n"


_HEADER_RE = re.compile(r"^\s*(\[\[?)(.+?)(\]\]?)\s*(#.*)?$")


def _header_path(line: str) -> Optional[Tuple[Tuple[str, ...], bool]]:
    m = _HEADER_RE.match(line)
    if not m or len(m.group(1)) != len(m.group(3)):
        return None
    try:
        node: Any = tomllib.loads(f"{m.group(1)}{m.group(2)}{m.group(3)}\n")
    except tomllib.TOMLDecodeError:
        return None
    path: List[str] = []
    while isinstance(node, dict) and len(node) == 1:
        key = next(iter(node))
        path.append(key)
        node = node[key]
        if isinstance(node, list):
            node = node[-1] if node else {}
    return tuple(path), m.group(1) == "[["


def toml_sections(text: str) -> List[dict]:
    """Split TOML text into sections: [{start, end, path, array}] (line indexes)."""
    lines = text.splitlines(keepends=True)
    sections = [{"start": 0, "end": 0, "path": (), "array": False}]
    in_multiline = None
    for idx, line in enumerate(lines):
        if in_multiline:
            if line.count(in_multiline) % 2 == 1:
                in_multiline = None
            continue
        stripped = line.lstrip()
        if stripped.startswith("[") and (parsed := _header_path(line)):
            sections[-1]["end"] = idx
            sections.append({"start": idx, "end": idx, "path": parsed[0], "array": parsed[1]})
            continue
        for quote in ('"""', "'''"):
            if line.count(quote) % 2 == 1:
                in_multiline = quote
                break
    sections[-1]["end"] = len(lines)
    return sections


def _key_line_index(lines: List[str], section: dict, key: str) -> Optional[int]:
    pattern = re.compile(r"^\s*(" + re.escape(key) + "|" + re.escape(json.dumps(key)) + r"|'" + re.escape(key) + r"')\s*=")
    first = section["start"] + (1 if section["path"] else 0)
    for idx in range(first, section["end"]):
        if pattern.match(lines[idx]):
            return idx
    return None


def _insert_index(lines: List[str], section: dict) -> int:
    idx = section["end"]
    floor = section["start"] + (1 if section["path"] else 0)
    while idx > floor and not lines[idx - 1].strip():
        idx -= 1
    return idx


def _ensure_newline(lines: List[str]):
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"


def toml_text_set(text: str, table: Tuple[str, ...], key: str, value: Any, array_match: Optional[Callable[[dict], bool]] = None) -> str:
    """Set `key = value` inside [table] (or a matching [[table]] item)."""
    lines = text.splitlines(keepends=True)
    _ensure_newline(lines)
    sections = toml_sections("".join(lines))
    target = None
    for sec in sections:
        if sec["path"] != table:
            continue
        if array_match is None and not sec["array"]:
            target = sec
            break
        if array_match is not None and sec["array"]:
            body = tomllib.loads("".join(lines[sec["start"] + 1 : sec["end"]]))
            if array_match(body):
                target = sec
                break
    line = f"{toml_key(key)} = {toml_value(value)}\n"
    if target is None:
        if array_match is not None:
            raise KeyError("array item not found")
        header = "[" + ".".join(toml_key(x) for x in table) + "]\n"
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.extend([header, line])
        return "".join(lines)
    existing = _key_line_index(lines, target, key)
    if existing is not None:
        lines[existing] = line
    else:
        lines.insert(_insert_index(lines, target), line)
    return "".join(lines)


def toml_text_remove(text: str, table: Tuple[str, ...], array_match: Optional[Callable[[dict], bool]] = None) -> str:
    """Remove [table] with all its sub-tables, or the [[table]] items matching array_match."""
    lines = text.splitlines(keepends=True)
    keep = [True] * len(lines)
    for sec in toml_sections(text):
        if not sec["path"]:
            continue
        if array_match is None:
            hit = sec["path"][: len(table)] == table
        else:
            hit = sec["array"] and sec["path"] == table and array_match(
                tomllib.loads("".join(lines[sec["start"] + 1 : sec["end"]]))
            )
        if hit:
            for idx in range(sec["start"], sec["end"]):
                keep[idx] = False
    while lines and not keep[-1]:
        last = max((i for i, k in enumerate(keep) if k), default=None)
        if last is None or lines[last].strip():
            break
        keep[last] = False
    return "".join(line for line, k in zip(lines, keep) if k)


def toml_text_drop_key(text: str, table: Tuple[str, ...], key: str) -> str:
    """Delete the `key = ...` line from [table]."""
    lines = text.splitlines(keepends=True)
    for sec in toml_sections(text):
        if sec["path"] == table and not sec["array"]:
            idx = _key_line_index(lines, sec, key)
            if idx is not None:
                del lines[idx]
            break
    return "".join(lines)


def toml_text_append(text: str, body: str) -> str:
    text = text.rstrip("\n")
    return (text + "\n\n" if text else "") + body.rstrip("\n") + "\n"


def _prune_empty(value: Any) -> Any:
    """Drop empty tables so `[a]` with no keys compares equal to no `[a]` at all."""
    if isinstance(value, dict):
        pruned = {k: _prune_empty(v) for k, v in value.items()}
        return {k: v for k, v in pruned.items() if v != {}}
    if isinstance(value, list):
        return [_prune_empty(v) for v in value]
    return value


def edit_toml_file(
    file_path: str,
    text_op: Callable[[str], str],
    data_op: Callable[[dict], None],
    app_dir: Optional[str] = None,
):
    """Apply an edit as a minimal text change; fall back to a full rewrite when the
    text change does not produce exactly the expected data."""
    text = Path(file_path).read_text(encoding="utf-8") if os.path.exists(file_path) else ""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{compact_path(file_path)}: invalid TOML ({err})")
    expected = copy.deepcopy(data)
    data_op(expected)
    if _prune_empty(expected) == _prune_empty(data):
        return
    try:
        new_text = text_op(text)
        if _prune_empty(tomllib.loads(new_text)) != _prune_empty(expected):
            raise ValueError("mismatch")
    except Exception:
        new_text = dump_toml(expected)
    write_text_atomic(file_path, new_text, app_dir)


def split_frontmatter(text: str) -> Tuple[Optional[str], str]:
    if not text.startswith("---"):
        return None, text
    match = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not match:
        return None, text
    return match.group(1), text[match.end() :]


def _yaml_scalar(raw: str) -> Any:
    raw = raw.strip()
    if not raw:
        return ""
    if raw[0] in "\"'" and raw[-1] == raw[0] and len(raw) >= 2:
        inner = raw[1:-1]
        return inner.replace("''", "'") if raw[0] == "'" else inner.replace('\\"', '"')
    if raw.startswith("[") and raw.endswith("]"):
        return [_yaml_scalar(x) for x in raw[1:-1].split(",") if x.strip()]
    if raw in ("true", "True"):
        return True
    if raw in ("false", "False"):
        return False
    return re.sub(r"\s+#.*$", "", raw)


def parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    """Parse top-level keys of a YAML frontmatter block (scalars, lists, block text)."""
    block, body = split_frontmatter(text)
    if block is None:
        return {}, text
    result: Dict[str, Any] = {}
    lines = block.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", line)
        i += 1
        if not m:
            continue
        key, rest = m.group(1), m.group(2)
        nested = []
        while i < len(lines) and (not lines[i].strip() or lines[i][:1] in (" ", "\t")):
            nested.append(lines[i])
            i += 1
        if rest.strip() in ("|", "|-", ">", ">-", "|+", ">+"):
            texts = [x.strip() for x in nested]
            result[key] = ("\n" if rest.strip().startswith("|") else " ").join(texts).strip()
        elif not rest.strip() and any(x.strip().startswith("- ") for x in nested):
            result[key] = [_yaml_scalar(x.strip()[2:]) for x in nested if x.strip().startswith("- ")]
        elif not rest.strip() and nested:
            result[key] = " ".join(x.strip() for x in nested if x.strip())
        else:
            value = _yaml_scalar(rest)
            if nested and isinstance(value, str):
                value = " ".join([value] + [x.strip() for x in nested if x.strip()])
            result[key] = value
    return result, body


def yaml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(yaml_value(x) for x in value) + "]"
    text = str(value)
    if text == "" or re.search(r"[:#\[\]{}&*!|>'\"%@`,]|^\s|\s$|^-", text) or "\n" in text:
        return json.dumps(text, ensure_ascii=False)
    return text


def render_frontmatter(fields: Dict[str, Any], body: str) -> str:
    head = "\n".join(f"{k}: {yaml_value(v)}" for k, v in fields.items() if v not in (None, ""))
    return f"---\n{head}\n---\n\n{body.lstrip()}"


def frontmatter_name(file_path: str) -> Optional[str]:
    try:
        name = parse_frontmatter(Path(file_path).read_text(encoding="utf-8"))[0].get("name")
    except (OSError, UnicodeDecodeError):
        return None
    text = str(name).strip() if name else ""
    return text or None


CHAR_KEYS = {
    "\x01": "ctrl+a",
    "\x03": "ctrl+c",
    "\x06": "ctrl+f",
    "\x15": "ctrl+u",
    "\r": "return",
    "\n": "return",
    "\x08": "backspace",
    "\x7f": "backspace",
    "\t": "tab",
    " ": "space",
}
ESCAPE_KEYS = {
    "[A": "up", "[B": "down", "[C": "right", "[D": "left",
    "OA": "up", "OB": "down", "OC": "right", "OD": "left",
    "[H": "home", "[F": "end", "OH": "home", "OF": "end",
    "[1~": "home", "[4~": "end", "[7~": "home", "[8~": "end",
    "[3~": "delete", "[5~": "pageup", "[6~": "pagedown", "[Z": "shift+tab",
}


def _read_byte(fd: int, timeout: Optional[float]) -> Optional[bytes]:
    ready, _, _ = select.select([fd], [], [], timeout)
    return os.read(fd, 1) if ready else None


def get_key(timeout: Optional[float] = None) -> Tuple[Optional[str], Optional[str]]:
    """Read one key press from stdin (terminal must be in cbreak/raw mode).

    Returns (key_name, char). key_name is None when the timeout expires."""
    fd = sys.stdin.fileno()
    first = _read_byte(fd, timeout)
    if first is None:
        return None, None
    if first == b"\x1b":
        seq = b""
        while len(seq) < 8 and (nxt := _read_byte(fd, 0.03)) is not None:
            seq += nxt
            if len(seq) >= 2 and (seq[-1:].isalpha() or seq[-1:] == b"~"):
                break
        if not seq:
            return "escape", None
        return ESCAPE_KEYS.get(seq.decode("latin-1"), "unknown"), None
    width = 4 if first[0] >= 0xF0 else 3 if first[0] >= 0xE0 else 2 if first[0] >= 0xC0 else 1
    raw = first
    while len(raw) < width and (nxt := _read_byte(fd, 0.05)) is not None:
        raw += nxt
    ch = raw.decode("utf-8", errors="replace")
    if ch in CHAR_KEYS:
        return CHAR_KEYS[ch], ch
    return ch, ch
