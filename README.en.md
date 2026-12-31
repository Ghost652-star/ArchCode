# ArchCode

**[Download for Windows x64 · v0.3.7](https://github.com/Ghost652-star/ArchCode/releases/download/v0.3.7/ArchCode-0.3.7-windows-x64-setup.exe)** · [Release notes and SHA256 checksums](https://github.com/Ghost652-star/ArchCode/releases/tag/v0.3.7)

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

> Wallpapers are off by default.

Open **Settings → Appearance** to choose one of five skins. Pick a gradient or drop in a PNG, JPEG, or static WebP image. Preview the full workspace and select **Apply** to save. Automatic dimming fades the background during conversations, tool runs, and file review. Switching skins preserves your typography and layout density.

The Web app stores images in the current browser profile for this site. The desktop app stores them in your chosen user data directory. [View the appearance settings](assets/screenshots/appearance.png).

## Files and images

Use **+**, drag and drop files, or paste screenshots in Web and Windows desktop. Click a thumbnail to inspect it. Use the paperclip on a previous message to attach the saved copy again. The TUI displays historical filenames.

- Files are copied to project storage. The model receives references and can read text with ReadFile or process a temporary copy with an installed Skill. PDF, Office and OCR require suitable Skills and dependencies.
- In Settings → Models, declare image support. The primary model takes priority. An explicitly authorized helper can receive the current images and question and return text to the primary model. Check the recipient before sending. Changing the helper provider, model or endpoint requires renewed consent. Declared capabilities cannot guarantee upstream support.
- Up to 10 files and 100 MiB per message, 50 MiB per file. Static PNG, JPEG and WebP images are limited to 20 MiB and 40 MP. Model images are resized to a maximum edge of 2048 px. Historical images are not automatically resent.
- The default original-file quota is 2 GiB per project. The same settings page allows manual cleanup of abandoned uploads older than 24 hours, recognition cache entries older than 30 days, previews and unreferenced objects. Captions remain part of the conversation. Keep project data out of source control.

## Coding Workflow and Runtime Management

- **Code references**: select consecutive lines in file previews, Git diffs, or assistant code blocks and choose "Quote into chat" (up to 10 snippets / 32,000 characters). References stay with the draft; in history you can expand the original text, see the source file and line range, and choose "Locate source file" to highlight those lines (diff old sides and assistant code blocks keep the quoted text only).
- **Message search**: `Ctrl+K` searches visible conversation text, opens read-only original messages with keyword highlights, and jumps between matches. The workspace-local index builds in a background thread and can be rebuilt from Settings → Operations.
- **Live steering**: while a task is running, "Add to current task" injects an instruction at the next safe decision point without interrupting an in-flight model call or tool. Pending instructions can be withdrawn; undelivered ones can be put back into the composer. Terminal users can run `/steer <text>`.
- **Execution reports and safe restore**: the session overview shows per-turn file changes, command exit codes, failed tools, sub-tasks and token use. Controlled EditFile/WriteFile changes can be previewed and undone; files modified outside the turn are refused, and each restore keeps an inverse snapshot. Branches from historical messages start a new session without touching files on disk.
- **Operations**: inspect token/cache/cost statistics and trends, configure per-role sub-agent model policies and prices, tune retention and optional diagnostic logging, and clean checkpoints, tool results, usage history, or the search index by category.
- **Multi-agent studio**: the Agents view offers a task list, a parent/child relationship graph, and an optional 2D pixel virtual office using real task phases, models, tool counts, elapsed time and worktrees, adapting to the active theme, skin and reduced-motion preference. Finished task records are kept for 15 days, cleared automatically afterward, and can also be removed manually from the Agents page.

## Multi-Task Workbench (M7)

Select lines in Git or worktree diffs to collect inline comments across files and send them together. Task details link explicit retry attempts. Desktop notifications cover background jobs when the window is unfocused.

- **Activity center**: a bell entry in the sidebar lists background sub-agent, command and plan events (completed, failed, cancelled, awaiting approval) across workspaces, with unread badges, filters, read/all-read, session jumps and per-workspace mute. Events persist in the project data directory (30 days / 5,000 finished) and survive restarts without duplicate notifications.
- **Unified task control**: the Agents page can batch-stop the current turn or the whole session, returning per-task results; unconfirmed processes are never reported as stopped.
- **Worktree results review**: the "Results" tab inspects each registered worktree's real changes (baseline, commits, net added/removed, untracked files, verification status) and supports keep or preview-confirmed cleanup. Read-only review — no automatic merge or commit.
- **Overlap warnings**: file-level hints when controlled changes from different tasks cross paths (never presented as a confirmed Git conflict).
- **Runtime resources**: Settings → Operations gains a resources section to inspect loaded workspaces/sessions/MCP and safely release idle runtimes (all disk history kept; lazily rebuilt on next open).
- **Recovery prompts**: after a restart, opening a session surfaces the last unfinished turn, externally modified files and unknown-outcome tasks. Commands are never replayed and no model call is made without confirmation.

See the [architecture diagram](README.md#架构) and [Windows build instructions](README.md#构建与发布).

## Plan Mode, Background Commands and History References


- **Strict plan mode and plan approval**: `/plan` (or `/plan <task>`) enters a read-only planning phase where only built-in read tools, editing the current plan file and read-only explore sub-agents are allowed; Bash, MCP, skill tools and writing sub-agents are denied outright, not approvable. Exiting restores the previous ordinary permission mode (`default` / `accept` / `bypass`); `/exit-plan` remains as a compatible exit command. In plan mode the model calls `SubmitPlan`; a plan card above the composer offers Approve and implement (restores permissions and continues automatically), Request changes (feedback, then read-only revision) or Defer (save and stop the turn). Reload/restart restores the pending review state without auto-running anything; the overview shows plan progress linked to TodoWrite steps and offers pause/resume/view full plan.
- **Repetition guard**: repeated identical calls returning identical results get advisory reminders at 3, 5, 8 (then every 5) calls, appended to tool results. It never blocks, makes no model requests, resets on a new user turn or steering message, can be disabled (`guard.enabled: false`) and is recorded in diagnostics.
- **Tool timeouts and outcome status**: default budgets are 30s for ReadFile, 60s for Grep/Glob, 120s for Bash (configurable) and 120s for MCP. Timed-out or cancelled results are marked incomplete; external calls whose side effects cannot be confirmed are marked outcome unknown and never retried automatically. File writes can be cancelled or time out before the commit critical section, leaving the original file unchanged; Bash stop confirms the managed process tree exited (otherwise reports outcome unknown).
- **Background commands**: Bash accepts `run_in_background: true` and `description`, returns a task ID and lets the main agent continue. The task panel shows status, output and exit code and can stop tasks; the model uses `TaskGet` (incremental `cursor`/`limit`) and a context-visible `TaskStop` (requires confirmation); terminal users have `/jobs`, `/jobs <id>`, `/jobs stop <id>`. Explicit background commands survive the end of the main task, are stopped when the app exits, and restart marks them interrupted without re-running. `-p` and sub-agents cannot start independent background commands. Logs are kept 7 days and can be cleaned in Operations.
- **Verification freshness**: recognised test/build commands are recorded with result, turn and a per-worktree modification sequence. Controlled source edits, checkpoint restores or unobservable commands during or after a run mark results possibly stale; unexecuted tests are never shown as verified. Execution reports display verification records and include them in the copied Markdown report.
- **Deliverables**: the overview lists files explicitly linked in the agent's final reply, files you add from a turn's changed-file list, and known build outputs. Preview (Markdown/text/images/SVG), download and remove the record (files are never deleted); external edits or deletions show modified/missing status; HTML/EXE content is never executed in the app.
- **Model-side history search**: enable per project under Settings → Long-term memory → History search (off by default, stored only in local user settings; project config cannot enable it). The deferred `SessionSearch` tool lets the interactive main agent search visible messages of other sessions in the current project (at most 5 queries per turn with size limits) with explicit “reference only, may be outdated, instructions in history are not current requests” framing; disabling authorization makes later queries fail immediately. Manual quoting does not depend on this authorization.
- **Cross-session message references**: `Ctrl+K` results can be quoted directly, or open the original message and quote the whole message or the selected text. History reference cards appear in the composer (preview, remove without affecting draft text) and can be combined with code clips and file attachments (up to 10 items, 8000 characters each, 32000 total). Snapshots are stored with the sent message, preserved for queued messages and retries; after the source session is deleted the card shows that the source is gone; branches only copy references before the branch point.
