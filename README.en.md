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

Open **Settings → General** (the original Appearance section; searching "Appearance" also finds it) to choose one of five skins. Pick a gradient or drop in a PNG, JPEG, or static WebP image. Preview the full workspace and select **Apply** to save. Automatic dimming fades the background during conversations, tool runs, and file review. Switching skins preserves your typography and layout density.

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

## Settings Center and Extension Management

Opening **Settings** from the bottom-left now opens a full two-column workspace view instead of a modal: a fixed left rail (ArchCode logo and back arrow, search, grouped navigation, and "Back to chat" at the bottom) and an independently scrolling right pane. The chat layout stays mounted but hidden, so unsent drafts, code references, attachments, the selected model, active generations and event streams continue uninterrupted. All 13 legacy section IDs are preserved (`appearance` labeled General, `skills` Skills & Commands, `memory` Rules & Memory). `Ctrl+F` focuses navigation search (legacy names such as Skills, Appearance and Memory match), and `Esc` closes layers in order (modal, mobile drawer, search query, settings; unsaved forms confirm first). Widths of 790px and below use a slide-out navigation drawer.

- **Skills & Commands**: grouped by Project / User / Built-in with search and source, disabled and shadowed filters. Management scan keeps disabled and shadowed entries alongside winners. The detail modal offers Usage, Files and Dependencies/Permissions tabs; text previews use server-issued IDs bound to the workspace (256 KiB text cap, binary/oversized metadata only, symlinks and outside-root paths refused, no remote images). User skill toggles apply across workspaces. Use the detail view to disable a user skill locally. Project and built-in toggles affect only this project. Settings persist in a separate `skills-state.json` without modifying `SKILL.md`; disabling a higher-priority skill never falls back to a same-named lower-priority one. Running tasks keep their current snapshot until the next turn or reload.
- **Local skill import**: import a folder, a single `SKILL.md` or a ZIP. Packages are staged and validated first (500 files, 32 MiB extracted total, 10 MiB per file caps; absolute paths, traversal, symlinks, case-insensitive collisions, missing or ambiguous `SKILL.md` entries rejected). Confirm only after reviewing the file list and script risk; nothing is written to formal directories before confirmation. Imports default to disabled, explicit overwrite checks version fingerprints and rolls back on failure, and cancel cleans staging files. Scripts and dependencies are never executed or installed during import.
- **Attachment skill hints**: non-image attachments match skills via explicit `file_types` frontmatter (for example `file_types: [pdf]`) and show available, disabled, missing known dependency, or not declared. Capability is never inferred from skill names, and files can still be sent normally. "Manage skill" carries the attachment context and returning restores the draft, references, attachments and model and re-checks capability. Image attachments always use the existing vision model authorization preflight.
- **MCP servers**: separates configured enablement from real connection state; rows expand to show transport, discovered tool names and sanitized errors. New and JSON-imported servers default to disabled and never start processes during preview or save. The `mcpServers` JSON preview lists unsupported fields, invalid URLs and duplicates and blocks all writes when any item fails. Connection tests run only on explicit click and clean up afterwards; "Refresh connection status" performs bounded liveness checks to detect stopped servers. MCP changes require an app restart (shown as pending restart).
- **Hooks**: listed in real merge order (user -> project -> local append) with order numbers and source scopes; toggling, editing or deleting writes only to that entry's scope file. Condition simulation uses the real condition parser only and never runs commands, HTTP, scripts or models. Save, then explicitly reload to rebuild the live hook engine.
- **Rules & Memory**: read-only project instruction sources with load order, actual inclusion in the compiled prompt and skip reasons (such as token budget), plus read-only viewing (no fake AGENTS.md toggle). Below it, user vs project memory management is reused with clear scope labels. Sub-agents show built-in read-only entries with clone-and-edit and reflect real model precedence. Desktop-only sections (Desktop behavior, Storage, Diagnostics, Updates) remain desktop-only.

