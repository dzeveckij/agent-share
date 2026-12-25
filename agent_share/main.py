#!/usr/bin/env python3
"""agent-share: inspect, toggle, delete and share AI CLI assets from one TUI."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from typing import Callable, Dict, List, Optional, Tuple

from .manager import (
    HARNESSES,
    KINDS,
    ActionError,
    compact_resource_location,
    disable_plan,
    inventory,
    load_settings,
    matching_resources,
    remove_resources,
    repair_link,
    save_settings,
    set_enabled,
    shown_clis,
    tool_display_name,
    transfer,
    transfer_preview,
)
from .utils import ConfigError, compact_path, get_key

KIND_FILTERS = ["all"] + KINDS
SORT_MODES = ["name", "kind", "cli", "state"]
ALT_SCREEN_ON, ALT_SCREEN_OFF = "\x1b[?1049h", "\x1b[?1049l"
HIDE_CURSOR, SHOW_CURSOR = "\x1b[?25l", "\x1b[?25h"
SHORT_NAMES = {cls.id: cls.short for cls in HARNESSES}
BROKEN_HINT = "Broken links can't be {action}; press f to repair or d to delete."
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

HINTS = [
    ("space", "mark"), ("enter", "share"), ("e", "on/off"), ("d", "delete"), ("b", "defaults"), ("a", "in all"), ("h", "CLIs"),
    ("/", "search"), ("o", "open"), ("z", "edit"), ("r", "rescan"),
]
HELP = [
    ("↑ ↓  PgUp PgDn  Home End", "move"),
    ("← →", "switch CLI tab"),
    ("space", "mark / unmark row"),
    ("ctrl+a", "mark all visible rows (again to clear)"),
    ("enter", "share marked rows: pick which CLIs should have them"),
    ("e", "enable / disable"),
    ("d  delete", "delete (press twice to confirm)"),
    ("f", "repair broken skill links (search “broken” to find them)"),
    ("k", "cycle kind filter"),
    ("s", "cycle sort"),
    ("b", "show / hide defaults that ship with a CLI"),
    ("a", "show / hide items every CLI already has"),
    ("h", "choose which CLIs to show (remembered, like s, b and a)"),
    ("/  ctrl+f", "search"),
    ("o", "open location in file manager"),
    ("z", "open in $EDITOR"),
    ("r", "rescan"),
    ("esc", "clear marks / cancel"),
    ("?", "toggle this help"),
    ("q  ctrl+c", "quit"),
]


def default_state(message: str = "") -> dict:
    return {
        "cliFilter": "all",
        "kindFilter": "all",
        "sortBy": "name",
        "showDefaults": False,
        "hideShared": False,
        "cursor": 0,
        "marked": set(),
        "message": message,
        "searchMode": False,
        "searchQuery": "",
        "deleteConfirm": None,
        "help": False,
        "transfer": None,
        "cliMenu": None,
    }


def restore_view(state: dict, options: dict):
    saved = load_settings(options)
    if saved.get("sortBy") in SORT_MODES:
        state["sortBy"] = saved["sortBy"]
    for key in ("showDefaults", "hideShared"):
        state[key] = saved.get(key) is True
    if "hiddenClis" not in saved:  # first run: ask which CLIs to show
        state["cliMenu"] = 0


def cycle(options: List[str], current: str, delta: int = 1) -> str:
    return options[(options.index(current) + delta) % len(options)] if current in options else options[0]


def move(cursor: int, delta: int, size: int, wrap: bool = True) -> int:
    if size <= 0:
        return 0
    if wrap and abs(delta) == 1:
        return (cursor + delta) % size
    return max(0, min(size - 1, cursor + delta))


def resource_matches(res: dict, state: dict) -> bool:
    if state["cliFilter"] != "all" and res["cliId"] != state["cliFilter"]:
        return False
    if state["kindFilter"] != "all" and res["kind"] != state["kindFilter"]:
        return False
    query = state["searchQuery"].strip().lower()
    if not query:
        return True
    haystack = " ".join(
        [res["name"], res["kind"], res["cliId"], res["cliLabel"], res["path"], res["scope"], json.dumps(res.get("details", {}))]
        + (["broken"] if res.get("broken") else [])
    ).lower()
    return all(term in haystack for term in query.split())


def make_row(resources: List[dict], home: Optional[str] = None) -> dict:
    resources = sorted(resources, key=lambda r: (r["cliLabel"], r["scope"], r["path"]))
    states = {r["enabled"] for r in resources}
    first = resources[0]
    return {
        "key": f"{first['kind']}:{first['name']}",
        "kind": first["kind"],
        "name": first["name"],
        "enabled": first["enabled"] if len(states) == 1 else "mixed",
        "broken": any(r.get("broken") for r in resources),
        "resources": resources,
        "locations": sorted({compact_resource_location(r, home) for r in resources}),
    }


def build_rows(inv: dict, state: dict) -> List[dict]:
    groups: Dict[Tuple[str, str], List[dict]] = {}
    shown = {c["id"] for c in shown_clis(inv)}
    for res in inv["resources"]:
        if res["cliId"] in shown and resource_matches(res, state):
            groups.setdefault((res["kind"], res["name"]), []).append(res)
    if not state["showDefaults"]:
        groups = {key: items for key, items in groups.items() if not all(r.get("default") for r in items)}
    if state["hideShared"]:
        configured = [c for c in shown_clis(inv) if c["status"] == "configured"]
        owners: Dict[Tuple[str, str], set] = {}
        for res in inv["resources"]:
            if not res.get("broken"):
                owners.setdefault((res["kind"], res["name"]), set()).add(res["cliId"])
        groups = {
            key: items for key, items in groups.items()
            if any(c["id"] not in owners.get(key, set()) for c in configured if key[0] in c["accepts"] or key[0] == "plugin")
        }
    rows = [make_row(items) for items in groups.values()]
    sorters = {
        "name": lambda r: (r["name"].lower(), r["kind"]),
        "kind": lambda r: (KINDS.index(r["kind"]), r["name"].lower()),
        "cli": lambda r: (r["resources"][0]["cliLabel"], r["kind"], r["name"].lower()),
        "state": lambda r: ({True: 0, "mixed": 1, False: 2}[r["enabled"]], r["name"].lower()),
    }
    return sorted(rows, key=sorters.get(state["sortBy"], sorters["name"]))


def clamp_cursor(state: dict, rows: List[dict]):
    state["cursor"] = max(0, min(state["cursor"], len(rows) - 1)) if rows else 0


def current_row(rows: List[dict], state: dict) -> Optional[dict]:
    return rows[state["cursor"]] if 0 <= state["cursor"] < len(rows) else None


def selection(inv: dict, rows: List[dict], state: dict) -> List[dict]:
    """Marked resources, or the resources of the row under the cursor."""
    if state["marked"]:
        return [r for r in inv["resources"] if r["id"] in state["marked"]]
    row = current_row(rows, state)
    return list(row["resources"]) if row else []


def run_each(items: List[dict], action: Callable[[dict], str]) -> Tuple[int, List[str]]:
    done, failures = 0, []
    for item in items:
        try:
            action(item)
            done += 1
        except (ActionError, ConfigError, OSError, ValueError) as err:
            failures.append(f"{item['name']} ({tool_display_name(item['cliLabel'])}): {err}")
    return done, failures


def summarize(verb: str, done: int, failures: List[str]) -> str:
    text = f"{verb} {done} item(s)." if done else ""
    if failures:
        text += (" " if text else "") + f"{len(failures)} failed: " + "; ".join(failures[:3])
        if len(failures) > 3:
            text += f"; +{len(failures) - 3} more"
    return text or "Nothing to do."


def toggle_selected(inv: dict, rows: List[dict], state: dict, options: dict) -> bool:
    selected = selection(inv, rows, state)
    if not selected:
        state["message"] = "Nothing selected."
        return False
    selected = [r for r in selected if not r.get("broken")]
    if not selected:
        state["message"] = BROKEN_HINT.format(action="toggled")
        return False
    target = not all(r["enabled"] for r in selected)
    pending = [r for r in (selected if target else disable_plan(selected, inv)) if r["enabled"] != target]
    done, failures = run_each(pending, lambda r: set_enabled(r, target, inv, options))
    state["message"] = summarize("Enabled" if target else "Disabled", done, failures)
    return done > 0


def delete_selected(inv: dict, rows: List[dict], state: dict, options: dict) -> bool:
    selected = selection(inv, rows, state)
    if not selected:
        state["message"] = "Nothing selected to delete."
        return False
    ids = frozenset(r["id"] for r in selected)
    if state["deleteConfirm"] != ids:
        state["deleteConfirm"] = ids
        tools = sorted({tool_display_name(r["cliLabel"]) for r in selected})
        state["message"] = f"Delete {len(selected)} item(s) from {', '.join(tools)}? Press d again to confirm, esc to cancel."
        return False
    state["deleteConfirm"] = None
    try:
        messages = remove_resources(selected, inv, options)
        state["message"] = summarize("Deleted", len(messages), [])
        if any(m.startswith("Hid") for m in messages):
            state["message"] += " Shared skills were hidden instead of deleted."
    except (ActionError, ConfigError, OSError) as err:
        state["message"] = f"Delete stopped: {err}"
    state["marked"].clear()
    return True


def repair_selected(inv: dict, rows: List[dict], state: dict, options: dict) -> bool:
    broken = [r for r in selection(inv, rows, state) if r.get("broken")]
    if not broken:
        state["message"] = "No broken links in the selection."
        return False
    done, failures = run_each(broken, lambda r: repair_link(r, inv, options))
    state["message"] = summarize("Repaired", done, failures)
    return done > 0


def transfer_targets(inv: dict, selected: List[dict]) -> List[dict]:
    kinds = {r["kind"] for r in selected}
    return [
        cli
        for cli in shown_clis(inv)
        if cli["status"] == "configured" and (kinds <= set(cli["accepts"]) or matching_resources(inv, cli["id"], selected))
    ]


def open_transfer(inv: dict, rows: List[dict], state: dict):
    selected = selection(inv, rows, state)
    if not selected:
        state["message"] = "Nothing selected."
        return
    if all(r.get("broken") for r in selected):
        state["message"] = BROKEN_HINT.format(action="shared")
        return
    targets = transfer_targets(inv, selected)
    checked = {cli["id"] for cli in targets if matching_resources(inv, cli["id"], selected)}
    state["transfer"] = {"checked": checked, "initial": set(checked), "cursor": 0, "confirm": False}
    state["message"] = "space/1-9 toggle a CLI, enter apply, esc cancel."


def transfer_plan(inv: dict, state: dict, selected: List[dict]) -> Tuple[List[Tuple[dict, str]], List[dict]]:
    """(resources to add as (resource, cli id), resources to remove)."""
    checked = state["transfer"]["checked"]
    adds, removes = [], []
    unique: Dict[Tuple[str, str], dict] = {}
    for res in sorted(selected, key=lambda r: (not r["enabled"], r["control"]["type"] == "stashed")):
        if not res.get("broken"):
            unique.setdefault((res["kind"], res["name"]), res)
    for cli in transfer_targets(inv, selected):
        existing = matching_resources(inv, cli["id"], selected)
        if cli["id"] in checked:
            have = {(r["kind"], r["name"]) for r in existing if r["enabled"]}
            adds += [(res, cli["id"]) for key, res in unique.items() if key not in have and res["kind"] in cli["accepts"]]
        elif cli["id"] in state["transfer"]["initial"]:
            removes += existing
    return adds, removes


def apply_transfer(inv: dict, rows: List[dict], state: dict, options: dict) -> bool:
    selected = selection(inv, rows, state)
    adds, removes = transfer_plan(inv, state, selected)
    if removes and not state["transfer"]["confirm"]:
        tools = sorted({tool_display_name(r["cliLabel"]) for r in removes})
        state["transfer"]["confirm"] = True
        state["message"] = f"This removes {len(removes)} item(s) from {', '.join(tools)}. Press enter again to confirm."
        return False
    done, failures = run_each(
        [dict(res, _target=cli_id) for res, cli_id in adds],
        lambda r: transfer(r, r["_target"], inv, options),
    )
    removed = 0
    if removes:
        try:
            if done:
                inv = inventory(options)
                removes = transfer_plan(inv, state, selected)[1]
            removed = len(remove_resources(removes, inv, options))
        except (ActionError, ConfigError, OSError) as err:
            failures.append(str(err))
    state["transfer"] = None
    state["marked"].clear()
    parts = ([f"Shared {done} item(s)"] if done else []) + ([f"removed {removed}"] if removed else [])
    message = ", ".join(parts) + "." if parts else "Nothing changed."
    if failures:
        message += f" {len(failures)} failed: " + "; ".join(failures[:3])
    state["message"] = message
    return bool(done or removed)


def open_location(row: Optional[dict], state: dict):
    if not row:
        state["message"] = "No resource selected."
        return
    res = preferred_resource(row, state)
    path = res["openPath"]
    target = path if os.path.isdir(path) else os.path.dirname(path)
    if sys.platform == "darwin":
        cmd = ["open", "-R", path] if os.path.isfile(path) else ["open", target]
    elif shutil.which("xdg-open"):
        cmd = ["xdg-open", target]
    else:
        state["message"] = f"No file opener found. Path: {compact_path(path)}"
        return
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    state["message"] = f"Opened {compact_path(target)}"


def editor_command(path: str) -> List[str]:
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if editor:
        return [*shlex.split(editor), path]
    if sys.platform == "darwin":
        return ["open", "-t", path]
    return ["vi", path]


def preferred_resource(row: dict, state: dict) -> dict:
    if state["cliFilter"] != "all":
        for res in row["resources"]:
            if res["cliId"] == state["cliFilter"]:
                return res
    return next((r for r in row["resources"] if not r["linked"]), row["resources"][0])


def palette(enabled: bool) -> Dict[str, Callable[[str], str]]:
    def wrap(code: str) -> Callable[[str], str]:
        return (lambda v: f"\x1b[{code}m{v}\x1b[0m") if enabled else (lambda v: v)

    hues = ("35", "33", "94", "92", "95", "96", "93", "38;5;208", "38;5;141", "38;5;43")
    return {
        **{cli_id: wrap(hues[i % len(hues)]) for i, cli_id in enumerate(SHORT_NAMES)},
        "accent": wrap("36"), "heading": wrap("1"), "kind": wrap("35"), "muted": wrap("2"),
        "ok": wrap("32"), "warn": wrap("33"), "err": wrap("31"), "selected": wrap("7"), "title": wrap("1;36"),
        "claude": wrap("38;5;209"), "codex": wrap("32"), "agy": wrap("34"), "pi": wrap("36"),
    }


def visible_len(text: str) -> int:
    return len(ANSI_RE.sub("", text))


def fit(text: str, width: int) -> str:
    """Truncate to `width` visible characters, keeping ANSI codes intact."""
    if visible_len(text) <= width:
        return text
    out, count, i = [], 0, 0
    while i < len(text) and count < max(0, width - 1):
        m = ANSI_RE.match(text, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        out.append(text[i])
        count += 1
        i += 1
    return "".join(out) + "…" + ("\x1b[0m" if "\x1b[" in text else "")


def cell(text: str, width: int) -> str:
    text = fit(text, width)
    return text + " " * max(0, width - visible_len(text))


def state_label(value, color, broken: bool = False) -> str:
    if broken:
        return color["err"]("broken")
    return color["warn"]("mixed") if value == "mixed" else color["ok"]("on") if value else color["muted"]("off")


def tools_label(row: dict, color) -> str:
    by_cli: Dict[str, List[dict]] = {}
    for res in row["resources"]:
        by_cli.setdefault(res["cliId"], []).append(res)
    parts = []
    for cli_id, items in by_cli.items():
        name = tool_display_name(items[0]["cliLabel"])
        if all(r.get("broken") for r in items):
            parts.append(color["err"](name + "!"))
        else:
            parts.append(color[cli_id](name) if any(r["enabled"] for r in items) else color["muted"](name + "×"))
    return " ".join(parts)


def column_widths(width: int) -> Dict[str, int]:
    name = max(14, min(36, width // 4))
    tools = max(22, width // 5)
    location = max(10, width - (2 + 5 + 4 + name + 1 + 7 + 7 + tools + 1))
    return {"name": name, "tools": tools, "location": location}


def render_header(inv: dict, state: dict, color, width: int) -> List[str]:
    tabs = []
    for cli_id, label in [("all", "All")] + [(c["id"], tool_display_name(c["label"])) for c in shown_clis(inv)]:
        count = len(build_rows(inv, {**state, "cliFilter": cli_id}))
        missing = cli_id != "all" and next(c for c in inv["clis"] if c["id"] == cli_id)["status"] == "missing"
        text = f" {label} {count} "
        tabs.append(color["selected"](text) if state["cliFilter"] == cli_id else color["muted"](text) if missing else text)
    filters = f"kind (k) {color['accent'](state['kindFilter'])}  sort (s) {color['accent'](state['sortBy'])}"
    if state["marked"]:
        filters += f"  marked {color['accent'](str(len(state['marked'])))}"
    shown = len(build_rows(inv, state))
    hidden = [
        f"{count} {label}"
        for count, label in [
            (len(build_rows(inv, {**state, "showDefaults": True})) - shown, "defaults hidden (b)"),
            (len(build_rows(inv, {**state, "hideShared": False})) - shown, "in every CLI hidden (a)"),
            (len(inv["clis"]) - len(shown_clis(inv)), "CLIs hidden (h)"),
        ]
        if count
    ]
    lines = [f"{color['title']('agent-share')}  {color['muted']('  '.join(['? help  q quit'] + hidden))}", tabs[0]]
    for part in tabs[1:] + ["  " + filters]:
        if visible_len(lines[-1]) + 1 + visible_len(part) <= width:
            lines[-1] += " " + part
        else:
            lines.append(part)
    if state["searchMode"] or state["searchQuery"]:
        cursor = color["selected"](" ") if state["searchMode"] else ""
        lines.append(f"search: {state['searchQuery']}{cursor}")
    return lines


def render_rows(rows: List[dict], state: dict, height: int, width: int, color) -> List[str]:
    cols = column_widths(width)
    header = color["muted"](
        "  " + "#".rjust(4) + "     " + cell("name", cols["name"]) + " " + cell("kind", 7) + cell("state", 7) + cell("tools", cols["tools"]) + " location"
    )
    if not rows:
        return [header, "  No resources match the current filters."]
    body = max(3, height)
    start = max(0, min(state["cursor"] - body // 2, len(rows) - body))
    lines = [header]
    for idx in range(start, min(len(rows), start + body)):
        row = rows[idx]
        marked = sum(1 for r in row["resources"] if r["id"] in state["marked"])
        box = color["accent"]("[x]") if marked == len(row["resources"]) else color["warn"]("[~]") if marked else "[ ]"
        pointer = color["accent"]("›") if idx == state["cursor"] else " "
        line = (
            f"{pointer} {str(idx + 1).rjust(4)} {box} {cell(row['name'], cols['name'])} {cell(color['kind'](row['kind']), 7)}"
            f"{cell(state_label(row['enabled'], color, row['broken']), 7)}{cell(tools_label(row, color), cols['tools'])} "
            f"{color['muted'](', '.join(row['locations']))}"
        )
        if idx == state["cursor"] and color["selected"]("") != "":
            plain = ANSI_RE.sub("", fit(line, width))
            line = color["selected"](plain + " " * max(0, width - len(plain)))
        lines.append(line)
    if len(rows) > body:
        lines.append(color["muted"](f"  {start + 1}-{min(len(rows), start + body)} of {len(rows)}"))
    return lines


def render_details(row: Optional[dict], color, home: Optional[str] = None) -> List[str]:
    if not row:
        return []
    lines = [color["heading"](f"{row['kind']} · {row['name']}")]
    for res in row["resources"]:
        where = compact_path(res["path"], home)
        if res["linked"]:
            where += " → " + compact_path(res["realPath"], home)
            if res.get("broken"):
                where += color["err"]("  (missing: f repairs, d deletes the link)")
        if res["control"]["type"] == "stashed":
            where += color["muted"]("  (parked in agent-share stash)")
        extra = ""
        if res.get("sharedWith"):
            extra = color["muted"](f"  shared with {', '.join(SHORT_NAMES.get(c, c) for c in res['sharedWith'])}")
        cli = color[res["cliId"]](tool_display_name(res["cliLabel"]).ljust(9))
        status = state_label(res["enabled"], color, res.get("broken", False))
        lines.append(f"  {cli} {status}  {color['muted'](res['scope'].ljust(8))} {where}{extra}")
    if row["kind"] == "mcp":
        res = row["resources"][0]
        details = res["details"] if isinstance(res["details"], dict) else {}
        target = details.get("command") or details.get("url") or details.get("serverUrl") or details.get("httpUrl") or ""
        target = " ".join(map(str, target)) if isinstance(target, list) else target
        args = " ".join(str(a) for a in details.get("args", []) or [])
        if target:
            lines.append(color["muted"](f"  runs: {target} {args}".rstrip()))
    return lines


def render_transfer(inv: dict, rows: List[dict], state: dict, color, options: dict) -> List[str]:
    selected = selection(inv, rows, state)
    targets = transfer_targets(inv, selected)
    names = sorted({r["name"] for r in selected})
    lines = [
        color["heading"](f"Share {len(names)} item(s): ") + ", ".join(names[:6]) + (f" +{len(names) - 6}" if len(names) > 6 else ""),
        color["muted"]("  checked = the CLI should have it; unchecking a CLI that has it removes it there"),
        "",
    ]
    if not targets:
        return lines + ["  No CLI accepts this selection."]
    t = state["transfer"]
    for i, cli in enumerate(targets):
        existing = matching_resources(inv, cli["id"], selected)
        checked = cli["id"] in t["checked"]
        box = color["accent"]("[x]") if checked else "[ ]"
        pointer = color["accent"]("›") if i == t["cursor"] else " "
        if existing:
            note = color["muted"](" has it" + ("" if all(r["enabled"] for r in existing) else " (disabled)"))
            if not checked:
                note = color["err"](" will be removed")
        elif checked:
            unsupported = [r for r in selected if r["kind"] not in cli["accepts"]]
            preview = transfer_preview(selected[0], cli["id"], options)
            note = color["warn"](f" can't take {unsupported[0]['kind']}s") if unsupported else color["ok"](" add") + color["muted"](f" → {compact_path(preview)}" if preview else "")
        else:
            note = ""
        lines.append(f"{pointer} {i + 1:>2}. {box} {color[cli['id']](cli['label'])}{note}")
    return lines


def scrolled(lines: List[str], cursor: int, room: int) -> List[str]:
    head, items = lines[:3], lines[3:]
    room = max(1, room - 3)
    start = max(0, min(cursor - room // 2, len(items) - room))
    return head + items[start : start + room]


def render_cli_menu(inv: dict, state: dict, color) -> List[str]:
    lines = [color["heading"]("Show CLIs"), color["muted"]("  unchecked = hidden here; nothing in that CLI is changed"), ""]
    for i, cli in enumerate(inv["clis"]):
        box = "[ ]" if cli.get("hidden") else color["accent"]("[x]")
        pointer = color["accent"]("›") if i == state["cliMenu"] else " "
        note = color["muted"](" not set up") if cli["status"] == "missing" else ""
        lines.append(f"{pointer} {i + 1:>2}. {box} {color[cli['id']](cli['label'])}{note}")
    return lines


def handle_cli_menu_key(key: str, inv: dict, state: dict, options: dict):
    clis = inv["clis"]
    if key in ("escape", "return", "h"):
        state.update(cliMenu=None, message="")
        # Saved even when unchanged, so the first-run prompt is not shown again.
        save_settings(options, hiddenClis=sorted(c["id"] for c in clis if c.get("hidden")))
    elif key in ("up", "down"):
        state["cliMenu"] = move(state["cliMenu"], -1 if key == "up" else 1, len(clis))
    elif key == "space" or (len(key) == 1 and key.isdigit() and key != "0"):
        idx = state["cliMenu"] if key == "space" else int(key) - 1
        if idx >= len(clis):
            return
        state["cliMenu"] = idx
        hidden = {c["id"] for c in clis if c.get("hidden")} ^ {clis[idx]["id"]}
        if len(hidden) == len(clis):
            state["message"] = "At least one CLI must stay visible."
            return
        clis[idx]["hidden"] = clis[idx]["id"] in hidden
        # Marks are dropped so a later delete can't touch rows that are no longer on screen.
        state["marked"].clear()
        state.update(cliFilter="all", cursor=0, message="space/1-9 show or hide a CLI, esc close.")
        save_settings(options, hiddenClis=sorted(hidden))


def render_screen(inv: dict, state: dict, options: Optional[dict] = None) -> str:
    options = options or {}
    color = palette(options.get("color", False))
    width = options.get("width", 120)
    height = options.get("height", 40)
    home = options.get("homeDir")
    rows = build_rows(inv, state)
    clamp_cursor(state, rows)
    lines = render_header(inv, state, color, width) + [""]
    if state["help"]:
        lines += [color["heading"]("Keys")] + [f"  {color['accent'](k.ljust(26))} {v}" for k, v in HELP]
        lines += ["", color["muted"]("  Disabling uses each CLI's own switch when it has one (such as Codex config.toml or Pi"),
                  color["muted"]("  settings.json); otherwise the item is parked in ~/.agent-share/stash."),
                  color["muted"]("  Every config file is backed up to ~/.agent-share/backups before it is changed.")]
    elif state["cliMenu"] is not None:
        lines += scrolled(render_cli_menu(inv, state, color), state["cliMenu"], height - len(lines) - 3)
    elif state["transfer"]:
        lines += scrolled(render_transfer(inv, rows, state, color, options), state["transfer"]["cursor"], height - len(lines) - 3)
    else:
        details = render_details(current_row(rows, state), color, home)
        most = max(6, height // 3)
        if len(details) > most:
            details = details[: most - 1] + [color["muted"](f"  +{len(details) - most + 1} more")]
        warnings = [color["warn"]("! " + e) for e in inv["errors"][:3]]
        room = height - len(lines) - len(details) - len(warnings) - 7 - bool(warnings)
        lines += render_rows(rows, state, room, width, color) + [""] + details
        if warnings:
            lines += [""] + warnings
    lines += ["", state["message"]]
    if not state["help"] and not state["transfer"] and state["cliMenu"] is None:
        lines.append("  ".join(f"{color['accent'](key)} {color['muted'](label)}" for key, label in HINTS))
    return "\n".join(fit(line, width) for line in lines) + "\n"


def handle_search_key(key: str, char: Optional[str], state: dict):
    if key == "escape":
        state.update(searchMode=False, searchQuery="", cursor=0, message="Search cleared.")
    elif key == "return":
        state.update(searchMode=False, message=f"Filtering by “{state['searchQuery']}”." if state["searchQuery"] else "")
    elif key == "backspace":
        state.update(searchQuery=state["searchQuery"][:-1], cursor=0)
    elif key == "ctrl+u":
        state.update(searchQuery="", cursor=0)
    elif char and key not in ("tab",) and len(char) == 1 and char.isprintable():
        state.update(searchQuery=state["searchQuery"] + char, cursor=0)


def handle_transfer_key(key: str, inv: dict, rows: List[dict], state: dict, options: dict) -> bool:
    t = state["transfer"]
    targets = transfer_targets(inv, selection(inv, rows, state))
    if key == "escape":
        state["transfer"] = None
        state["message"] = "Share cancelled."
    elif key in ("up", "down"):
        t["cursor"] = move(t["cursor"], -1 if key == "up" else 1, len(targets))
    elif key == "space" or (len(key) == 1 and key.isdigit() and key != "0"):
        idx = t["cursor"] if key == "space" else int(key) - 1
        if idx < len(targets):
            t["cursor"] = idx
            t["checked"] ^= {targets[idx]["id"]}
            t["confirm"] = False
    elif key == "return":
        return apply_transfer(inv, rows, state, options)
    return False


def handle_main_key(key: str, inv: dict, rows: List[dict], state: dict, options: dict, page: int) -> bool:
    """Returns True when the inventory must be rescanned."""
    if key not in ("d", "delete"):
        state["deleteConfirm"] = None
    row = current_row(rows, state)
    if key in ("up", "down"):
        state["cursor"] = move(state["cursor"], -1 if key == "up" else 1, len(rows))
    elif key in ("pageup", "pagedown"):
        state["cursor"] = move(state["cursor"], -page if key == "pageup" else page, len(rows), wrap=False)
    elif key == "home":
        state["cursor"] = 0
    elif key == "end":
        state["cursor"] = max(0, len(rows) - 1)
    elif key in ("left", "right", "tab", "shift+tab"):
        delta = -1 if key in ("left", "shift+tab") else 1
        state.update(cliFilter=cycle(["all"] + [c["id"] for c in shown_clis(inv)], state["cliFilter"], delta), cursor=0)
    elif key == "space" and row:
        ids = {r["id"] for r in row["resources"]}
        state["marked"] = state["marked"] - ids if ids <= state["marked"] else state["marked"] | ids
    elif key == "ctrl+a":
        ids = {r["id"] for row in rows for r in row["resources"]}
        if ids and ids <= state["marked"]:
            state["marked"] -= ids
            state["message"] = "Cleared marks."
        else:
            state["marked"] |= ids
            state["message"] = f"Marked {len(rows)} row(s)."
    elif key == "k":
        state.update(kindFilter=cycle(KIND_FILTERS, state["kindFilter"]), cursor=0)
    elif key == "s":
        state.update(sortBy=cycle(SORT_MODES, state["sortBy"]), cursor=0)
        save_settings(options, sortBy=state["sortBy"])
    elif key == "b":
        state.update(showDefaults=not state["showDefaults"], cursor=0)
        save_settings(options, showDefaults=state["showDefaults"])
    elif key == "a":
        state.update(hideShared=not state["hideShared"], cursor=0)
        save_settings(options, hideShared=state["hideShared"])
    elif key == "h":
        state.update(cliMenu=0, message="space/1-9 show or hide a CLI, esc close.")
    elif key in ("/", "ctrl+f"):
        state.update(searchMode=True, message="Type to filter; enter keeps the filter, esc clears it.")
    elif key == "escape":
        if state["marked"]:
            state["marked"].clear()
            state["message"] = "Cleared marks."
        else:
            state["message"] = ""
    elif key == "?":
        state["help"] = not state["help"]
    elif key == "r":
        state["message"] = "Rescanned."
        return True
    elif key == "o":
        open_location(row, state)
    elif key == "e":
        return toggle_selected(inv, rows, state, options)
    elif key in ("d", "delete"):
        return delete_selected(inv, rows, state, options)
    elif key == "f":
        return repair_selected(inv, rows, state, options)
    elif key == "return":
        open_transfer(inv, rows, state)
    return False


class Terminal:
    def __init__(self):
        import termios
        import tty

        self.termios, self.tty = termios, tty
        self.fd = sys.stdin.fileno()
        self.saved = termios.tcgetattr(self.fd)

    def __enter__(self):
        self.tty.setcbreak(self.fd)
        sys.stdout.write(ALT_SCREEN_ON + HIDE_CURSOR)
        sys.stdout.flush()
        return self

    def __exit__(self, *_):
        self.termios.tcsetattr(self.fd, self.termios.TCSADRAIN, self.saved)
        sys.stdout.write(SHOW_CURSOR + ALT_SCREEN_OFF)
        sys.stdout.flush()

    def suspend(self, cmd: List[str]) -> int:
        self.__exit__()
        try:
            return subprocess.call(cmd)
        finally:
            self.__enter__()


def run_tui(options: dict):
    state = default_state("Scanning…")
    inv = inventory(options)
    restore_view(state, options)
    visible = shown_clis(inv)
    state["message"] = f"Found {sum(c['count'] for c in visible)} items across {sum(c['status'] == 'configured' for c in visible)} CLIs."
    if state["cliMenu"] is not None:
        state["message"] = "Uncheck the CLIs you don't use (space/1-9), then press enter. h reopens this."
    with Terminal() as term:
        last_size = None
        dirty = True
        while True:
            size = shutil.get_terminal_size((120, 40))
            if dirty or size != last_size:
                screen = render_screen(inv, state, {"color": True, "width": size.columns, "height": size.lines, **options})
                sys.stdout.write("\x1b[H" + screen.replace("\n", "\x1b[K\n") + "\x1b[J")
                sys.stdout.flush()
                last_size, dirty = size, False
            key, char = get_key(timeout=0.5)
            if key is None:
                continue
            dirty = True
            if state["searchMode"]:
                if key == "ctrl+c":
                    break
                handle_search_key(key, char, state)
                continue
            if key in ("q", "ctrl+c"):
                break
            rows = build_rows(inv, state)
            rescan = False
            try:
                if state["help"]:
                    state["help"] = False
                elif state["cliMenu"] is not None:
                    handle_cli_menu_key(key, inv, state, options)
                elif state["transfer"]:
                    rescan = handle_transfer_key(key, inv, rows, state, options)
                elif key == "z":
                    row = current_row(rows, state)
                    if row:
                        path = preferred_resource(row, state)["openPath"]
                        code = term.suspend(editor_command(path))
                        state["message"] = f"Edited {compact_path(path)}" + (f" (exit {code})" if code else "")
                        rescan = True
                else:
                    rescan = handle_main_key(key, inv, rows, state, options, page=max(1, size.lines - 16))
                if rescan:
                    inv = inventory(options)
                    state["marked"] &= {r["id"] for r in inv["resources"]}
            except (ActionError, ConfigError, OSError, ValueError) as err:
                state["message"] = f"Error: {err}"


def print_list(inv: dict, args, out=sys.stdout):
    # An explicit --cli wins over the saved "hidden" setting.
    inv = {**inv, "clis": [{**c, "hidden": False} if c["id"] == args.cli else c for c in inv["clis"]]}
    state = {**default_state(), "showDefaults": True, "cliFilter": args.cli or "all", "kindFilter": args.kind or "all", "searchQuery": args.search or ""}
    rows = build_rows(inv, state)
    if args.json:
        items = [r for row in rows for r in row["resources"] if state["cliFilter"] in ("all", r["cliId"])]
        public = [{k: v for k, v in r.items() if k not in ("control", "details")} | {"control": r["control"]["type"]} for r in items]
        json.dump({"clis": inv["clis"], "errors": inv["errors"], "resources": public}, out, indent=2, default=str)
        out.write("\n")
        return
    color = palette(out.isatty() and not args.no_color)
    width = shutil.get_terminal_size((140, 40)).columns if out.isatty() else 200
    for line in render_rows(rows, {**state, "cursor": -1}, len(rows) + 1, width, color):
        out.write(line + "\n")
    for err in inv["errors"]:
        out.write(color["warn"]("! " + err) + "\n")


def parse_args(argv: Optional[List[str]] = None):
    parser = argparse.ArgumentParser(prog="agent-share", description=__doc__)
    parser.add_argument("--list", action="store_true", help="print the inventory and exit")
    parser.add_argument("--json", action="store_true", help="print the inventory as JSON and exit")
    parser.add_argument("--cli", choices=list(SHORT_NAMES), metavar="CLI", help=f"only show one CLI (with --list/--json): {', '.join(SHORT_NAMES)}")
    parser.add_argument("--kind", choices=KINDS, help="only show one kind (with --list/--json)")
    parser.add_argument("--search", help="filter by text (with --list/--json)")
    parser.add_argument("--cwd", help="project directory to scan for project-level assets (default: current directory)")
    parser.add_argument("--no-cli", action="store_true", help="do not call claude/agy/pi CLIs (plugins become read-only)")
    parser.add_argument("--no-color", action="store_true", help="disable colors in --list output")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    options = {"cwd": os.path.abspath(args.cwd) if args.cwd else os.getcwd(), "useCli": not args.no_cli}
    if args.list or args.json or not (sys.stdin.isatty() and sys.stdout.isatty()):
        print_list(inventory(options), args)
        return 0
    try:
        run_tui(options)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
