// Route Stream Deck action and lifecycle events to the shared monitor status watcher.
import streamDeck, { SingletonAction } from "@elgato/streamdeck";
import { keyBackground } from "./key_background.mjs";
import { openMonitorService } from "./monitor-paths.mjs";
import { selectedCountFontSize, selectedIconOpacity, selectedProvider, serviceDisplay } from "./status.mjs";
import { StatusFeed } from "./status_feed.mjs";
import { ServiceUsageAction } from "./usage_action.mjs";

const feed = new StatusFeed();

const FADE_FRAME_MS = 180;
const STATUS_FADE = {
  working: [1, 0.89, 0.63, 0.36, 0.25, 0.36, 0.63, 0.89],
  waiting: [1, 0.72, 0.25, 0.42, 0.84],
};

class ServiceStatusAction extends SingletonAction {
  manifestId = "com.rupicat.ai-cli-monitor.service-status";
  #keys = new Map();
  #fadeTimer;

  onWillAppear(event) {
    const action = event.action;
    const settings = event.payload.settings;
    void action.setTitle("").catch(() => {});
    const key = {
      action, provider: selectedProvider(settings), opacity: selectedIconOpacity(settings),
      countFontSize: selectedCountFontSize(settings),
    };
    this.#keys.set(action.id, key);
    feed.subscribe(action.id, (snapshot) => this.#render(key, snapshot));
  }

  onWillDisappear(event) {
    this.#keys.delete(event.action.id);
    feed.unsubscribe(event.action.id);
    this.#syncFade();
  }

  onDidReceiveSettings(event) {
    const key = this.#keys.get(event.action.id);
    if (!key) return;
    key.provider = selectedProvider(event.payload.settings);
    key.opacity = selectedIconOpacity(event.payload.settings);
    key.countFontSize = selectedCountFontSize(event.payload.settings);
    this.#render(key, feed.snapshot);
  }

  onKeyDown(event) {
    feed.refresh();
    const provider = selectedProvider(event.payload.settings);
    openMonitorService(feed.executable, provider, () => {
      if (this.#keys.has(event.action.id)) void event.action.showAlert().catch(() => {});
    });
  }

  #render(key, snapshot) {
    const { status, counts } = serviceDisplay(snapshot, key.provider);
    const appearance = [key.provider, status, key.opacity, key.countFontSize, counts].join(":");
    if (appearance !== key.appearance) {
      key.appearance = appearance;
      if (key.status !== status) key.fadeFrame = 0;
      key.status = status;
      key.counts = counts;
      key.images = new Map();
      this.#showImage(key);
      this.#syncFade();
    }
  }

  #showImage(key) {
    const pulse = STATUS_FADE[key.status]?.[key.fadeFrame] ?? 1;
    if (!key.images.has(pulse)) {
      key.images.set(pulse, keyBackground(key.provider, key.status, key.opacity, key.counts, key.countFontSize, pulse));
    }
    void key.action.setImage(key.images.get(pulse)).catch(() => {});
  }

  #syncFade() {
    const hasPulsingKey = Array.from(this.#keys.values()).some((key) => STATUS_FADE[key.status]);
    if (hasPulsingKey && !this.#fadeTimer) {
      this.#fadeTimer = setInterval(() => {
        for (const key of this.#keys.values()) {
          const frames = STATUS_FADE[key.status];
          if (frames) {
            key.fadeFrame = (key.fadeFrame + 1) % frames.length;
            this.#showImage(key);
          }
        }
      }, FADE_FRAME_MS);
      this.#fadeTimer.unref();
    } else if (!hasPulsingKey && this.#fadeTimer) {
      clearInterval(this.#fadeTimer);
      this.#fadeTimer = undefined;
    }
  }
}

streamDeck.actions.registerAction(new ServiceStatusAction());
streamDeck.actions.registerAction(new ServiceUsageAction(feed));
streamDeck.settings.onDidReceiveGlobalSettings((event) => feed.configure(event.settings));
streamDeck.system.onApplicationDidLaunch(() => feed.refresh());
streamDeck.system.onApplicationDidTerminate(() => feed.refresh());
streamDeck.system.onSystemDidWakeUp(() => feed.refresh(true));
await streamDeck.connect();
feed.configure(await streamDeck.settings.getGlobalSettings());
