import datetime
import json
import os
import shutil
import stat
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent_share import main, manager, utils

CODEX_CONFIG = """# my codex config
model = "gpt-5"

[mcp_servers.node_repl]  # keep this comment
command = "node"
args = ["repl.js"]

[mcp_servers.node_repl.env]
FOO = "bar"

[plugins."browser@openai-bundled"]
enabled = true
"""


def write(path, body=""):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(body, encoding="utf-8")
    return path


def skill(root, name, desc="does things"):
    write(os.path.join(root, name, "SKILL.md"), f"---\nname: {name}\ndescription: {desc}\n---\n\nBody of {name}.\n")
    return os.path.join(root, name)


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.cwd = os.path.join(self.tmp, "project")
        os.makedirs(self.cwd)
        os.makedirs(os.path.join(self.cwd, ".git"))
        self.opts = {"homeDir": self.home, "cwd": self.cwd, "useCli": False}
        h = lambda *p: os.path.join(self.home, *p)
        self.h = h
        write(h(".claude.json"), json.dumps({"numStartups": 3, "mcpServers": {"paper": {"type": "stdio", "command": "paper-mcp", "args": [], "env": {}}}}))
        os.chmod(h(".claude.json"), 0o600)
        skill(h(".claude", "skills"), "private-skill")
        write(h(".claude", "agents", "reviewer.md"), "---\nname: reviewer\ndescription: Reviews code\ntools: Read, Grep, Bash\nmodel: opus\n---\n\nYou review code.\n")
        self.shared = skill(h(".agents", "skills"), "shared-skill")
        os.makedirs(h(".gemini", "config", "skills"))
        os.symlink(self.shared, h(".claude", "skills", "shared-skill"))
        os.symlink(self.shared, h(".gemini", "config", "skills", "shared-skill"))
        write(h(".codex", "config.toml"), CODEX_CONFIG)
        os.makedirs(h(".codex", "skills", ".system", "hidden"))
        write(h(".codex", "agents", "planner.toml"), 'name = "planner"\ndescription = "Plans"\ndeveloper_instructions = """\nPlan things.\n"""\n')
        plugin = h(".codex", "plugins", "cache", "openai-bundled", "browser", "1.0.0")
        write(os.path.join(plugin, ".codex-plugin", "plugin.json"), json.dumps({"name": "browser", "version": "1.0.0"}))
        write(os.path.join(plugin, "node_modules", "dep", "package.json"), json.dumps({"name": "dep"}))
        write(h(".gemini", "config", "mcp_config.json"), '{\n  // comment\n  "mcpServers": {"remote": {"url": "https://x.test/mcp", "headers": {"Authorization": "Bearer ${TOKEN}"}},}\n}')
        write(h(".gemini", "config", "plugins", "kit", "plugin.json"), json.dumps({"name": "kit"}))
        write(h(".pi", "agent", "settings.json"), json.dumps({"packages": ["npm:pi-tools@1.0.0"]}))
        write(h(".pi", "agent", "mcp.json"), json.dumps({"mcpServers": {"fs": {"command": "npx", "args": ["fs"]}}}))
        skill(h(".pi", "agent", "skills"), "pi-only")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def inv(self):
        return manager.inventory(self.opts)

    def find(self, cli, kind, name, inv=None):
        inv = inv or self.inv()
        matches = [r for r in inv["resources"] if r["cliId"] == cli and r["kind"] == kind and r["name"] == name]
        self.assertTrue(matches, f"{cli}:{kind}:{name} not found")
        return matches[0], inv


