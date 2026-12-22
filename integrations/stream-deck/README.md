# AI CLI Monitor for Stream Deck

Requires Elgato Stream Deck 6.7 or newer and an AI CLI Monitor build that writes the v1 status file.

1. In AI CLI Monitor, enable **Options → Plugins → Share sessions and usage with external apps** and save.
2. Open `com.rupicat.ai-cli-monitor.streamDeckPlugin` to install the action.
3. Drag **AI CLI Monitor → Service Status** to a free key. Select Claude, Codex, or Antigravity in the key settings. Add the action to more keys to see the other services.
4. If you use a portable Windows build, enter the full path to `AI CLI 모니터.exe` in **Monitor executable or macOS app** and save. For example, `C:\Apps\AI CLI Monitor\AI CLI 모니터.exe`. On macOS, enter the path to `AI CLI Monitor.app` to use a bundle outside the default Applications folders.

Add **AI CLI Monitor → Usage** to a separate key and choose Claude, GPT, or Antigravity (Gemini). It shows remaining 5-hour and weekly quotas. Percentages at or below 20% are pink. A dash marks an unavailable quota. When the monitor confirms a quota reset, that row blinks for 10 seconds by default. Set a duration from 1 to 300 seconds or choose **Blink until the key is pressed** in the Usage key settings. Pressing the key clears any active reset alert on that key.

On Windows, the default executable path is `%LOCALAPPDATA%\Programs\AI CLI Monitoring\AI CLI 모니터.exe`. The status file is `data\integrations\status-v1.json` beside the executable. On macOS, the plugin looks in `~/Applications` and `/Applications`. The status file is `~/Library/Application Support/AI CLI Monitor/data/integrations/status-v1.json`. Use **Status file override** only if the status file is elsewhere. These paths are shared by all keys.

The key shows the service icon, a bottom count panel, and its highest-priority state by color: waiting in pink, working in green, unread completion in blue, and idle in gray. The top band is hidden when idle. Counts are ordered waiting, working, unread completion. An offline key can still open the service by running the configured monitor executable with `--open-service`.

The plugin watches the local status file only while keys are visible. A missing or invalid status file, or a snapshot for a stopped monitor process, shows Offline. A crash is detected when Stream Deck reports the monitor exiting or the plugin next checks the status, such as on wake or key press.

See the [external integration guide](../../docs/external-integrations.md) for the v1 snapshot schema, reset counters, and the local app launch command.

## Build

Use Node.js 20.5.1 or newer and run the following from this directory.

```sh
npm ci
npm test
npm run pack
```

The installer is written to `dist/com.rupicat.ai-cli-monitor.streamDeckPlugin`. Elgato's CLI validates the manifest before creating the package.
