// Exercise the bundled plugin with Stream Deck's documented messages on loopback.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { copyFile, mkdtemp, readFile, rename, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { runInNewContext } from "node:vm";
import { WebSocketServer } from "ws";
test("the service selector saves the selected key through the registered inspector", async () => {
  const script = await readFile("com.rupicat.ai-cli-monitor.sdPlugin/ui/service-status.js", "utf8");
  const action = "com.rupicat.ai-cli-monitor.service-status";

  function connect(inspectorId, keyId, provider, actionType = action) {
    const messages = [];
    const handlers = {};
    const select = { options: [{}, {}, {}], addEventListener(event, listener) { handlers["provider:" + event] = listener; } };
    const opacity = { value: "45", addEventListener(event, listener) { handlers["opacity:" + event] = listener; } };
    const display = {};
    const countSize = { value: "26", min: "14", max: "32",
      addEventListener(event, listener) { handlers["count-size:" + event] = listener; } };
    const countSizeDisplay = {};
    const resetMode = { disabled: true, addEventListener(event, listener) { handlers["reset-mode:" + event] = listener; } };
    const resetSeconds = { disabled: true, addEventListener(event, listener) { handlers["reset-seconds:" + event] = listener; } };
    const resetModeField = { hidden: true };
    const resetSecondsField = { hidden: true };
    const other = { addEventListener() {} };
    const window = {};
    const fields = {
      "#provider": select, "#opacity": opacity, "#opacity-value": display,
      "#count-size": countSize, "#count-size-value": countSizeDisplay,
      "#reset-mode": resetMode, "#reset-mode-field": resetModeField,
      "#reset-seconds": resetSeconds, "#reset-seconds-field": resetSecondsField,
    };
    const document = { querySelector: (id) => fields[id] ?? other };
    class WebSocket {
      send(raw) { messages.push(JSON.parse(raw)); }
      addEventListener(event, listener) { handlers[event] = listener; }
    }
    runInNewContext(script, { window, document, WebSocket });
    window.connectElgatoStreamDeckSocket(1, inspectorId, "registerPropertyInspector",
      JSON.stringify({ application: { language: "en" } }),
      JSON.stringify({ action: actionType, context: keyId, payload: { settings: { provider, existing: true } } }));
    handlers.open();
    return { select, opacity, display, countSize, countSizeDisplay, resetMode, resetSeconds,
      resetModeField, resetSecondsField, handlers, messages };
  }

  const first = connect("inspector-one", "key-one", "claude");
  const second = connect("inspector-two", "key-two", "claude");
  first.select.value = "codex";
  first.handlers["provider:change"]();
  assert.equal(first.display.textContent, "45%");
  first.opacity.value = "75";
  first.handlers["opacity:input"]();
  assert.equal(first.display.textContent, "75%");
  assert.equal(first.messages.at(-1).payload.iconOpacity, 45);
  first.handlers["opacity:change"]();
  assert.equal(first.countSizeDisplay.textContent, "26 px");
  first.countSize.value = "32";
  first.handlers["count-size:input"]();
  assert.equal(first.countSizeDisplay.textContent, "32 px");
  first.handlers["count-size:change"]();
  second.select.value = "antigravity";
  second.handlers["provider:change"]();
  assert.deepEqual(first.messages.at(-1), {
    event: "setSettings", action, context: "inspector-one",
    payload: { provider: "codex", iconOpacity: 75, countFontSize: 32, existing: true },
  });
  assert.deepEqual(second.messages.at(-1), {
    event: "setSettings", action, context: "inspector-two",
    payload: { provider: "antigravity", iconOpacity: 45, countFontSize: 26, existing: true },
  });
  const usageAction = "com.rupicat.ai-cli-monitor.service-usage";
  const usage = connect("usage-inspector", "usage-key", "codex", usageAction);
  assert.deepEqual(usage.select.options.map((option) => option.textContent), [undefined, "GPT", "Antigravity · Gemini"]);
  usage.select.value = "antigravity";
  usage.handlers["provider:change"]();
  assert.deepEqual(usage.messages.at(-1), {
    event: "setSettings", action: usageAction, context: "usage-inspector",
    payload: { provider: "antigravity", existing: true, resetMode: "timed", resetSeconds: 10 },
  });
  assert.equal(first.resetModeField.hidden, true);
  assert.equal(usage.resetModeField.hidden, false);
  assert.equal(usage.resetSecondsField.hidden, false);
  usage.resetSeconds.value = "18";
  usage.handlers["reset-seconds:change"]();
  usage.resetMode.value = "press";
  usage.handlers["reset-mode:change"]();
  assert.equal(usage.resetSecondsField.hidden, true);
  assert.equal(usage.resetSeconds.disabled, true);
  assert.deepEqual(usage.messages.at(-1).payload, {
    provider: "antigravity", existing: true, resetMode: "press", resetSeconds: 18,
  });
  usage.resetMode.value = "timed";
  usage.handlers["reset-mode:change"]();
  assert.equal(usage.resetSeconds.disabled, false);
  usage.resetSeconds.value = "301";
  usage.handlers["reset-seconds:change"]();
  assert.equal(usage.messages.at(-1).payload.resetSeconds, 18);
});