class ScanTests(Sandbox):
    def test_inventory_layout(self):
        inv = self.inv()
        self.assertEqual(inv["errors"], [])
        names = {(r["cliId"], r["kind"], r["name"]) for r in inv["resources"]}
        expected = {
            ("claude", "mcp", "paper"), ("claude", "skill", "private-skill"), ("claude", "skill", "shared-skill"),
            ("claude", "agent", "reviewer"), ("codex", "mcp", "node_repl"), ("codex", "skill", "shared-skill"),
            ("codex", "agent", "planner"), ("codex", "plugin", "browser"), ("agy", "mcp", "remote"),
            ("agy", "skill", "shared-skill"), ("agy", "plugin", "kit"), ("pi", "mcp", "fs"), ("pi", "skill", "pi-only"),
            ("pi", "skill", "shared-skill"), ("pi", "plugin", "pi-tools"),
        }
        self.assertEqual(names, expected)

    def test_symlink_is_reported_as_link(self):
        res, _ = self.find("claude", "skill", "shared-skill")
        self.assertTrue(res["linked"])
        self.assertEqual(res["realPath"], os.path.realpath(self.shared))
        self.assertIn("codex", res["sharedWith"])

    def test_broken_link_is_listed(self):
        os.symlink(self.h("nowhere"), self.h(".claude", "skills", "ghost"))
        res, inv = self.find("claude", "skill", "ghost")
        self.assertTrue(res["broken"])
        self.assertEqual(res["realPath"], self.h("nowhere"))
        with self.assertRaises(manager.ActionError):
            manager.set_enabled(res, True, inv, self.opts)


class BrokenLinkTests(Sandbox):
    def break_claude_link(self):
        moved = self.h(".agents", "skills", "__", "shared-skill")
        os.makedirs(os.path.dirname(moved))
        os.rename(self.shared, moved)
        return moved

    def test_repair_relinks_to_moved_folder(self):
        moved = self.break_claude_link()
        res, inv = self.find("claude", "skill", "shared-skill")
        self.assertTrue(res["broken"])
        manager.repair_link(res, inv, self.opts)
        self.assertEqual(os.readlink(self.h(".claude", "skills", "shared-skill")), os.path.realpath(moved))
        res, _ = self.find("claude", "skill", "shared-skill")
        self.assertFalse(res.get("broken"))
        self.assertTrue(res["enabled"])

    def test_repair_without_candidate_fails(self):
        os.symlink(self.h("nowhere"), self.h(".claude", "skills", "ghost"))
        res, inv = self.find("claude", "skill", "ghost")
        with self.assertRaises(manager.ActionError):
            manager.repair_link(res, inv, self.opts)

    def test_delete_broken_link_only_unlinks(self):
        moved = self.break_claude_link()
        res, inv = self.find("claude", "skill", "shared-skill")
        manager.remove_resources([res], inv, self.opts)
        self.assertFalse(os.path.lexists(self.h(".claude", "skills", "shared-skill")))
        self.assertTrue(os.path.isdir(moved))

    def test_share_replaces_broken_link(self):
        moved = self.break_claude_link()
        res, inv = self.find("codex", "skill", "shared-skill")
        manager.transfer(res, "claude", inv, self.opts)
        self.assertEqual(os.readlink(self.h(".claude", "skills", "shared-skill")), os.path.realpath(moved))

    def test_tui_f_key_repairs_selection(self):
        self.break_claude_link()
        inv = self.inv()
        state = main.default_state()
        state["searchQuery"] = "broken"
        rows = main.build_rows(inv, state)
        self.assertEqual([r["name"] for r in rows], ["shared-skill"])
        self.assertTrue(main.handle_main_key("f", inv, rows, state, self.opts, page=10))
        self.assertIn("Repaired 2", state["message"])
        self.assertFalse(any(r.get("broken") for r in self.inv()["resources"]))


