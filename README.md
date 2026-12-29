# AI CLI Monitoring

<p align="center">
  <strong>English</strong> | <a href="README.ko.md">한국어</a>
</p>

## Demo

https://github.com/user-attachments/assets/cfc2fe47-fc19-4eb8-81c6-56ec02fed13a

▶ **[Watch the video on YouTube](https://youtu.be/Nj9bGWEerjI)**

This Windows demo uses fictional projects and sample usage data.

<img src="docs/images/monitor-demo.png" alt="Windows demo showing sample Claude, Antigravity, and GPT usage and sessions that are running, complete, or waiting for input." width="420">

### Separate windows by AI

Give each service its own window and attach the windows to each other.

<img src="docs/images/split-windows.png" alt="Claude, GPT, and Antigravity in separate windows attached side by side." width="860">

### Compact mode

See remaining usage, time until reset, and session counts for all three services in one small window.

<img src="docs/images/compact-mode.png" alt="Compact window with usage bars, reset times, and session counts for Claude, Antigravity, and GPT" width="304">

### Desktop pet and custom skins

Switch to **Pet mode** in **Options → Display → Display mode**. The bundled animated Office Pet shows the status of Claude, GPT, and Antigravity beside it. Click the pet to see the selected quota bars and time until reset. Select a service to see its sessions. Expanding Antigravity also shows its shared Claude / GPT quota.

| Before clicking the pet | After clicking the pet |
| --- | --- |
| <img src="docs/images/pet-mode-before.png" alt="Office Pet with the three AI status rows" width="373"> | <img src="docs/images/pet-mode-after.png" alt="Pet details showing remaining quotas, reset countdowns, and Antigravity's expanded shared quota" width="367"> |

In **Pet management**, change the character size, toggle animation, and choose which quota periods appear. Use **Export pet** to get a template ZIP and **Import pet** to try your own PNG or animated WebP skin. [Create a desktop pet](docs/pets.md)

#### Djungarian Hamster skin

| Typing | Waiting for approval |
| --- | --- |
| <img src="docs/images/hamster-pet-before.png" alt="Pixel-art hamster typing with the three service statuses beside it" width="373"> | <img src="docs/images/hamster-pet-after.png" alt="Hamster raising one paw below the open detail popup" width="366"> |

1. [Download the hamster skin ZIP](https://raw.githubusercontent.com/rupicat/ai-cli-monitoring/main/assets/pets/djungarian-hamster.zip). The same ZIP is bundled at `_internal/assets/pets/djungarian-hamster.zip` in the Windows packages.
2. In **Options → Display**, set **Display mode** to **Pet mode**.
3. In **Pet management**, select **Import pet**, choose the ZIP, and select **Apply and save**. With **Animate pet** on, the hamster breathes while idle, types while working, raises a paw when it needs you, and hops on completion.

### Options

| Display | Visible sections |
| --- | --- |
| <img src="docs/images/options-display.png" alt="Display settings with Pet mode selected, including the skin preview, size, import and export, animation, and quota period options" width="340"> | <img src="docs/images/options-visible.png" alt="Usage and session visibility by service" width="340"> |

| Integrations | Plugins |
| --- | --- |
| <img src="docs/images/options-integrations.png" alt="Install, repair, or remove Codex, Claude, and Antigravity hooks" width="340"> | <img src="docs/images/options-plugins.png" alt="Share session counts and remaining usage with external apps" width="340"> |

| Alerts |
| --- |
| <img src="docs/images/options-alerts.png" alt="Completion and usage limit alerts, with session completion, usage warning, and usage reset sounds for each service" width="340"> |

## Features

Start work in your usual terminal or app and keep an eye on multiple projects in one window or in a separate window for each service.

| Service | Usage | Session status |
| --- | --- | --- |
| Claude | Remaining limits and reset times | Working, waiting for approval or input, done |
| Codex (shown as GPT) | Remaining limits and reset times | Working, waiting for approval or input, done |
| Antigravity | Gemini and Claude/GPT 5-hour and weekly limits via signed-in agy 1.5.22+ | Working, waiting for approval or input, done |

- Claude, Codex, and Antigravity usage refreshes at the interval set in [Options](#options). Select **↻** to refresh now, or hover over it to see how long ago usage was last refreshed. Collapse a usage card to see the remaining limit in the service header.
- In **Options → Display**, turn on **Compact UI mode** for usage bars, reset times, and session counts without individual session titles.
- Enable automatic resume for Codex or Antigravity in **Options → Display → Behavior**. Each is off by default. The monitor can send one continuation after a confirmed quota reset. Antigravity supports Gemini CLI conversations.
- Session rows show the model, recorded reasoning effort, and a preview of the current task. Sessions are grouped by folder, with subagents shown beneath their parent. Finished and stopped subagents drop off the list after 30 minutes.
- Use **Needs your input** to see sessions waiting for your approval or reply. Acknowledge finished sessions individually or let the monitor acknowledge visible completions while their AI app is in front.
- Share session counts and remaining usage with local apps from **Options → Plugins**. See the [developer integration guide](docs/external-integrations.md) and [Stream Deck setup](docs/stream-deck.md).
- Pin sessions you want to keep in view. Change the language, theme, visible sections, alerts, and more in [Options](#options).

## Getting started on Windows

Download the 0.18.3 Windows x64 installer or portable ZIP. Both packages include the Python runtime. [Release notes and SHA-256 checksums](https://github.com/rupicat/ai-cli-monitoring/releases/tag/v0.18.3)

| Download | How to run |
| --- | --- |
| **[Installer EXE](https://github.com/rupicat/ai-cli-monitoring/releases/download/v0.18.3/ai-cli-monitor-0.18.3-windows-x64-setup.exe)** | Run the installer, then open **AI CLI Monitoring** from the Start menu. |
| **[Portable ZIP](https://github.com/rupicat/ai-cli-monitoring/releases/download/v0.18.3/ai-cli-monitor-0.18.3-windows-x64.zip)** | Extract the whole folder and run **AI CLI 모니터.exe**. Keep the hook executable and the `_internal` folder next to it. |

Compare your download's SHA-256 hash with the value in the release notes. The installer EXE is unsigned.

### Run from source or build locally

Install **Python 3.10 or later**, add PySide6 with `python -m pip install PySide6-Essentials`, and run `start.cmd` from the repository. To start with sample data in PowerShell, run:

```powershell
python -B .\ai_cli_monitor.py --demo
```

After [setting up the build tools](docs/releases.md#windows-빌드), run the command below to build both packages. Omit `--iscc` to build only the portable ZIP.

```powershell
python scripts/build_windows.py --iscc 'C:\path\to\ISCC.exe'
```

See the [release guide (Korean)](docs/releases.md) for versioning and tag conventions.

## Getting started on Mac

There is no Mac download yet. Build the app yourself as described in [Run from source or build the app](#run-from-source-or-build-the-app).

- The monitor icon appears in the menu bar. Press **✕** or **Esc** to hide the window, and reopen it with **Open AI CLI Monitoring** in the menu bar menu or by clicking the Dock icon. Select **Quit** in the same menu to quit.
- Settings and session history are stored in `~/Library/Application Support/AI CLI Monitor/data/`, and the log in `~/Library/Logs/AI CLI Monitor/usage.log`.
- Hooks are registered with the app's location. If you move the app, select **Repair** in **Options → Integrations**. Select **Remove** for each service before deleting the app.

### Run from source or build the app

Install **Python 3.10 or later**, then set up the packages from the repository folder and start with sample data:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
.venv/bin/python ai_cli_monitor.py --demo
```

Run `.venv/bin/python ai_cli_monitor.py` to monitor your own sessions. To build the app ZIP and its checksum for your Mac's processor, including Apple silicon, run:

```bash
.venv/bin/python -m pip install -r requirements-build.txt
.venv/bin/python scripts/build_macos.py
```

The ZIP is created in `dist/ai-cli-monitor-<version>-macos-<processor>/`, for example `macos-arm64` on Apple silicon. Extract it and move **AI CLI Monitor** to the Applications folder before connecting services. A build made on Apple silicon has not been tested yet. See the [release guide (Korean)](docs/releases.md#macos-빌드) for what the build checks.

## Connect session monitoring

1. In the monitor, open **Options → Integrations**.
2. Select **Install** for each service you want to monitor. Use **Repair** if you moved the monitor or its hook registration is missing.
3. Start a new task in the connected service. Check that its session appears as working and changes to done when the task finishes.

### Codex session status

After installing the Codex hooks, review and trust them in **Settings → Hooks** or through the CLI's `/hooks` command. Then send a new request in the Codex session you want to monitor.

On macOS, Codex ships inside the ChatGPT app. Until you trust the hooks, Codex does not run them and its sessions stay off the list.

- The ChatGPT app's **Settings → Hooks** lists hooks only when the app has a project. Without one it shows "No hooks found", so create a project first.
- You can also trust them from a terminal with the Codex CLI bundled in the ChatGPT app. At startup, **Hooks need review** appears: check that they are the monitor's hooks and choose **Trust all and continue**, or review them in `/hooks`.

```bash
/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
```

When switching from the portable version to the installer, close the portable app and select **Repair** from **Integrations** in the installed app. This updates the monitor's hook registrations to the new path. Before uninstalling, you can select **Remove** for each connected service.

### Claude usage warning

If the red warning next to Claude stays after selecting **↻**, the monitor may still be showing the last saved usage. On Windows, check the Claude Code CLI login in PowerShell:

```powershell
claude auth status --text
```

If you're signed out, run `claude auth login` and sign in with your **Claude subscription account** in the browser. If the CLI directs you to `/login`, start `claude` and enter `/login` at its prompt. Select **↻** in the monitor after signing in. The warning clears when the monitor receives fresh quota data. [Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference)

## Session folders, previews, and status

- Sessions for each service are grouped by working folder. Select the chevron at the far right of a folder header to collapse or expand it. The header shows status counts only when collapsed. Independent sessions share the same depth. Claude, Codex, and Antigravity indent a sub-session beneath its recorded parent, even when pinned. Pinned independent sessions move to the top of their folder. Open a completed group to acknowledge individual rows.
- Starting a new request clears that session's previous completion preview. The row shows **Work started** until the first public progress message is available. On completion, it shows up to two lines from the start of the current reply, with an ellipsis if more text follows. The latest request can still appear when a final reply is unavailable.
- A **flashing green dot** means working, including automatic Codex permission checks. A **flashing pink dot** means your approval or response is needed. A **blue dot** marks an unacknowledged completion, and a **steady gray ring** means idle. Parent and subagent dots each reflect their own status.
- Select a completed row to acknowledge just that completion and bring the corresponding AI app forward if it is running. Other sessions keep their blue dots, and a new completion in the same session brings its blue dot back.
- A new completion from Claude, Codex, or Antigravity is acknowledged once its blue dot has stayed on screen for three seconds while that AI app is in front. A completion hidden in the tray, on another page, scrolled out of view, or filtered out by **Needs your input** does not count down, and starts its three seconds again when it is shown. Switch away sooner to keep the completion unread.
- When a session needs you, **Needs your input** appears at the top right with a count. Select it to see pending requests across all three services, then select **All sessions** to return.
- On Windows, press **✕** or **Esc** to hide the window in the system tray. Click the tray icon to reopen it.

## Options

Select the **Options** button in the toolbar. Theme, text size, and opacity change in the monitor as you try them. Select **Apply and save** to keep your changes, or **Cancel** or **Esc** to discard them. Changes in **Integrations** are saved right away.

### Display

| Setting | What it does |
| --- | --- |
| **Language** | Shows the monitor in English or Korean. |
| **Color theme** | Navy, Black, White, Warm Cream, or Slate Blue. |
| **Text size** | 80% to 150%, in steps of 10%. |
| **Window opacity** | 40% to 100%, in steps of 5%. |
| **Display mode** | Switch between the regular monitor window and **Pet mode**. **Pet management** appears when Pet mode is selected. |
| **Window layout** | Choose **Integrated window** or **Separate windows by AI**. Drag separate windows next to or below each other to attach them. Use **Detach window** in the toolbar to separate them again. The monitor restores the positions and attached layout when it restarts. |
| **Automatically adjust window height** | When on, the window grows or shrinks with the visible list until it reaches the bottom of the display's usable area, and you drag to adjust its width. When off, the window keeps its current height and you resize it in both directions. When the list is taller than the window, the toolbar stays in place and the list scrolls. |
| **Usage refresh interval (sec)** | How often Claude, Codex, and Antigravity usage refreshes, from 30 to 3600 seconds. The default is 60. |
| **Compact UI mode** | Combines all three services into one small window with thin usage bars, reset times, and session counts. Turning it off restores the previous window layout. |
| **Resume Codex after quota resets** | Off by default. Continues the same eligible conversation once after a confirmed reset, if it has not already been advanced manually. |
| **Resume Antigravity after quota resets** | Off by default. Applies to eligible Gemini conversations started in the Antigravity CLI. |
| **Remaining quota color and alert threshold** | Sets the percentage at or below which usage bars and values change color. It also sets the warning threshold when the remaining quota alert is enabled. Default is 20%. |
| **Start with Windows** | Starts the monitor when you sign in to Windows. Available only on Windows. |
| **Paginate session lists** | Splits each service's session list into pages. Set **Rows per page by service** for Claude, Antigravity, and GPT (6 by default). When off, each list shows all sessions in one scrollable list. **Needs your input** always lists waiting sessions from all three services without pages. |

### Visible sections

Choose what the monitor shows for each service: usage and the session list for Claude, Antigravity, and GPT (Codex). Turning off Antigravity usage stops its quota queries unless Antigravity automatic resume is enabled.

### Integrations

Shows the app version and the hook status of Codex, Claude, and Antigravity: **Not installed**, **Installed**, **Repair needed**, or **Check settings**. Use **Install**, **Repair**, and **Remove** for each service. See [Connect session monitoring](#connect-session-monitoring).

### Alerts

| Setting | What it does |
| --- | --- |
| **Play a sound when a task finishes** | Plays a sound when a top-level session finishes. Subagent completions are silent. |
| **Usage limit alerts** | Enable reset and remaining quota alerts separately. A confirmed change from a fresh reading triggers the alert once per quota window and uses the service's sound. Both are off by default. |
| **Codex · Claude · Antigravity** | Select **Browse** to choose a PCM WAV file for session completion, usage warning, or usage reset for each service, **Preview** to hear it, or **Default** to go back to the built-in sound. |

### Plugins

Enable sharing in this tab to make session counts and remaining usage available to local apps. See the [developer integration guide](docs/external-integrations.md) and [Stream Deck setup](docs/stream-deck.md).

## Settings and platform support

- On Windows, settings and session history are stored in the `data/` folder next to the executable or source files. Keep this folder when replacing the app with a new version.
- On a Mac, settings and session history are stored in your Library folder. See [Getting started on Mac](#getting-started-on-mac).
- See the [Korean README](README.ko.md) for the corresponding setup and usage instructions.

## License

The source code is licensed under the [Apache License 2.0](LICENSE).

- **Default alert sounds** were generated with AI for this project. This notice records their origin. The sounds are outside the source code license. [Sound files](assets/sounds)
- **Service icons** identify the monitored services. AI CLI Monitoring is an independent project. The icons and marks belong to their respective owners and are governed by each owner's brand guidelines. Separate permission to redistribute the bundled icon files has not been verified. [OpenAI](https://openai.com/brand/) · [Anthropic](https://www.anthropic.com/legal/trademark-guidelines) · [Google](https://about.google/brand-resource-center/guidance/)
