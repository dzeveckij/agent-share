# agent-share

You set up an MCP server, skill, or agent in one coding CLI, then have to redo it in a different format for every other one. `agent-share` lets you set it up once and share it to Claude Code, Codex, Cursor, Copilot, OpenCode and [29 more](#supported-clis) from one terminal UI.

![Sharing the github MCP server from Claude Code to Codex and Pi](docs/demo.gif)

## Run

```sh
uvx --from git+https://github.com/dzeveckij/agent-share agent-share  # run without installing
uv tool install git+https://github.com/dzeveckij/agent-share         # install, then run: agent-share
python3 -m agent_share                                               # from a local clone
```

Requires Python 3.11+ on macOS or Linux, no dependencies. Pass `--list` for plain output, `--json` for JSON, or `--cwd <dir>` to scan another project.

## What it does

- **Share (`Enter`)**: converts MCP configs between JSON and Codex TOML, and agents between Markdown and TOML. Environment references such as `${TOKEN}` are rewritten to each CLI's own form. Unchecking a CLI removes the item there after confirmation. Plugins can only be shared into Antigravity (via `agy`).
- **Enable / disable (`e`)**: uses each CLI's native switch where one exists; otherwise parks the item in `~/.agent-share/stash`.
- **Delete (`d` / `Delete`)**: press twice to confirm; never follows symlinks.
- **Repair broken links (`f`)**: relinks a dangling skill symlink to a unique matching skill folder.
- **Defaults (`b`)**: hides the plugins and `node_repl` MCP server that Codex ships itself until you press `b`.
- **Hide CLIs (`h`)**: drop the CLIs you don't use from the tabs, list and share dialog. Their files are left alone, and they still count when checking whether a shared skill is safe to delete.

The first run asks which CLIs to show. Hidden CLIs, sort order and the `a` / `b` toggles are remembered in `~/.agent-share/settings.json`.

Before any config file is changed, it is backed up to `~/.agent-share/backups`. Writes are atomic, and `config.toml` files are edited in place so comments survive. JSON files are rewritten, so comments in them (common in Zed, VS Code and `opencode.jsonc`) are only kept in the backup.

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

## Supported CLIs

- **Everything, plugins included:** Claude Code, Codex, Antigravity, Pi
- **MCP servers, skills and agents:** Cursor, Gemini CLI, GitHub Copilot CLI, OpenCode, Kilo Code, Factory Droid, Kiro, Qwen Code, Kimi Code, Grok Build, OMP, Junie, Augment
- **MCP servers and skills:** Cline, Windsurf, Amp, Crush, Devin, OpenClaw, OpenHands
- **MCP servers:** VS Code, Zed
- **Skills:** Goose, Hermes, Mistral Vibe, Command Code, Qoder, Continue, Trae, CodeBuddy

Only CLIs that are set up on your machine are listed. Good to know:

- Many CLIs read `~/.agents/skills` directly, so a skill there already belongs to all of them. Disabling it for every CLI at once parks the folder; disabling it in one works only if that CLI has its own switch.
- Some CLIs also load Claude Code's skills and agents by themselves. Those are listed under Claude Code only.
- An agent's `tools` limits are kept for Claude Code, Pi, Antigravity, Kimi Code and Grok Build, and become read-only or full access for Cursor and Kiro. Every other CLI gets the agent without them, so check read-only agents after sharing.

<details>
<summary>Where each CLI's files are read from</summary>

| CLI | MCP servers | Skills | Agents | Plugins |
|---|---|---|---|---|
| **Claude Code** | `~/.claude.json`, `.mcp.json` | `~/.claude/skills`, `.claude/skills` | `~/.claude/agents`, `.claude/agents` | `claude plugin list` (fallback: `~/.claude/plugins/installed_plugins.json`) |
| **Codex** | `~/.codex/config.toml`, `.codex/config.toml` | `~/.agents/skills`, `~/.codex/skills`, `.agents/skills`, `[[skills.config]]` | `~/.codex/agents`, `.codex/agents` | `~/.codex/plugins/cache/<marketplace>/<plugin>/<version>` |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `~/.gemini/config/skills`, `skills.json`, `.agents/skills` | `~/.gemini/config/agents`, `.agents/agents` | `~/.gemini/config/plugins`, `plugins.json`, `.agents/plugins` |
| **Pi** | `~/.pi/agent/mcp.json`, `.pi/mcp.json` | `~/.pi/agent/skills`, `~/.agents/skills`, `.pi/skills`, `.agents/skills`, `settings.json` | `~/.pi/agent/agents`, `.pi/agents` | `~/.pi/agent/settings.json` `packages` |

| CLI | MCP servers | Skills | Agents |
|---|---|---|---|
| **Cursor** | `~/.cursor/mcp.json`, `.cursor/mcp.json` | `~/.cursor/skills`, `.cursor/skills`, `.agents/skills` | `~/.cursor/agents`, `.cursor/agents` |
| **Gemini CLI** | `~/.gemini/settings.json`, `.gemini/settings.json` | `~/.gemini/skills`, `.gemini/skills`, `.agents/skills` | `~/.gemini/agents`, `.gemini/agents` |
| **GitHub Copilot CLI** | `~/.copilot/mcp-config.json`, `.github/mcp.json` | `~/.copilot/skills`, `.github/skills`, `.agents/skills` | `~/.copilot/agents`, `.github/agents` |
| **OpenCode** | `~/.config/opencode/opencode.jsonc`, `~/.config/opencode/opencode.json`, `opencode.jsonc`, `opencode.json`, `.opencode/opencode.jsonc`, `.opencode/opencode.json` | `~/.config/opencode/skills`, `.opencode/skills`, `.agents/skills` | `~/.config/opencode/agents`, `.opencode/agents` |
| **Kilo Code** | `~/.config/kilo/kilo.jsonc`, `~/.config/kilo/kilo.json`, `.kilo/kilo.jsonc`, `.kilo/kilo.json` | `~/.kilo/skills`, `~/.kilocode/skills`, `.kilo/skills`, `.agents/skills` | `~/.config/kilo/agents`, `.kilo/agents` |
| **VS Code** | `<VS Code user folder>/mcp.json`, `.vscode/mcp.json` | – | – |
| **Cline** | `~/.cline/data/settings/cline_mcp_settings.json`, `<VS Code user folder>/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json` | `~/.cline/skills`, `.cline/skills`, `.agents/skills` | – |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` | `~/.codeium/windsurf/skills`, `.windsurf/skills`, `.agents/skills` | – |
| **Zed** | `~/.config/zed/settings.json`, `.zed/settings.json` | `.agents/skills` | – |
| **Amp** | `~/.config/amp/settings.json`, `~/.config/amp/settings.jsonc`, `.amp/settings.json` | `~/.config/amp/skills`, `~/.config/agents/skills`, `.agents/skills` | – |
| **Factory Droid** | `~/.factory/mcp.json`, `.factory/mcp.json` | `~/.factory/skills`, `.factory/skills`, `.agents/skills` | `~/.factory/droids`, `.factory/droids` |
| **Kiro** | `~/.kiro/settings/mcp.json`, `.kiro/settings/mcp.json` | `~/.kiro/skills`, `.kiro/skills`, `.agents/skills` | `~/.kiro/agents`, `.kiro/agents` |
| **Qwen Code** | `~/.qwen/settings.json`, `.qwen/settings.json` | `~/.qwen/skills`, `.qwen/skills`, `.agents/skills` | `~/.qwen/agents`, `.qwen/agents` |
| **Kimi Code** | `~/.kimi-code/mcp.json`, `.kimi-code/mcp.json` | `~/.kimi-code/skills`, `.kimi-code/skills`, `.agents/skills` | `~/.kimi-code/agents`, `.kimi-code/agents` |
| **Grok Build** | `~/.grok/config.toml`, `.grok/config.toml` | `~/.grok/skills`, `.grok/skills`, `.agents/skills` | `~/.grok/agents`, `.grok/agents` |
| **OMP** | `~/.omp/agent/mcp.json`, `.omp/mcp.json` | `~/.omp/agent/skills`, `.omp/skills`, `.agents/skills` | `~/.omp/agent/agents`, `.omp/agents` |
| **Crush** | `~/.config/crush/crush.json`, `crush.json`, `.crush.json` | `~/.config/crush/skills`, `.crush/skills`, `.agents/skills` | – |
| **Junie** | `~/.junie/mcp/mcp.json`, `.junie/mcp/mcp.json` | `~/.junie/skills`, `.junie/skills`, `.agents/skills` | `~/.junie/agents`, `.junie/agents` |
| **Devin** | `~/.config/devin/mcp_config.json`, `.devin/mcp_config.json` | `~/.config/devin/skills`, `.devin/skills`, `.agents/skills` | – |
| **Augment** | `~/.augment/settings.json`, `.augment/settings.json` | `~/.augment/skills`, `.augment/skills`, `.agents/skills` | `~/.augment/agents`, `.augment/agents` |
| **OpenClaw** | `~/.openclaw/openclaw.json` | `~/.openclaw/skills`, `.agents/skills` | – |
| **OpenHands** | `~/.openhands/mcp.json` | `~/.openhands/skills`, `.openhands/skills`, `.agents/skills` | – |
| **Goose** | – | `~/.config/goose/skills`, `.goose/skills`, `.agents/skills` | – |
| **Hermes** | – | `~/.hermes/skills` | – |
| **Mistral Vibe** | – | `~/.vibe/skills`, `.vibe/skills`, `.agents/skills` | – |
| **Command Code** | – | `~/.commandcode/skills`, `.commandcode/skills`, `.agents/skills` | – |
| **Qoder** | – | `~/.qoder/skills`, `.qoder/skills`, `.agents/skills` | – |
| **Continue** | – | `~/.continue/skills`, `.continue/skills` | – |
| **Trae** | – | `~/.trae/skills`, `.trae/skills` | – |
| **CodeBuddy** | – | `~/.codebuddy/skills`, `.codebuddy/skills` | – |

Paths without `~` are project paths; `.agents/skills` is read from both places.

Project paths are read from `--cwd` (default: current directory); `.agents/` paths are also walked up to the repo root.

</details>

Tests: `python3 -m unittest discover -s tests`. License: [MIT](LICENSE).