class ToggleTests(Sandbox):
    def test_codex_mcp_toggle_keeps_comments(self):
        res, inv = self.find("codex", "mcp", "node_repl")
        manager.set_enabled(res, False, inv, self.opts)
        text = Path(self.h(".codex", "config.toml")).read_text()
        self.assertIn("# keep this comment", text)
        self.assertIs(tomllib.loads(text)["mcp_servers"]["node_repl"]["enabled"], False)
        res, inv = self.find("codex", "mcp", "node_repl")
        self.assertFalse(res["enabled"])
        manager.set_enabled(res, True, inv, self.opts)
        self.assertEqual(Path(self.h(".codex", "config.toml")).read_text(), CODEX_CONFIG)

    def test_codex_skill_toggle_uses_skills_config(self):
        res, inv = self.find("codex", "skill", "shared-skill")
        manager.set_enabled(res, False, inv, self.opts)
        cfg = tomllib.loads(Path(self.h(".codex", "config.toml")).read_text())
        self.assertEqual(cfg["skills"]["config"], [{"path": os.path.join(self.shared, "SKILL.md"), "enabled": False}])
        self.assertTrue(os.path.isdir(self.shared))
        res, inv = self.find("codex", "skill", "shared-skill")
        self.assertFalse(res["enabled"])
        self.assertTrue(self.find("pi", "skill", "shared-skill", inv)[0]["enabled"])
        manager.set_enabled(res, True, inv, self.opts)
        self.assertNotIn("skills", tomllib.loads(Path(self.h(".codex", "config.toml")).read_text()))

    def test_codex_plugin_toggle(self):
        res, inv = self.find("codex", "plugin", "browser")
        manager.set_enabled(res, False, inv, self.opts)
        cfg = tomllib.loads(Path(self.h(".codex", "config.toml")).read_text())
        self.assertIs(cfg["plugins"]["browser@openai-bundled"]["enabled"], False)

    def test_claude_skill_stash_roundtrip(self):
        res, inv = self.find("claude", "skill", "private-skill")
        manager.set_enabled(res, False, inv, self.opts)
        self.assertFalse(os.path.exists(self.h(".claude", "skills", "private-skill")))
        res, inv = self.find("claude", "skill", "private-skill")
        self.assertFalse(res["enabled"])
        self.assertEqual(res["control"]["type"], "stashed")
        manager.set_enabled(res, True, inv, self.opts)
        self.assertTrue(os.path.isfile(self.h(".claude", "skills", "private-skill", "SKILL.md")))
        self.assertTrue(self.find("claude", "skill", "private-skill")[0]["enabled"])

    def test_claude_symlink_stash_keeps_target(self):
        res, inv = self.find("claude", "skill", "shared-skill")
        manager.set_enabled(res, False, inv, self.opts)
        self.assertFalse(os.path.lexists(self.h(".claude", "skills", "shared-skill")))
        self.assertTrue(os.path.isdir(self.shared))
        res, inv = self.find("claude", "skill", "shared-skill")
        manager.set_enabled(res, True, inv, self.opts)
        self.assertTrue(os.path.islink(self.h(".claude", "skills", "shared-skill")))

    def test_claude_mcp_stash_preserves_other_keys_and_mode(self):
        res, inv = self.find("claude", "mcp", "paper")
        manager.set_enabled(res, False, inv, self.opts)
        data = json.loads(Path(self.h(".claude.json")).read_text())
        self.assertEqual(data["mcpServers"], {})
        self.assertEqual(data["numStartups"], 3)
        self.assertEqual(stat.S_IMODE(os.stat(self.h(".claude.json")).st_mode), 0o600)
        res, inv = self.find("claude", "mcp", "paper")
        manager.set_enabled(res, True, inv, self.opts)
        self.assertIn("paper", json.loads(Path(self.h(".claude.json")).read_text())["mcpServers"])
        backups = os.listdir(os.path.join(self.home, ".agent-share", "backups"))
        self.assertTrue(backups)

    def test_agy_mcp_uses_disabled_flag(self):
        res, inv = self.find("agy", "mcp", "remote")
        manager.set_enabled(res, False, inv, self.opts)
        entry = json.loads(Path(self.h(".gemini", "config", "mcp_config.json")).read_text())["mcpServers"]["remote"]
        self.assertIs(entry["disabled"], True)
        self.assertNotIn("enabled", entry)

    def test_agy_plugin_toggle(self):
        res, inv = self.find("agy", "plugin", "kit")
        manager.set_enabled(res, False, inv, self.opts)
        cfg = json.loads(Path(self.h(".gemini", "config", "config.json")).read_text())
        self.assertEqual(cfg["plugins"]["kit"], {"enabled": False})
        self.assertFalse(self.find("agy", "plugin", "kit")[0]["enabled"])

    def test_pi_skill_and_mcp_and_package(self):
        res, inv = self.find("pi", "skill", "shared-skill")
        manager.set_enabled(res, False, inv, self.opts)
        settings = json.loads(Path(self.h(".pi", "agent", "settings.json")).read_text())
        self.assertEqual(settings["skills"], ["-" + self.shared])
        self.assertTrue(self.find("codex", "skill", "shared-skill")[0]["enabled"])
        res, inv = self.find("pi", "skill", "shared-skill")
        manager.set_enabled(res, True, inv, self.opts)
        self.assertNotIn("skills", json.loads(Path(self.h(".pi", "agent", "settings.json")).read_text()))

        res, inv = self.find("pi", "mcp", "fs")
        manager.set_enabled(res, False, inv, self.opts)
        self.assertIs(json.loads(Path(self.h(".pi", "agent", "mcp.json")).read_text())["mcpServers"]["fs"]["enabled"], False)

        res, inv = self.find("pi", "plugin", "pi-tools")
        manager.set_enabled(res, False, inv, self.opts)
        self.assertFalse(self.find("pi", "plugin", "pi-tools")[0]["enabled"])
        res, inv = self.find("pi", "plugin", "pi-tools")
        manager.set_enabled(res, True, inv, self.opts)
        self.assertEqual(json.loads(Path(self.h(".pi", "agent", "settings.json")).read_text())["packages"], ["npm:pi-tools@1.0.0"])

    def test_stash_refused_for_folder_shared_by_path(self):
        skill(os.path.join(self.cwd, ".agents", "skills"), "team-skill")
        res, inv = self.find("agy", "skill", "team-skill")
        with self.assertRaises(manager.ActionError):
            manager.set_enabled(res, False, inv, self.opts)


