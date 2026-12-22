// Display quota windows for the service selected on each usage key.
import { SingletonAction } from "@elgato/streamdeck";
import { selectedProvider, usageResetCounters, usageWindows } from "./status.mjs";
import { usageKeyImage } from "./usage_key.mjs";

const highlightFrames = [1, 0.62, 0.3, 0, 0];
const highlightFrameMs = 150;

function resetDuration(settings) {
  if (settings?.resetMode === "press") return Infinity;
  const seconds = settings?.resetSeconds;
  return 1000 * (Number.isInteger(seconds) && seconds >= 1 && seconds <= 300 ? seconds : 10);
}

export class ServiceUsageAction extends SingletonAction {
  manifestId = "com.rupicat.ai-cli-monitor.service-usage";
  #keys = new Map();
  #feed;

  constructor(feed) {
    super();
    this.#feed = feed;
  }

  onWillAppear({ action, payload }) {
    clearTimeout(this.#keys.get(action.id)?.highlightTimer);
    const key = {
      action, provider: selectedProvider(payload.settings), duration: resetDuration(payload.settings),
      started: [null, null],
    };
    this.#keys.set(action.id, key);
    void action.setTitle("").catch(() => {});
    this.#feed.subscribe(action.id, (snapshot) => this.#render(key, snapshot));
  }

  onWillDisappear({ action }) {
    clearTimeout(this.#keys.get(action.id)?.highlightTimer);
    this.#keys.delete(action.id);
    this.#feed.unsubscribe(action.id);
  }

  onKeyDown({ action }) {
    const key = this.#keys.get(action.id);
    if (!key?.started.some((time) => time !== null)) return;
    key.started = [null, null];
    this.#paint(key);
  }

  onDidReceiveSettings({ action, payload }) {
    const key = this.#keys.get(action.id);
    if (!key) return;
    const provider = selectedProvider(payload.settings);
    const duration = resetDuration(payload.settings);
    const durationChanged = key.duration !== duration;
    key.duration = duration;
    if (key.provider !== provider) {
      key.provider = provider;
      key.usage = undefined;
      key.resetCounters = undefined;
      key.started = [null, null];
      this.#render(key, this.#feed.snapshot);
    } else if (durationChanged && key.started.some((time) => time !== null)) {
      this.#paint(key);
    }
  }

  #render(key, snapshot) {
    const usage = usageWindows(snapshot, key.provider);
    const pid = snapshot?.online ? snapshot.pid : undefined;
    const previousCounters = pid === key.pid ? key.resetCounters : undefined;
    const counters = usageResetCounters(snapshot, key.provider);
    const resetRows = counters.map((count, index) =>
      previousCounters?.[index] != null && count !== null && count > previousCounters[index] && usage[index] !== null);
    const shouldHighlight = resetRows.some(Boolean);
    const sameValues = key.usage && usage.every((value, index) => value === key.usage[index]);
    const sameMonitor = pid === key.pid;
    key.pid = pid;
    key.resetCounters = counters;
    if (sameValues && sameMonitor && !shouldHighlight) return;
    const now = performance.now();
    key.started = resetRows.map((reset, index) => {
      if (reset) return now;
      return sameMonitor && usage[index] !== null ? key.started[index] : null;
    });
    key.usage = usage;
    this.#paint(key);
  }

  #paint(key) {
    clearTimeout(key.highlightTimer);
    const now = performance.now();
    let nextFrame = Infinity;
    const opacity = key.started.map((start, index) => {
      if (start === null) return 0;
      const elapsed = now - start;
      const remaining = key.duration - elapsed;
      if (remaining <= 0) {
        key.started[index] = null;
        return 0;
      }
      nextFrame = Math.min(nextFrame, remaining, highlightFrameMs - elapsed % highlightFrameMs);
      return highlightFrames[Math.floor(elapsed / highlightFrameMs) % highlightFrames.length];
    });
    const appearance = [key.provider, ...key.usage, ...opacity].join(":");
    if (key.appearance !== appearance) {
      key.appearance = appearance;
      void key.action.setImage(usageKeyImage(key.provider, ...key.usage, opacity)).catch(() => {});
    }
    key.highlightTimer = Number.isFinite(nextFrame)
      ? setTimeout(() => this.#paint(key), Math.ceil(nextFrame))
      : undefined;
  }
}
