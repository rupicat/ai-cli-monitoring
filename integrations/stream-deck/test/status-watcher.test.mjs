// Exercise the real filesystem watcher against monitor startup and atomic replacement.
import assert from "node:assert/strict";
import { mkdir, mkdtemp, rename, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { StatusWatcher } from "../src/status-watcher.mjs";

test("detects files created after startup, atomic replacements, and offline snapshots", { timeout: 5000 }, async () => {
  const root = await mkdtemp(join(tmpdir(), "stream-deck-status-test-"));
  const directory = join(root, "data", "integrations");
  const file = join(directory, "status-v1.json");
  const changes = [];
  const watcher = new StatusWatcher((status) => changes.push(status));
  try {
    const replace = async (waiting, online) => {
      const temp = join(directory, "temporary.json");
      const counts = { waiting, working: 0, unreadDone: 0 };
      const services = { claude: counts, codex: counts, antigravity: counts };
      await writeFile(temp, JSON.stringify({ version: 1, language: "ko", pid: process.pid, online, services }));
      await rename(temp, file);
    };
    const expectChange = async (condition) => {
      for (let tries = 0; tries < 100; tries += 1) {
        if (condition(changes.at(-1))) return;
        await delay(20);
      }
      assert.fail("watcher did not publish the expected status");
    };
    watcher.refresh(file);
    assert.deepEqual(changes, [undefined]);
    await mkdir(directory, { recursive: true });
    await replace(1, true);
    await expectChange((status) => status?.online && status.services.claude.waiting === 1);
    await replace(2, true);
    await expectChange((status) => status?.online && status.services.claude.waiting === 2);
    await replace(0, false);
    await expectChange((status) => status?.online === false);
    await rm(file);
    await expectChange((status) => status === undefined);
    await replace(9, true);
    await expectChange((status) => status?.online && status.services.claude.waiting === 9);
    watcher.refresh(undefined);
    assert.equal(changes.at(-1), undefined);
  } finally {
    watcher.close();
    await rm(root, { recursive: true, force: true });
  }
});