class RemoveTests(Sandbox):
    def test_removing_symlink_keeps_shared_folder(self):
        res, inv = self.find("claude", "skill", "shared-skill")
        manager.remove_resources([res], inv, self.opts)
        self.assertFalse(os.path.lexists(self.h(".claude", "skills", "shared-skill")))
        self.assertTrue(os.path.isdir(self.shared))

    def test_removing_shared_skill_from_one_cli_hides_it(self):
        res, inv = self.find("codex", "skill", "shared-skill")
        messages = manager.remove_resources([res], inv, self.opts)
        self.assertTrue(messages[0].startswith("Hid"))
        self.assertTrue(os.path.isdir(self.shared))
        self.assertFalse(self.find("codex", "skill", "shared-skill")[0]["enabled"])

    def test_removing_whole_row_deletes_folder_and_links(self):
        inv = self.inv()
        row = [r for r in inv["resources"] if r["kind"] == "skill" and r["name"] == "shared-skill"]
        manager.remove_resources(row, inv, self.opts)
        self.assertFalse(os.path.exists(self.shared))
        self.assertFalse(os.path.lexists(self.h(".claude", "skills", "shared-skill")))
        self.assertFalse(os.path.lexists(self.h(".gemini", "config", "skills", "shared-skill")))
        self.assertEqual([r for r in self.inv()["resources"] if r["name"] == "shared-skill"], [])

    def test_remove_codex_mcp_and_plugin(self):
        res, inv = self.find("codex", "mcp", "node_repl")
        manager.remove_resources([res], inv, self.opts)
        text = Path(self.h(".codex", "config.toml")).read_text()
        self.assertNotIn("node_repl", text)
        self.assertIn("# my codex config", text)
        res, inv = self.find("codex", "plugin", "browser")
        manager.remove_resources([res], inv, self.opts)
        self.assertFalse(os.path.exists(self.h(".codex", "plugins", "cache", "openai-bundled", "browser")))
        self.assertNotIn("plugins", tomllib.loads(Path(self.h(".codex", "config.toml")).read_text()))

    def test_remove_stashed_item(self):
        res, inv = self.find("claude", "agent", "reviewer")
        manager.set_enabled(res, False, inv, self.opts)
        res, inv = self.find("claude", "agent", "reviewer")
        manager.remove_resources([res], inv, self.opts)
        self.assertEqual([r for r in self.inv()["resources"] if r["name"] == "reviewer"], [])
        self.assertEqual(manager.read_stash(manager.Context(self.opts)), [])


