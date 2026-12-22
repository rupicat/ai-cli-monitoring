// Verify path resolution, state presentation, and the launch argument boundary.
import assert from "node:assert/strict";
import { test } from "node:test";
import { openMonitorService, resolveMonitorPaths } from "../src/monitor-paths.mjs";
import { parseSnapshot, selectedCountFontSize, selectedIconOpacity, serviceDisplay, usageWindows } from "../src/status.mjs";

function snapshot(language = "ko") {
  return {
    version: 1,
    pid: 123,
    online: true,
    language,
    services: {
      claude: { waiting: 2, working: 1, unreadDone: 5 },
      codex: { waiting: 0, working: 1, unreadDone: 3 },
      antigravity: { waiting: 0, working: 0, unreadDone: 13 },
    },
  };
}

test("displays priority, counts and stopped processes", () => {
  const status = parseSnapshot(JSON.stringify(snapshot()), (pid) => pid === 123);
  assert.deepEqual(serviceDisplay(status, "claude"), {
    status: "waiting",
    counts: "2 · 1 · 5",
  });
  assert.equal(serviceDisplay(status, "codex").status, "working");
  assert.equal(serviceDisplay(status, "antigravity").status, "unreadDone");

  const english = snapshot("en");
  english.services.claude = { waiting: 0, working: 0, unreadDone: 0 };
  const idle = parseSnapshot(JSON.stringify(english), () => true);
  assert.deepEqual(serviceDisplay(idle, "claude"), { status: "idle", counts: "" });
  const stopped = parseSnapshot(JSON.stringify(english), () => false);
  assert.deepEqual(serviceDisplay(stopped, "claude"), { status: "offline", counts: "" });
  english.online = false;
  const offline = parseSnapshot(JSON.stringify(english), () => assert.fail("offline pid was checked"));
  assert.equal(offline.online, false);
});

test("defaults the icon opacity on existing keys and accepts the full slider range", () => {
  assert.equal(selectedIconOpacity({}), 45);
  assert.equal(selectedIconOpacity({ iconOpacity: "0" }), 45);
  assert.equal(selectedIconOpacity({ iconOpacity: 101 }), 45);
  assert.equal(selectedIconOpacity({ iconOpacity: 0 }), 0);
  assert.equal(selectedIconOpacity({ iconOpacity: 100 }), 100);
});

test("keeps a valid per-key number size and defaults for older or invalid settings", () => {
  assert.equal(selectedCountFontSize({}), 26);
  assert.equal(selectedCountFontSize({ countFontSize: 14 }), 14);
  assert.equal(selectedCountFontSize({ countFontSize: 32 }), 32);
  assert.equal(selectedCountFontSize({ countFontSize: 100 }), 26);
});

test("reads the two optional usage windows without confusing zero and unavailable data", () => {
  const score = snapshot();
  assert.deepEqual(usageWindows(score, "codex"), [null, null]);
  score.usage = { codex: { "5h": 0, "7d": 21 }, antigravity: { "5h": -1, "7d": 100 } };
  assert.deepEqual(usageWindows(score, "codex"), [0, 21]);
  assert.deepEqual(usageWindows(score, "antigravity"), [null, 100]);
  score.online = false;
  assert.deepEqual(usageWindows(score, "codex"), [null, null]);
});

test("rejects incompatible and malformed status files", () => {
  assert.equal(parseSnapshot("[]"), undefined);
  assert.equal(parseSnapshot("{"), undefined);
  assert.equal(parseSnapshot(JSON.stringify({ ...snapshot(), version: 2 })), undefined);
  const invalid = snapshot();
  invalid.services.codex.working = -1;
  assert.equal(parseSnapshot(JSON.stringify(invalid)), undefined);
});

test("resolves monitor paths for Windows and macOS", () => {
  const windows = { platform: "win32", home: "C:/Users/Tester", localAppData: "C:/Users/Tester/AppData/Local" };
  assert.deepEqual(resolveMonitorPaths({}, windows), {
    executable: "C:\\Users\\Tester\\AppData\\Local\\Programs\\AI CLI Monitoring\\AI CLI 모니터.exe",
    snapshot: "C:\\Users\\Tester\\AppData\\Local\\Programs\\AI CLI Monitoring\\data\\integrations\\status-v1.json",
  });
  assert.deepEqual(resolveMonitorPaths({ monitorPath: "C:/Apps/AI CLI 모니터.exe" }, windows), {
    executable: "C:\\Apps\\AI CLI 모니터.exe",
    snapshot: "C:\\Apps\\data\\integrations\\status-v1.json",
  });
  const mac = { platform: "darwin", home: "/Users/Tester", fileExists: (file) => file.startsWith("/Applications/") };
  assert.deepEqual(resolveMonitorPaths({}, mac), {
    executable: "/Applications/AI CLI Monitor.app/Contents/MacOS/AI CLI Monitor",
    snapshot: "/Users/Tester/Library/Application Support/AI CLI Monitor/data/integrations/status-v1.json",
  });
  assert.deepEqual(resolveMonitorPaths({ monitorPath: "~/Downloads/AI CLI Monitor.app", statusPath: "/tmp/status-v1.json" }, mac), {
    executable: "/Users/Tester/Downloads/AI CLI Monitor.app/Contents/MacOS/AI CLI Monitor",
    snapshot: "/tmp/status-v1.json",
  });
  assert.equal(resolveMonitorPaths({ monitorPath: "C:/Windows/System32/cmd.exe" }, windows).executable, undefined);
  assert.equal(resolveMonitorPaths({ monitorPath: "AI CLI Monitor.app" }, mac).executable, undefined);
});

test("opens only an allowed service with fixed arguments and alerts on failure", () => {
  let calls = 0;
  let failures = 0;
  const handleFailure = () => { failures += 1; };
  const execute = (path, args, options, complete) => {
    calls += 1;
    assert.equal(path, "C:/Apps/AI CLI 모니터.exe");
    assert.deepEqual(args, ["--open-service", "codex"]);
    assert.deepEqual(options, { windowsHide: true });
    complete(new Error("service unavailable"));
  };
  openMonitorService("C:/Apps/AI CLI 모니터.exe", "codex", handleFailure, execute);
  openMonitorService("C:/Apps/AI CLI 모니터.exe", "--other", handleFailure, execute);
  openMonitorService(undefined, "claude", handleFailure, execute);
  assert.equal(calls, 1);
  assert.equal(failures, 3);
});
