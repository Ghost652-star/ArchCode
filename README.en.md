# ArchCode

**[Download for Windows x64 · v0.3.0](https://github.com/Ghost652-star/ArchCode/releases/download/v0.3.0/ArchCode-0.3.0-windows-x64-setup.exe)** · [Release notes and SHA256 checksums](https://github.com/Ghost652-star/ArchCode/releases/tag/v0.3.0)

[简体中文](README.md) · [Windows releases](https://github.com/Ghost652-star/ArchCode/releases) · [Technical reference in Chinese](REFERENCE.md)

ArchCode is a Python coding assistant for local projects. Run it in a terminal, a browser, or a Windows desktop window. Delegate tasks to multiple agents, inspect tool activity, and review changes in a read-only Git panel.

![Workspace with parallel tasks and file references](assets/screenshots/workspace.png)

The screenshot uses a temporary repository and simulated model responses.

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

Open [localhost:8000](http://localhost:8000) for the web UI. Press Ctrl+K to search commands, sessions, and files. Use @ to reference files or / to list commands.

Project sessions and local settings live in each workspace’s `.archcode/` by default. Review ignore rules before committing. The desktop app keeps user settings in the directory chosen during installation.

See the [architecture diagram](README.md#架构) and [Windows build instructions](README.md#构建与发布).