class TransferTests(Sandbox):
    def test_mcp_claude_to_codex_toml(self):
        res, inv = self.find("claude", "mcp", "paper")
        manager.transfer(res, "codex", inv, self.opts)
        text = Path(self.h(".codex", "config.toml")).read_text()
        self.assertIn("# keep this comment", text)
        self.assertEqual(tomllib.loads(text)["mcp_servers"]["paper"], {"command": "paper-mcp"})

    def test_mcp_http_bearer_to_codex_and_pi(self):
        res, inv = self.find("agy", "mcp", "remote")
        manager.transfer(res, "codex", inv, self.opts)
        entry = tomllib.loads(Path(self.h(".codex", "config.toml")).read_text())["mcp_servers"]["remote"]
        self.assertEqual(entry, {"url": "https://x.test/mcp", "bearer_token_env_var": "TOKEN"})
        res, inv = self.find("codex", "mcp", "remote")
        manager.transfer(res, "claude", inv, self.opts)
        claude = json.loads(Path(self.h(".claude.json")).read_text())["mcpServers"]["remote"]
        self.assertEqual(claude, {"type": "http", "url": "https://x.test/mcp", "headers": {"Authorization": "Bearer ${TOKEN}"}})

    def test_existing_disabled_target_is_enabled_instead(self):
        res, inv = self.find("pi", "mcp", "fs")
        manager.set_enabled(res, False, inv, self.opts)
        write(self.h(".gemini", "config", "mcp_config.json"), json.dumps({"mcpServers": {"fs": {"command": "npx", "disabled": True}}}))
        res, inv = self.find("pi", "mcp", "fs")
        manager.transfer(res, "agy", inv, self.opts)
        self.assertNotIn("disabled", json.loads(Path(self.h(".gemini", "config", "mcp_config.json")).read_text())["mcpServers"]["fs"])

    def test_skill_from_shared_store_is_linked(self):
        res, inv = self.find("codex", "skill", "shared-skill")
        manager.transfer(res, "claude", inv, self.opts)
        os.unlink(self.h(".claude", "skills", "shared-skill"))
        res, inv = self.find("codex", "skill", "shared-skill")
        manager.transfer(res, "claude", inv, self.opts)
        self.assertEqual(os.readlink(self.h(".claude", "skills", "shared-skill")), os.path.realpath(self.shared))

    def test_private_skill_is_copied(self):
        res, inv = self.find("claude", "skill", "private-skill")
        manager.transfer(res, "codex", inv, self.opts)
        dest = self.h(".codex", "skills", "private-skill")
        self.assertTrue(os.path.isdir(dest) and not os.path.islink(dest))
        self.assertTrue(self.find("codex", "skill", "private-skill")[0]["enabled"])

    def test_agent_conversions(self):
        res, inv = self.find("claude", "agent", "reviewer")
        manager.transfer(res, "codex", inv, self.opts)
        data = tomllib.loads(Path(self.h(".codex", "agents", "reviewer.toml")).read_text())
        self.assertEqual(data["name"], "reviewer")
        self.assertEqual(data["developer_instructions"].strip(), "You review code.")
        manager.transfer(res, "agy", inv, self.opts)
        fields, body = utils.parse_frontmatter(Path(self.h(".gemini", "config", "agents", "reviewer.md")).read_text())
        self.assertIs(fields["subagent"], True)
        self.assertEqual(fields["tools"], ["read_file", "run_command", "manage_task"])
        res, inv = self.find("codex", "agent", "planner")
        manager.transfer(res, "claude", inv, self.opts)
        fields, body = utils.parse_frontmatter(Path(self.h(".claude", "agents", "planner.md")).read_text())
        self.assertEqual(fields, {"name": "planner", "description": "Plans"})
        self.assertEqual(body.strip(), "Plan things.")

    def test_plugins_not_accepted_without_cli(self):
        res, inv = self.find("codex", "plugin", "browser")
        with self.assertRaises(manager.ActionError):
            manager.transfer(res, "claude", inv, self.opts)


