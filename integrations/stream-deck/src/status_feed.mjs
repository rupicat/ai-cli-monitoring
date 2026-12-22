// Share one snapshot reader and file watcher between the two Stream Deck actions.
import { resolveMonitorPaths } from "./monitor-paths.mjs";
import { StatusWatcher } from "./status-watcher.mjs";

export class StatusFeed {
  snapshot;
  #settings = {};
  #keys = new Map();
  #watcher = new StatusWatcher((snapshot) => {
    this.snapshot = snapshot;
    for (const show of this.#keys.values()) show(snapshot);
  });

  get executable() {
    return resolveMonitorPaths(this.#settings).executable;
  }

  configure(settings) {
    if (settings.monitorPath === this.#settings.monitorPath && settings.statusPath === this.#settings.statusPath) return;
    this.#settings = settings;
    this.refresh();
  }

  refresh(rewatch = false) {
    if (this.#keys.size) this.#watcher.refresh(resolveMonitorPaths(this.#settings).snapshot, rewatch);
  }

  subscribe(id, show) {
    this.#keys.set(id, show);
    if (this.#keys.size === 1) this.refresh();
    else show(this.snapshot);
  }

  unsubscribe(id) {
    this.#keys.delete(id);
    if (!this.#keys.size) this.#watcher.close();
  }
}
