# agent-share

You set up an MCP server, skill, or agent in one coding CLI, then have to redo it in a different format for every other one. `agent-share` lets you set it up once and share it to Claude Code, Codex, Antigravity (`agy`), and Pi from one terminal UI.

![Sharing the github MCP server from Claude Code to Codex and Pi](docs/demo.gif)

## Run

```sh
uvx --from git+https://github.com/dzeveckij/agent-share agent-share  # run without installing
uv tool install git+https://github.com/dzeveckij/agent-share         # install, then run: agent-share
python3 -m agent_share                                               # from a local clone
```

Requires Python 3.11+ on macOS or Linux, no dependencies. Pass `--list` for plain output, `--json` for JSON, or `--cwd <dir>` to scan another project.

## What it does

- **Share (`Enter`)**: converts MCP configs between JSON and Codex TOML, and agents between Markdown and TOML. Unchecking a CLI removes the item there after confirmation. Plugins can only be shared into Antigravity (via `agy`).
- **Enable / disable (`e`)**: uses each CLI's native switch where one exists; otherwise parks the item in `~/.agent-share/stash`.
- **Delete (`d` / `Delete`)**: press twice to confirm; never follows symlinks.
- **Repair broken links (`f`)**: relinks a dangling skill symlink to a unique matching skill folder.
- **Defaults (`b`)**: hides the plugins and `node_repl` MCP server that Codex ships itself until you press `b`.
- **Hide CLIs (`h`)**: drop the CLIs you don't use from the tabs, list and share dialog. Their files are left alone, and they still count when checking whether a shared skill is safe to delete.

The first run asks which CLIs to show. Hidden CLIs, sort order and the `a` / `b` toggles are remembered in `~/.agent-share/settings.json`.

Before any config file is changed, it is backed up to `~/.agent-share/backups`. Writes are atomic, and Codex `config.toml` is edited in place so comments survive.

| Key | Action | Key | Action |
|---|---|---|---|
| `↑` `↓` `PgUp` `PgDn` `Home` `End` | Move | `k` | Cycle kind filter |
| `←` `→` / `Tab` / `Shift+Tab` | Switch CLI tab | `s` | Cycle sort (`name`, `kind`, `cli`, `state`) |
| `Space` / `Ctrl+A` | Mark row / all visible | `b` | Show / hide CLI defaults |
| `Enter` | Share marked rows | `a` | Show / hide items in every CLI |
| `e` | Enable / disable | `/` / `Ctrl+F` | Search (`Enter` keeps, `Esc` clears) |
| `d` / `Delete` | Delete (press twice) | `o` | Open in file manager |
| `f` | Repair broken skill links | `z` | Open in `$VISUAL` / `$EDITOR` |
| `h` | Show / hide CLIs | `r` | Rescan |
| `Esc` | Clear marks / cancel | `?` | Toggle help |
| `q` / `Ctrl+C` | Quit | | |

<details>
<summary>Where each CLI's files are read from</summary>

| CLI | MCP servers | Skills | Agents | Plugins |
|---|---|---|---|---|
| **Claude Code** | `~/.claude.json`, `.mcp.json` | `~/.claude/skills`, `.claude/skills` | `~/.claude/agents`, `.claude/agents` | `claude plugin list` (fallback: `~/.claude/plugins/installed_plugins.json`) |
| **Codex** | `~/.codex/config.toml`, `.codex/config.toml` | `~/.agents/skills`, `~/.codex/skills`, `.agents/skills`, `[[skills.config]]` | `~/.codex/agents`, `.codex/agents` | `~/.codex/plugins/cache/<marketplace>/<plugin>/<version>` |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `~/.gemini/config/skills`, `skills.json`, `.agents/skills` | `~/.gemini/config/agents`, `.agents/agents` | `~/.gemini/config/plugins`, `plugins.json`, `.agents/plugins` |
| **Pi** | `~/.pi/agent/mcp.json`, `.pi/mcp.json` | `~/.pi/agent/skills`, `~/.agents/skills`, `.pi/skills`, `.agents/skills`, `settings.json` | `~/.pi/agent/agents`, `.pi/agents` | `~/.pi/agent/settings.json` `packages` |

Project paths are read from `--cwd` (default: current directory); `.agents/` paths are also walked up to the repo root.

</details>

Tests: `python3 -m unittest discover -s tests`. License: [MIT](LICENSE).