class TuiTests(Sandbox):
    def test_transfer_flow_adds_and_confirms_removal(self):
        inv = self.inv()
        state = main.default_state()
        state["searchQuery"] = "private-skill"
        rows = main.build_rows(inv, state)
        main.open_transfer(inv, rows, state)
        self.assertEqual(state["transfer"]["checked"], {"claude"})
        state["transfer"]["checked"] = {"pi"}
        self.assertFalse(main.apply_transfer(inv, rows, state, self.opts))
        self.assertTrue(main.apply_transfer(inv, rows, state, self.opts))
        inv = self.inv()
        self.assertTrue(self.find("pi", "skill", "private-skill", inv))
        self.assertFalse([r for r in inv["resources"] if r["cliId"] == "claude" and r["name"] == "private-skill"])

    def test_render_does_not_crash(self):
        inv = self.inv()
        state = main.default_state("hi")
        for width in (40, 120):
            out = main.render_screen(inv, state, {"width": width, "height": 30, "color": True, "homeDir": self.home})
            self.assertTrue(all(main.visible_len(line) <= width for line in out.splitlines()))
        state["help"] = True
        main.render_screen(inv, state, {"width": 80})

    def test_main_view_fits_height_and_shows_hints(self):
        for i in range(40):
            skill(self.h(".pi", "agent", "skills"), f"extra-{i}")
        os.symlink(self.h("nowhere"), self.h(".claude", "skills", "ghost"))
        inv = self.inv()
        for errors in ([], ["one", "two"]):
            screen = main.render_screen({**inv, "errors": errors}, main.default_state("hi"), {"width": 118, "height": 30})
            self.assertLessEqual(screen.count("\n"), 29)
            self.assertIn("space mark  enter share", screen.splitlines()[-1])
            self.assertIn("r rescan", screen.splitlines()[-1])

    def test_space_marks_without_moving(self):
        inv = self.inv()
        state = main.default_state()
        state["cursor"] = 2
        rows = main.build_rows(inv, state)
        main.handle_main_key("space", inv, rows, state, self.opts, page=10)
        self.assertEqual(state["cursor"], 2)
        self.assertEqual(state["marked"], {r["id"] for r in rows[2]["resources"]})

    def names(self, inv, state):
        return {(r["kind"], r["name"]) for r in main.build_rows(inv, state)}

    def test_defaults_are_hidden_until_toggled(self):
        for name in ("pages", "gmail"):
            write(self.h(".codex", "plugins", "cache", "openai-curated-remote", name, "1.0", ".codex-plugin", "plugin.json"), json.dumps({"name": name}))
        config = self.h(".codex", "config.toml")
        inv, state = self.inv(), main.default_state()
        self.assertIn(("mcp", "node_repl"), self.names(inv, state))
        self.assertIn(("plugin", "gmail"), self.names(inv, state))
        write(config, CODEX_CONFIG.replace('"node"', '"/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node_repl"'))
        inv = self.inv()
        defaults = {("mcp", "node_repl"), ("plugin", "browser"), ("plugin", "pages")}
        self.assertFalse(defaults & self.names(inv, state))
        self.assertIn("3 defaults hidden (b)", main.render_screen(inv, state, {"width": 120}))
        main.handle_main_key("b", inv, main.build_rows(inv, state), state, self.opts, page=10)
        self.assertLessEqual(defaults, self.names(inv, state))

    def test_default_also_owned_elsewhere_stays_visible(self):
        write(self.h(".gemini", "config", "plugins", "browser", "plugin.json"), json.dumps({"name": "browser"}))
        self.assertIn(("plugin", "browser"), self.names(self.inv(), main.default_state()))

    def test_hide_items_every_cli_has(self):
        inv, state = self.inv(), main.default_state()
        before = self.names(inv, state)
        main.handle_main_key("a", inv, main.build_rows(inv, state), state, self.opts, page=10)
        self.assertEqual(before - self.names(inv, state), {("skill", "shared-skill")})
        state["cliFilter"] = "claude"
        self.assertNotIn(("skill", "shared-skill"), self.names(inv, state))
        os.unlink(self.h(".claude", "skills", "shared-skill"))
        os.symlink(self.h("nowhere"), self.h(".claude", "skills", "shared-skill"))
        self.assertIn(("skill", "shared-skill"), self.names(self.inv(), state))

    def test_search_typing_q_does_not_quit(self):
        state = main.default_state()
        state["searchMode"] = True
        main.handle_search_key("q", "q", state)
        self.assertEqual(state["searchQuery"], "q")