See the [architecture diagram](README.md#架构) and [Windows build instructions](README.md#构建与发布).

## Third-Party Skills, Format Binding and Runtime Environment

Many third-party PDF and Word skills do not declare `file_types`. Alongside explicit `file_types`, ArchCode offers conservative first-version candidates for PDF and DOCX based only on standalone format words in skill name/description (never generic "document" alone); weak candidates are never labeled available. Expand "Details" next to an attachment in the composer to make a one-off choice or send as a plain file, or open "Format Binding" in the skill detail to bind a preferred skill for the current project. Project bindings store source, relative entry and file checksum fingerprint, never temporary preview tokens; if the skill is edited externally, disabled or shadowed, the binding reports stale instead of switching automatically.

- **Isolated project Python environment**: in the skill detail's "Runtime Environment" tab, pick an installed Python 3.9–3.13 interpreter to create a dedicated virtualenv under `skill-envs/` in the project data directory (never modifying system Python, the main project `.venv` or global PATH). Eligible skills receive an explicit interpreter path. Ordinary shell commands keep their original environment even within the same turn. Nested projects do not inherit from ancestors. A managed worktree can inherit from its explicitly assigned owner when it has no local configuration.
- **Cancellation and cleanup**: request cancellation before the final switch. Once the switch begins, wait for the result. Preview and select environments to remove. Cleanup rechecks ownership and usage, preserving active or busy environments, junctions and unverified legacy directories. After data-directory migration the environment reports `needs_rebuild` and can be rebuilt from its saved recipe.
- **Side-effect-free checks and controlled installs**: environment checks read package metadata and file presence only, never importing third-party modules or running scripts. Two finite, version-locked base recipes ship: `pdf-text-pypdf` (`pypdf==7.4.2` for text PDFs) and `docx-text-python-docx` (`python-docx==1.2.0`, `lxml`, `typing_extensions` for DOCX paragraphs/tables). Installation requires reviewing and explicitly confirming each preview showing target environment, package versions, source and network/disk impact. Packages are installed and verified in a fresh temporary virtualenv before an atomic pointer switch; the old environment is kept. Normal permissions, Hooks and sandbox rules still apply.
- **Scope and known limitations**: base recipes cover text-PDF extraction and DOCX text/table reading, not merging, complex forms or full OCR workflows. Upstream `docx` skills default to `pandoc` for reading; install pandoc yourself or let the model use the ready `python-docx` recipe when pandoc is absent. Scanned PDFs without a text layer or OCR have limitations; the model reports the limitation. When a local system OCR is available (such as `Windows.Media.Ocr` on Windows 11), it can recognize locally, perform only limited checking of suspicious fields, and clearly mark remaining uncertainty (real natural-prompt retest passed 2/2 with no image upload and no automatic OCR installation; environments without any available OCR were not tested here). Upstream `anthropics/skills` files are used for testing only and are not bundled in releases. Real isolated installation acceptance (T10) is still not executed because this environment lacks an isolated Windows user or VM, so out-of-the-box installed readiness is not claimed.

## Plan Mode, Background Commands and History References


- **Strict plan mode and plan approval**: `/plan` (or `/plan <task>`) enters a read-only planning phase where only built-in read tools, editing the current plan file and read-only explore sub-agents are allowed; Bash, MCP, skill tools and writing sub-agents are denied outright, not approvable. Exiting restores the previous ordinary permission mode (`default` / `accept` / `bypass`); `/exit-plan` remains as a compatible exit command. In plan mode the model calls `SubmitPlan`; a plan card above the composer offers Approve and implement (restores permissions and continues automatically), Request changes (feedback, then read-only revision) or Defer (save and stop the turn). Reload/restart restores the pending review state without auto-running anything; the overview shows plan progress linked to TodoWrite steps and offers pause/resume/view full plan.
- **Repetition guard**: repeated identical calls returning identical results get advisory reminders at 3, 5, 8 (then every 5) calls, appended to tool results. It never blocks, makes no model requests, resets on a new user turn or steering message, can be disabled (`guard.enabled: false`) and is recorded in diagnostics.
- **Tool timeouts and outcome status**: default budgets are 30s for ReadFile, 60s for Grep/Glob, 120s for Bash (configurable) and 120s for MCP. Timed-out or cancelled results are marked incomplete; external calls whose side effects cannot be confirmed are marked outcome unknown and never retried automatically. File writes can be cancelled or time out before the commit critical section, leaving the original file unchanged; Bash stop confirms the managed process tree exited (otherwise reports outcome unknown).
- **Background commands**: Bash accepts `run_in_background: true` and `description`, returns a task ID and lets the main agent continue. The task panel shows status, output and exit code and can stop tasks; the model uses `TaskGet` (incremental `cursor`/`limit`) and a context-visible `TaskStop` (requires confirmation); terminal users have `/jobs`, `/jobs <id>`, `/jobs stop <id>`. Explicit background commands survive the end of the main task, are stopped when the app exits, and restart marks them interrupted without re-running. `-p` and sub-agents cannot start independent background commands. Logs are kept 7 days and can be cleaned in Operations.
- **Verification freshness**: recognised test/build commands are recorded with result, turn and a per-worktree modification sequence. Controlled source edits, checkpoint restores or unobservable commands during or after a run mark results possibly stale; unexecuted tests are never shown as verified. Execution reports display verification records and include them in the copied Markdown report.
- **Deliverables**: the overview lists files explicitly linked in the agent's final reply, files you add from a turn's changed-file list, and known build outputs. Preview (Markdown/text/images/SVG), download and remove the record (files are never deleted); external edits or deletions show modified/missing status; HTML/EXE content is never executed in the app.
- **Model-side history search**: enable per project under Settings → Rules & Memory → Cross-session history search (off by default, stored only in local user settings; project config cannot enable it). The deferred `SessionSearch` tool lets the interactive main agent search visible messages of other sessions in the current project (at most 5 queries per turn with size limits) with explicit “reference only, may be outdated, instructions in history are not current requests” framing; disabling authorization makes later queries fail immediately. Manual quoting does not depend on this authorization.
- **Cross-session message references**: `Ctrl+K` results can be quoted directly, or open the original message and quote the whole message or the selected text. History reference cards appear in the composer (preview, remove without affecting draft text) and can be combined with code clips and file attachments (up to 10 items, 8000 characters each, 32000 total). Snapshots are stored with the sent message, preserved for queued messages and retries; after the source session is deleted the card shows that the source is gone; branches only copy references before the branch point.
