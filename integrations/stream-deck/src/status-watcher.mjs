// Read a small status file and follow atomic replacements with one directory watcher.
import { readFileSync, statSync, watch } from "node:fs";
import { dirname, relative, sep } from "node:path";
import { parseSnapshot } from "./status.mjs";

function nearestDirectory(file) {
  for (let directory = dirname(file); ; directory = dirname(directory)) {
    try {
      if (statSync(directory).isDirectory()) return directory;
    } catch {
      // The monitor may be creating parent directories at startup.
    }
    if (dirname(directory) === directory) return undefined;
  }
}

function readSnapshot(file) {
  if (!file) return undefined;
  try {
    const status = statSync(file);
    if (status.isFile() && status.size <= 16 * 1024) {
      return parseSnapshot(readFileSync(file, "utf8"));
    }
  } catch {
    // Treat missing and unavailable status data as offline.
  }
  return undefined;
}

export class StatusWatcher {
  #file;
  #directory;
  #watcher;
  #pending;
  #onSnapshot;

  constructor(onSnapshot) {
    this.#onSnapshot = onSnapshot;
  }

  refresh(file, rewatch = false) {
    if (file !== this.#file || rewatch) this.close();
    this.#file = file;
    const directory = file && nearestDirectory(file);
    if (directory !== this.#directory) {
      this.#watcher?.close();
      this.#watcher = undefined;
      this.#directory = undefined;
      if (directory) this.#watchDirectory(directory, file);
    }
    this.#onSnapshot(readSnapshot(file));
  }

  close() {
    clearTimeout(this.#pending);
    this.#pending = undefined;
    this.#watcher?.close();
    this.#watcher = undefined;
    this.#directory = undefined;
    this.#file = undefined;
  }

  #watchDirectory(directory, file) {
    const firstComponent = relative(directory, file).split(sep, 1)[0];
    const comparable = (name) => process.platform === "win32" ? name.toLowerCase() : name;
    const expected = comparable(firstComponent);
    try {
      const watcher = watch(directory, { persistent: false }, (_, name) => {
        if (this.#watcher !== watcher) return;
        if (!name || comparable(name) === expected) this.#scheduleRefresh();
      });
      this.#watcher = watcher;
      this.#directory = directory;
      watcher.on("error", () => {
        if (this.#watcher === watcher) this.#scheduleRefresh(true);
      });
    } catch {
      // Explicit lifecycle events also refresh status if watching is unavailable.
    }
  }

  #scheduleRefresh(rewatch = false) {
    clearTimeout(this.#pending);
    this.#pending = setTimeout(() => {
      this.#pending = undefined;
      this.refresh(this.#file, rewatch);
    }, 25);
  }
}