class SettingsTests(Sandbox):
    def test_hidden_cli_and_view_persist(self):
        inv, state = self.inv(), main.default_state()
        state["marked"] = {r["id"] for r in inv["resources"]}
        main.handle_main_key("h", inv, [], state, self.opts, page=10)
        main.handle_cli_menu_key("4", inv, state, self.opts)
        self.assertEqual(state["marked"], set())
        self.assertIn("1 CLIs hidden (h)", main.render_screen(inv, {**state, "cliMenu": None}, {"width": 120}))
        main.handle_main_key("s", inv, [], state, self.opts, page=10)

        inv, state = self.inv(), main.default_state()
        main.restore_view(state, self.opts)
        self.assertEqual(state["sortBy"], "kind")
        self.assertNotIn("pi", {r["cliId"] for row in main.build_rows(inv, state) for r in row["resources"]})
        self.assertNotIn("pi", {c["id"] for c in main.transfer_targets(inv, [self.find("claude", "mcp", "paper", inv)[0]])})
        self.assertTrue(self.find("pi", "skill", "pi-only", inv))

    def test_first_run_asks_once(self):
        inv, state = self.inv(), main.default_state()
        main.restore_view(state, self.opts)
        self.assertEqual(state["cliMenu"], 0)
        main.handle_cli_menu_key("return", inv, state, self.opts)
        state = main.default_state()
        main.restore_view(state, self.opts)
        self.assertIsNone(state["cliMenu"])

    def test_last_cli_cannot_be_hidden(self):
        inv, state = self.inv(), main.default_state()
        state["cliMenu"] = 0
        for key in "1234":
            main.handle_cli_menu_key(key, inv, state, self.opts)
        self.assertEqual([c["id"] for c in manager.shown_clis(self.inv())], ["pi"])

    def test_bad_settings_file_is_reported_not_overwritten(self):
        path = write(self.h(".agent-share", "settings.json"), "{nope")
        self.assertTrue(any(e.startswith("settings:") for e in self.inv()["errors"]))
        with self.assertRaises(utils.ConfigError):
            manager.save_settings(self.opts, sortBy="kind")
        self.assertEqual(Path(path).read_text(), "{nope")


