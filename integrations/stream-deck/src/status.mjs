// Validate monitor status snapshots and derive the display for a service key.
export const PROVIDERS = ["claude", "codex", "antigravity"];
const countFields = ["waiting", "working", "unreadDone"];

export function selectedProvider(settings) {
  return PROVIDERS.includes(settings?.provider) ? settings.provider : PROVIDERS[0];
}

export function selectedIconOpacity(settings) {
  const opacity = settings?.iconOpacity;
  return Number.isInteger(opacity) && opacity >= 0 && opacity <= 100 ? opacity : 45;
}

export function selectedCountFontSize(settings) {
  const size = settings?.countFontSize;
  return Number.isInteger(size) && size >= 14 && size <= 32 ? size : 26;
}

export function pidIsRunning(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return error.code === "EPERM";
  }
}

export function parseSnapshot(text, isRunning = pidIsRunning) {
  let snapshot;
  try {
    snapshot = JSON.parse(text);
  } catch {
    return undefined;
  }
  if (
    snapshot?.version !== 1 ||
    typeof snapshot.online !== "boolean" ||
    !Number.isInteger(snapshot.pid) || snapshot.pid <= 0 || snapshot.pid > 2147483647 ||
    !["ko", "en"].includes(snapshot.language)
  ) return undefined;

  for (const provider of PROVIDERS) {
    for (const field of countFields) {
      const count = snapshot.services?.[provider]?.[field];
      if (!Number.isSafeInteger(count) || count < 0) return undefined;
    }
  }
  return { ...snapshot, online: snapshot.online && isRunning(snapshot.pid) };
}

const usagePeriods = ["5h", "7d"];

export function usageWindows(snapshot, provider) {
  const usage = snapshot?.online ? snapshot.usage?.[provider] : undefined;
  return usagePeriods.map((period) => {
    const value = usage?.[period];
    return Number.isInteger(value) && value >= 0 && value <= 100 ? value : null;
  });
}

export function usageResetCounters(snapshot, provider) {
  const resets = snapshot?.online ? snapshot.usageResets?.[provider] : undefined;
  return usagePeriods.map((period) => {
    const value = resets?.[period];
    return Number.isSafeInteger(value) && value >= 0 ? value : null;
  });
}

export function serviceDisplay(snapshot, provider) {
  const service = snapshot?.online ? snapshot.services[provider] : undefined;
  const status = service ? countFields.find((field) => service[field] > 0) ?? "idle" : "offline";
  const counts = service && status !== "idle" ? countFields.map((field) => service[field]).join(" · ") : "";
  return { status, counts };
}
