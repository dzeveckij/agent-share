# Agent-Share

A zero-dependency Python TUI to inspect, toggle, delete, and share MCP servers, skills, agents, and plugins across AI coding CLIs: Claude Code, Codex, Antigravity (`agy`), and Pi.

![agent-share listing assets across four CLIs](docs/screenshot-main.png)

![Sharing an MCP server to Codex and Pi](docs/screenshot-share.png)

## Install / Run

Requires Python 3.11+ on macOS or Linux. No external packages to install.

```sh
python3 main.py                                     # interactive TUI
python3 main.py --list                              # print inventory (--no-color for plain text)
python3 main.py --json                              # machine-readable JSON inventory
python3 main.py --list --cli codex --kind skill --search browser
python3 main.py --cwd ~/code/my-repo                # scan project-level configs in that repo
python3 main.py --no-cli                            # skip claude / agy / pi CLI calls
```

## Supported CLIs

| CLI | MCP servers | Skills | Agents | Plugins |
|---|---|---|---|---|
| **Claude Code** | `~/.claude.json`, `.mcp.json` | `~/.claude/skills`, `.claude/skills` | `~/.claude/agents`, `.claude/agents` | `claude plugin list` (fallback: `~/.claude/plugins/installed_plugins.json`) |
| **Codex** | `~/.codex/config.toml`, `.codex/config.toml` | `~/.agents/skills`, `~/.codex/skills`, `.agents/skills`, `[[skills.config]]` | `~/.codex/agents`, `.codex/agents` | `~/.codex/plugins/cache/<marketplace>/<plugin>/<version>` |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `~/.gemini/config/skills`, `skills.json`, `.agents/skills` | `~/.gemini/config/agents`, `.agents/agents` | `~/.gemini/config/plugins`, `plugins.json`, `.agents/plugins` |
| **Pi** | `~/.pi/agent/mcp.json`, `.pi/mcp.json` | `~/.pi/agent/skills`, `~/.agents/skills`, `.pi/skills`, `.agents/skills`, `settings.json` | `~/.pi/agent/agents`, `.pi/agents` | `~/.pi/agent/settings.json` `packages` |

Project paths are read from `--cwd` (default: current directory); `.agents/` paths are also walked up to the repo root.

## How it works

- **Enable / disable (`e`)**: Uses each CLI's native switch where one exists (Codex `config.toml`, Pi `mcp.json` / `settings.json`, Antigravity `mcp_config.json` / `config.json`, `claude plugin enable/disable`). Everything else (all agents, Claude MCP servers and skills, Antigravity skills) is parked in `~/.agent-share/stash` and restored when re-enabled.
- **Share (`Enter`)**: Choose which CLIs should have the selected items; unchecking a CLI that already has an item removes it after confirmation. MCP entries convert between JSON and Codex TOML (stdio and HTTP/SSE, including bearer/env headers); agents convert between Markdown and Codex TOML (`developer_instructions`, mapping Claude tools to Antigravity). Skills in `~/.agents/skills` or already symlinked are symlinked; other skills are copied. Plugins can only be shared into Antigravity via `agy plugin install`.
- **Delete (`d` / `Delete`)**: Press twice to confirm. Never follows symlinks—deleting a linked skill removes only the link. A skill folder shared by multiple CLIs (such as in `~/.agents/skills`) is deleted only when all of them are selected; otherwise Codex/Pi hide it natively.
- **Broken links (`f`)**: Dangling skill symlinks show as red `broken` (search `broken` to filter them). Press `f` to relink to a unique existing skill folder with the same name, `d` to delete the link, or share a skill of that name to replace it.
- **Defaults (`b`)**: Plugins and the `node_repl` MCP server that Codex installs itself are hidden in the TUI until you press `b`. `--list` and `--json` always include them; JSON marks them `"default": true`.
- **Safety / backups**: Each modified config file is backed up once per session to `~/.agent-share/backups/<timestamp>/`. Writes are atomic, preserve file permissions, and edit Codex TOML in place to keep comments and formatting.

## Keyboard shortcuts

| Key | Action |
|---|---|
| `↑` `↓` `PgUp` `PgDn` `Home` `End` | Move |
| `←` `→` / `Tab` / `Shift+Tab` | Switch CLI tab |
| `Space` | Mark / unmark row |
| `Ctrl+A` | Mark all visible rows (again to clear) |
| `Enter` | Share marked rows across CLIs |
| `e` | Enable / disable |
| `d` / `Delete` | Delete (press twice to confirm) |
| `f` | Repair broken skill links |
| `k` | Cycle kind filter |
| `s` | Cycle sort (`name`, `kind`, `cli`, `state`) |
| `b` | Show / hide defaults that ship with a CLI (hidden at start) |
| `a` | Show / hide items every CLI already has |
| `/` / `Ctrl+F` | Search (`Enter` keeps, `Esc` clears) |
| `o` | Open location in file manager |
| `z` | Open in `$VISUAL` / `$EDITOR` |
| `r` | Rescan |
| `Esc` | Clear marks / cancel |
| `?` | Toggle help |
| `q` / `Ctrl+C` | Quit |

## Tests

```sh
python3 -m unittest discover -s tests
```

Uses an isolated temporary home directory and never touches your real configs.
