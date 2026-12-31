# ArchCode

**[Download for Windows x64 · v0.3.5](https://github.com/Ghost652-star/ArchCode/releases/download/v0.3.5/ArchCode-0.3.5-windows-x64-setup.exe)** · [Release notes and SHA256 checksums](https://github.com/Ghost652-star/ArchCode/releases/tag/v0.3.5)

[简体中文](README.md) · [Windows releases](https://github.com/Ghost652-star/ArchCode/releases) · [Technical reference in Chinese](REFERENCE.md)

ArchCode is a Python coding assistant for local projects. Run it in a terminal, a browser, or a Windows desktop window. Delegate tasks to multiple agents, inspect tool activity, and review changes in a read-only Git panel.

![ArchCode workspace with session navigation, tool results, sub-agents, and file references](assets/screenshots/workspace.png)

The screenshot shows the Web UI built from the current source using an example repository, sessions, and task records. The Windows installer shows the UI for its corresponding release.

## Windows desktop

Download the Windows x64 installer from the [latest release](https://github.com/Ghost652-star/ArchCode/releases/latest). It requires WebView2. Choose separate installation and data directories. Open a project and configure your provider under Settings → Models before sending your first message.

The installer is unsigned. Verify the source and check the published SHA256 before installation. Updates require confirmation.

## Run from source

Install Python 3.11 or later and uv. For the web UI, also install Node.js and npm.

```sh
git clone https://github.com/Ghost652-star/ArchCode.git
cd ArchCode
uv sync
```

Create `.archcode/config.yaml` with the [minimal provider settings](README.md#2-连接模型). Set the referenced API key in your shell and replace the example model and endpoint with ones supported by your provider.

```sh
# Terminal
uv run archcode -w "../my-project"

# Browser
npm --prefix web ci
npm --prefix web run build
uv run archcode --web -w "../my-project"
```

Open [localhost:8000](http://localhost:8000) for the web UI. Press Ctrl+K to search commands, sessions, files, and conversation text. Use @ to reference files or / to list commands; select code in a file, diff, or assistant block to quote it into your next message.

## Web workspace

The sidebar groups sessions by workspace. The conversation groups consecutive tool calls of the same kind and expands failures so you can read the error. Use the right panel to switch between the session overview, project files, and Git review. On narrow screens, the panel opens as a drawer.

Git review groups unstaged, staged, and untracked files. Open a file to inspect its diff. Session Changes shows diffs reported by file editing tools in the current conversation. [View the Git review screenshot](assets/screenshots/git-review.png).

Project sessions and local settings live in each workspace’s `.archcode/` by default. Review ignore rules before committing. The desktop app keeps user settings in the directory chosen during installation.

### Themes and wallpapers

> Available in the current source. The Windows v0.3.5 installer does not include these options. Wallpapers are off by default.

Open **Settings → Appearance** to choose one of five skins. Pick a gradient or drop in a PNG, JPEG, or static WebP image. Preview the full workspace and select **Apply** to save. Automatic dimming fades the background during conversations, tool runs, and file review. Switching skins preserves your typography and layout density.

The Web app stores images in the current browser profile for this site. The desktop app stores them in your chosen user data directory. [View the appearance settings](assets/screenshots/appearance.png).

## Coding Workflow and Runtime Management

> Available in the current source. The Windows v0.3.5 installer does not include these features yet.

- **Code references**: select consecutive lines in file previews, Git diffs, or assistant code blocks and choose "Quote into chat" (up to 10 snippets / 32,000 characters). References stay with the draft; in history you can expand the original text, see the source file and line range, and choose "Locate source file" to highlight those lines (diff old sides and assistant code blocks keep the quoted text only).
- **Message search**: `Ctrl+K` searches visible conversation text, opens read-only original messages with keyword highlights, and jumps between matches. The workspace-local index builds in a background thread and can be rebuilt from Settings → Operations.
- **Live steering**: while a task is running, "Add to current task" injects an instruction at the next safe decision point without interrupting an in-flight model call or tool. Pending instructions can be withdrawn; undelivered ones can be put back into the composer. Terminal users can run `/steer <text>`.
- **Execution reports and safe restore**: the session overview shows per-turn file changes, command exit codes, failed tools, sub-tasks and token use. Controlled EditFile/WriteFile changes can be previewed and undone; files modified outside the turn are refused, and each restore keeps an inverse snapshot. Branches from historical messages start a new session without touching files on disk.
- **Operations**: inspect token/cache/cost statistics and trends, configure per-role sub-agent model policies and prices, tune retention and optional diagnostic logging, and clean checkpoints, tool results, usage history, or the search index by category.
- **Multi-agent studio**: the Agents view offers a task list, a parent/child relationship graph, and an optional 2D pixel virtual office using real task phases, models, tool counts, elapsed time and worktrees, adapting to the active theme, skin and reduced-motion preference.

See the [architecture diagram](README.md#架构) and [Windows build instructions](README.md#构建与发布).