test("applies global settings and updates independent keys in the compiled plugin", { timeout: 12000 }, async () => {
  const directory = await mkdtemp(join(tmpdir(), "monitor-mock-deck-"));
  const statusPath = join(directory, "status-v1.json");
  const monitorPath = join(directory, process.platform === "win32" ? "AI CLI 모니터.exe" : "AI CLI Monitor.app");
  const plugin = resolve("com.rupicat.ai-cli-monitor.sdPlugin");
  const server = new WebSocketServer({ host: "127.0.0.1", port: 0 });
  const messages = [];
  let child;
  let socket;
  let diagnostics = "";
  async function background(asset, color, counts, opacity = 0.45, pulse, countFontSize) {
    const icon = (await readFile(join("assets", asset))).toString("base64");
    return (image) => {
      const prefix = "data:image/svg+xml;base64,";
      if (!image?.startsWith(prefix)) return false;
      const svg = Buffer.from(image.slice(prefix.length), "base64").toString("utf8");
      const fills = [...svg.matchAll(/<rect width="144" height="144" rx="14" fill="([^"]+)"/g)].map((match) => match[1]);
      const band = '<path d="M0 16V14a14 14 0 0 1 14-14h116a14 14 0 0 1 14 14v2Z" fill="' + color + '"/>';
      const hasBand = color !== "#7c808a";
      const glyphColors = [...svg.matchAll(/<path [^>]+ transform="translate[^"]+" stroke="([^"]+)"/g)]
        .map((match) => match[1]);
      const expectedColors = counts ? counts.split(" · ").flatMap((number, index) =>
        Array(number.length).fill(["#fa80b5", "#62d7a0", "#70adff"][index])) : [];
      return fills.length === 1 && fills[0] === "#000000" && svg.includes('stroke="' + color + '"')
        && svg.includes(band) === hasBand
        && glyphColors.join() === expectedColors.join()
        && svg.includes("data:image/png;base64," + icon)
        && svg.includes('opacity="' + opacity + '"')
        && (pulse === undefined || svg.includes('<g opacity="' + pulse + '">'))
        && (countFontSize === undefined || svg.includes("scale(" + countFontSize / 14 + ")"))
        && (counts ? svg.includes('aria-label="' + counts + '"')
          : !svg.includes("aria-label=") && !svg.includes('fill-opacity="0.72"'));
    };
  }
  function usageImage(expected, highlightedRows = []) {
    return (image) => {
      if (!image?.startsWith("data:image/svg+xml;base64,")) return false;
      const svg = Buffer.from(image.split(",")[1], "base64").toString("utf8");
      const rows = [...svg.matchAll(/<g aria-label="([^"]+)"[^>]*stroke="([^"]+)"/g)]
        .map(([, label, color]) => [label, color]);
      const highlights = [...svg.matchAll(/data-usage-highlight="([^"]+)"/g)].map(([, row]) => row);
      return JSON.stringify(rows) === JSON.stringify(expected)
        && JSON.stringify(highlights) === JSON.stringify(highlightedRows);
    };
  }
  async function replaceSnapshot(online, waiting, weekly = 72, fiveHour = 20, resets = [0, 0]) {
    const services = {
      claude: { waiting, working: 2, unreadDone: 3 },
      codex: { waiting: 0, working: 0, unreadDone: 4 },
      antigravity: { waiting: 0, working: 0, unreadDone: 0 },
    };
    const temp = join(directory, "writing.json");
    const usage = {
      claude: { "5h": 82, "7d": 21 },
      codex: { "5h": fiveHour, "7d": weekly },
      antigravity: { "5h": null, "7d": 0 },
    };
    const usageResets = { codex: { "5h": resets[0], "7d": resets[1] } };
    await writeFile(temp, JSON.stringify({ version: 1, language: "ko", pid: process.pid, online, services, usage, usageResets }));
    await rename(temp, statusPath);
  }
  const usageAction = "com.rupicat.ai-cli-monitor.service-usage";
  function actionEvent(event, context, provider, iconOpacity, countFontSize,
                       action = "com.rupicat.ai-cli-monitor.service-status", customSettings = {}) {
    socket.send(JSON.stringify({
      event, context, action, device: "device-one",
      payload: { controller: "Keypad", isInMultiAction: false, coordinates: { row: 0, column: 0 }, settings: { provider, iconOpacity, countFontSize, ...customSettings } },
    }));
  }
  async function expectMessage(event, context, payload = {}, from = 0) {
    for (let tries = 0; tries < 100; tries += 1) {
      const match = messages.slice(from).find((message) =>
        message.event === event && message.context === context &&
        Object.entries(payload).every(([key, value]) =>
          typeof value === "function" ? value(message.payload?.[key]) : message.payload?.[key] === value));
      if (match) return match;
      await delay(15);
    }
    assert.fail(`Missing command ${event} ${context} ${JSON.stringify(payload)}. ${diagnostics}`);
  }
  try {
    await once(server, "listening", { signal: AbortSignal.timeout(2000) });
    const connection = once(server, "connection", { signal: AbortSignal.timeout(2000) });
    await copyFile(join(plugin, "manifest.json"), join(directory, "manifest.json"));
    await replaceSnapshot(true, 2);
    const info = {
      application: { language: "en", version: "7.6.1" },
      devices: [{ id: "device-one", name: "Test Deck", type: 0, size: { columns: 5, rows: 3 } }],
    };
    child = spawn(process.execPath, [
      join(plugin, "bin", "plugin.mjs"),
      "-port", String(server.address().port),
      "-pluginUUID", "plugin-context",
      "-registerEvent", "registerPlugin",
      "-info", JSON.stringify(info),
    ], { cwd: directory, stdio: ["ignore", "pipe", "pipe"] });
    child.stdout.on("data", (data) => { diagnostics += data; });
    child.stderr.on("data", (data) => { diagnostics += data; });
    [socket] = await connection;
    socket.on("message", (raw) => messages.push(JSON.parse(raw)));
    const request = await expectMessage("getGlobalSettings", "plugin-context");
    assert.equal(messages[0]?.event, "registerPlugin");
    socket.send(JSON.stringify({ event: "didReceiveGlobalSettings", id: request.id, payload: { settings: {} } }));
    actionEvent("willAppear", "claude-key", "claude");
    actionEvent("willAppear", "codex-key", "codex");
    actionEvent("willAppear", "usage-key", "codex", undefined, undefined, usageAction);
    socket.send(JSON.stringify({ event: "didReceiveGlobalSettings", payload: { settings: { monitorPath, statusPath } } }));
    await expectMessage("setImage", "claude-key", { image: await background("claude.png", "#fa80b5", "2 · 2 · 3", 0.45, 1) });
    await expectMessage("setImage", "claude-key", { image: await background("claude.png", "#fa80b5", "2 · 2 · 3", 0.45, 0.25) });
    await expectMessage("setImage", "codex-key", { image: await background("codex.png", "#70adff", "0 · 0 · 4") });
    actionEvent("didReceiveSettings", "codex-key", "codex", 75);
    await expectMessage("setImage", "codex-key", { image: await background("codex.png", "#70adff", "0 · 0 · 4", 0.75) });
    actionEvent("didReceiveSettings", "codex-key", "codex", 75, 32);
    await expectMessage("setImage", "codex-key", { image: await background("codex.png", "#70adff", "0 · 0 · 4", 0.75, undefined, 32) });
    await expectMessage("setTitle", "claude-key", { title: "" });
    await expectMessage("setTitle", "codex-key", { title: "" });
    await expectMessage("setImage", "usage-key", {
      image: usageImage([["5h", "#b5bfce"], ["20%", "#fa80b5"], ["7d", "#b5bfce"], ["72%", "#ffffff"]]),
    });
    actionEvent("didReceiveSettings", "usage-key", "antigravity", undefined, undefined, usageAction);
    await expectMessage("setImage", "usage-key", {
      image: usageImage([["5h", "#b5bfce"], ["—", "#858d9b"], ["7d", "#b5bfce"], ["0%", "#fa80b5"]]),
    });
    actionEvent("didReceiveSettings", "usage-key", "claude", undefined, undefined, usageAction);
    await expectMessage("setImage", "usage-key", {
      image: usageImage([["5h", "#b5bfce"], ["82%", "#ffffff"], ["7d", "#b5bfce"], ["21%", "#ffffff"]]),
    });
    await replaceSnapshot(true, 3);
    await expectMessage("setImage", "claude-key", { image: await background("claude.png", "#fa80b5", "3 · 2 · 3") });
    actionEvent("didReceiveSettings", "codex-key", "antigravity");
    await expectMessage("setImage", "codex-key", { image: await background("antigravity.png", "#7c808a", "") });
    await replaceSnapshot(true, 0);
    await expectMessage("setImage", "claude-key", { image: await background("claude.png", "#62d7a0", "0 · 2 · 3", 0.45, 1) });
    await expectMessage("setImage", "claude-key", { image: await background("claude.png", "#62d7a0", "0 · 2 · 3", 0.45, 0.25) });
    await replaceSnapshot(false, 0);
    await expectMessage("setImage", "claude-key", { image: await background("claude.png", "#555c68", "") });
    await expectMessage("setImage", "codex-key", { image: await background("antigravity.png", "#555c68", "") });
    await expectMessage("setImage", "usage-key", {
      image: usageImage([["5h", "#b5bfce"], ["—", "#858d9b"], ["7d", "#b5bfce"], ["—", "#858d9b"]]),
    });
    const stopped = messages.length;
    await delay(240);
    assert.equal(messages.length, stopped);
    actionEvent("didReceiveSettings", "codex-key", "codex");
    await expectMessage("setImage", "codex-key", { image: await background("codex.png", "#555c68", "") });
    actionEvent("keyDown", "claude-key", "claude");
    await expectMessage("showAlert", "claude-key");
    actionEvent("willDisappear", "claude-key", "claude");
    actionEvent("willDisappear", "codex-key", "antigravity");
    actionEvent("didReceiveSettings", "usage-key", "codex", undefined, undefined, usageAction);
    await replaceSnapshot(true, 44, 99);
    await expectMessage("setImage", "usage-key", {
      image: usageImage([["5h", "#b5bfce"], ["20%", "#fa80b5"], ["7d", "#b5bfce"], ["99%", "#ffffff"]]),
    });
    const startConsumption = messages.length;
    await replaceSnapshot(true, 44, 99, 19);
    const fiveHourChanged = [["5h", "#b5bfce"], ["19%", "#fa80b5"], ["7d", "#b5bfce"], ["99%", "#ffffff"]];
    await expectMessage("setImage", "usage-key", { image: usageImage(fiveHourChanged) });

    await replaceSnapshot(true, 45, 99, 100);
    const fiveHourFull = [["5h", "#b5bfce"], ["100%", "#ffffff"], ["7d", "#b5bfce"], ["99%", "#ffffff"]];
    await expectMessage("setImage", "usage-key", { image: usageImage(fiveHourFull) });
    for (const message of messages.slice(startConsumption).filter((m) => m.context === "usage-key")) {
      const svg = Buffer.from(message.payload.image.split(",")[1], "base64").toString("utf8");
      assert.doesNotMatch(svg, /data-usage-highlight/);
    }

    actionEvent("didReceiveSettings", "usage-key", "codex", undefined, undefined, usageAction,
      { resetMode: "timed", resetSeconds: 1 });
    actionEvent("willAppear", "press-key", "codex", undefined, undefined, usageAction,
      { resetMode: "press", resetSeconds: 1 });
    await expectMessage("setImage", "press-key", { image: usageImage(fiveHourFull) });
    await replaceSnapshot(true, 45, 99, 100, [1, 0]);
    const firstFrame = await expectMessage("setImage", "usage-key", { image: usageImage(fiveHourFull, ["5h"]) });
    await expectMessage("setImage", "press-key", { image: usageImage(fiveHourFull, ["5h"]) });
    await delay(1150);
    const timedFrames = messages.slice(messages.indexOf(firstFrame))
      .filter((message) => message.event === "setImage" && message.context === "usage-key");
    assert.ok(timedFrames.length >= 5, "the timed alert blinks more than once");
    assert.ok(usageImage(fiveHourFull)(timedFrames.at(-1).payload.image), "the timed alert returns to steady");
    await expectMessage("setImage", "press-key", { image: usageImage(fiveHourFull, ["5h"]) }, messages.length);
    assert.equal(messages.filter((message) => message.event === "setImage" && message.context === "usage-key").at(-1),
      timedFrames.at(-1), "the timed alert stays steady");

    const acknowledgeFrom = messages.length;
    actionEvent("keyDown", "press-key", "codex", undefined, undefined, usageAction);
    await expectMessage("setImage", "press-key", { image: usageImage(fiveHourFull) }, acknowledgeFrom);
    const settled = messages.length;
    await delay(350);
    assert.equal(messages.slice(settled).some((message) => message.context === "press-key"), false);

    await replaceSnapshot(true, 44, 100, 100, [1, 1]);
    const weeklyFull = [["5h", "#b5bfce"], ["100%", "#ffffff"], ["7d", "#b5bfce"], ["100%", "#ffffff"]];
    await expectMessage("setImage", "usage-key", { image: usageImage(weeklyFull, ["7d"]) });
    await expectMessage("setImage", "press-key", { image: usageImage(weeklyFull, ["7d"]) });
    actionEvent("willDisappear", "press-key", "codex", undefined, undefined, usageAction);
    actionEvent("willDisappear", "usage-key", "codex", undefined, undefined, usageAction);
    await delay(75);
    const afterHide = messages.length;
    await replaceSnapshot(true, 44);
    await delay(500);
    assert.equal(messages.length, afterHide);
  } finally {
    socket?.terminate();
    server.close();
    if (child?.exitCode === null) {
      const exit = once(child, "exit", { signal: AbortSignal.timeout(2000) });
      child.kill();
      await exit;
    }
    await rm(directory, { recursive: true, force: true });
  }
});