class SafetyTests(Sandbox):
    def test_codex_broken_link_does_not_break_scan(self):
        os.symlink(self.h("nowhere"), self.h(".agents", "skills", "ghost"))
        res, inv = self.find("codex", "skill", "ghost")
        self.assertTrue(res["broken"])
        self.assertEqual([e for e in inv["errors"] if "codex" in e.lower()], [])

    def test_stash_refused_when_other_cli_links_to_real_folder(self):
        os.symlink(self.h(".claude", "skills", "private-skill"), self.h(".gemini", "config", "skills", "private-skill"))
        res, inv = self.find("claude", "skill", "private-skill")
        with self.assertRaises(manager.ActionError):
            manager.set_enabled(res, False, inv, self.opts)
        self.assertTrue(os.path.isfile(self.h(".claude", "skills", "private-skill", "SKILL.md")))

    def test_transfer_rescans_before_removing(self):
        store = skill(self.h(".agents", "skills"), "store-skill")
        inv = self.inv()
        state = main.default_state()
        state["searchQuery"] = "store-skill"
        rows = main.build_rows(inv, state)
        main.open_transfer(inv, rows, state)
        self.assertEqual(state["transfer"]["checked"], {"codex", "pi"})
        state["transfer"]["checked"] = {"claude"}
        main.apply_transfer(inv, rows, state, self.opts)
        main.apply_transfer(inv, rows, state, self.opts)
        self.assertTrue(os.path.isfile(os.path.join(store, "SKILL.md")))
        res, _ = self.find("claude", "skill", "store-skill")
        self.assertFalse(res.get("broken"))

    def test_delete_refused_inside_symlinked_parent(self):
        external = os.path.join(self.tmp, "external")
        skill(external, "inner-skill")
        os.symlink(external, self.h(".codex", "skills", "ext"))
        res, inv = self.find("codex", "skill", "inner-skill")
        self.assertTrue(res["viaLink"])
        with self.assertRaises(manager.ActionError):
            manager.remove_resources([res], inv, self.opts)
        self.assertTrue(os.path.isfile(os.path.join(external, "inner-skill", "SKILL.md")))

    def test_non_utf8_agent_does_not_crash_share_dialog(self):
        Path(self.h(".claude", "agents", "bad.md")).write_bytes(b"---\nname: bad\n---\n\xff\xfe body\n")
        inv = self.inv()
        res = next(r for r in inv["resources"] if r["path"].endswith("bad.md"))
        self.assertEqual(manager.transfer_preview(res, "codex", self.opts), "")
        state = main.default_state()
        rows = main.build_rows(inv, state)
        state["cursor"] = next(i for i, r in enumerate(rows) if res in r["resources"])
        main.open_transfer(inv, rows, state)
        main.render_screen(inv, state, {"width": 100, "height": 30})

    def test_symlinked_codex_plugin_cache_is_unlinked(self):
        cache = self.h(".codex", "plugins", "cache", "openai-bundled", "browser")
        real = os.path.join(self.tmp, "browser-real")
        shutil.move(cache, real)
        os.symlink(real, cache)
        res, inv = self.find("codex", "plugin", "browser")
        manager.remove_resources([res], inv, self.opts)
        self.assertFalse(os.path.lexists(cache))
        self.assertTrue(os.path.isdir(real))


class UtilTests(unittest.TestCase):
    def test_dump_toml_roundtrip(self):
        data = {"a": 1, "when": datetime.datetime(2026, 1, 2, 3, 4, 5), "t": {"x": [1, 2], "sub": {"k": "v"}}, "arr": [{"p": "1"}, {"p": "2", "q": {"z": True}}]}
        self.assertEqual(tomllib.loads(utils.dump_toml(data)), data)

    def test_jsonc(self):
        self.assertEqual(json.loads(utils.strip_json_comments('{"a": "//x", /* c */ "b": [1,],}')), {"a": "//x", "b": [1]})
        self.assertEqual(json.loads(utils.strip_json_comments('{"a": "x, }", "b": ",\\" ]",}')), {"a": "x, }", "b": '," ]'})

    def test_frontmatter(self):
        fields, body = utils.parse_frontmatter("---\nname: x\ndescription: >-\n  multi\n  line\ntools:\n  - a\n  - b\n---\nbody")
        self.assertEqual(fields, {"name": "x", "description": "multi line", "tools": ["a", "b"]})
        self.assertEqual(body, "body")

    def test_fit_keeps_width(self):
        self.assertEqual(main.visible_len(main.fit("\x1b[32mhello world\x1b[0m", 5)), 5)


if __name__ == "__main__":
    unittest.main()
