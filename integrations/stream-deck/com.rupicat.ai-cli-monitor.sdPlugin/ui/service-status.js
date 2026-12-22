// Configure per-key appearance and the shared monitor location in Stream Deck.
const provider = document.querySelector("#provider");
const opacity = document.querySelector("#opacity");
const opacityValue = document.querySelector("#opacity-value");
const countSize = document.querySelector("#count-size");
const countSizeValue = document.querySelector("#count-size-value");
const resetMode = document.querySelector("#reset-mode");
const resetModeField = document.querySelector("#reset-mode-field");
const resetSeconds = document.querySelector("#reset-seconds");
const resetSecondsField = document.querySelector("#reset-seconds-field");
const paths = document.querySelector("#paths");
const monitor = document.querySelector("#monitor");
const snapshot = document.querySelector("#snapshot");
const message = document.querySelector("#message");

const translations = {
  provider: "서비스",
  opacity: "아이콘 불투명도",
  countSize: "숫자 크기",
  resetMode: "한도 초기화 알림",
  resetTimed: "지정한 시간 동안 깜빡임",
  resetPress: "키를 누를 때까지 깜빡임",
  resetSeconds: "깜빡임 시간(초)",
  shared: "모니터 위치 (모든 키에 적용)",
  monitor: "모니터 실행 파일(앱)",
  snapshot: "상태 파일 경로 (선택)",
  help: "기본 설치 위치를 사용하려면 경로를 비워 두세요.",
  save: "위치 저장",
};

window.connectElgatoStreamDeckSocket = (port, uuid, registrationEvent, infoJson, actionJson) => {
  const info = JSON.parse(infoJson);
  const action = JSON.parse(actionJson);
  const korean = info.application.language === "ko";
  const usageKey = action.action === "com.rupicat.ai-cli-monitor.service-usage";
  if (usageKey) {
    document.querySelector('label[for="opacity"]').hidden = true;
    document.querySelector('label[for="count-size"]').hidden = true;
    resetModeField.hidden = false;
    provider.options[1].textContent = "GPT";
    provider.options[2].textContent = "Antigravity · Gemini";
  }
  if (korean) {
    document.documentElement.lang = "ko";
    for (const element of document.querySelectorAll("[data-text]")) {
      element.textContent = translations[element.dataset.text];
    }
  }
  monitor.placeholder = info.application.platform === "mac"
    ? "/Applications/AI CLI Monitor.app"
    : "C:\\…\\AI CLI 모니터.exe";
  let settings = action.payload.settings ?? {};
  let globalSettings = {};
  let pendingSave = false;
  let pathsLoaded = false;
  provider.value = settings.provider ?? "claude";
  if (!provider.value) provider.value = "claude";
  const savedOpacity = settings.iconOpacity;
  if (Number.isInteger(savedOpacity) && savedOpacity >= 0 && savedOpacity <= 100) {
    opacity.value = String(savedOpacity);
  }
  const savedCountSize = settings.countFontSize;
  if (Number.isInteger(savedCountSize) && savedCountSize >= Number(countSize.min) && savedCountSize <= Number(countSize.max)) {
    countSize.value = String(savedCountSize);
  }
  const validDuration = (seconds) => Number.isInteger(seconds) && seconds >= 1 && seconds <= 300;
  const savedDuration = () => validDuration(settings.resetSeconds) ? settings.resetSeconds : 10;
  const showDuration = () => {
    resetSecondsField.hidden = !usageKey || resetMode.value !== "timed";
    resetSeconds.disabled = resetMode.disabled || resetSecondsField.hidden;
  };
  resetMode.value = settings.resetMode === "press" ? "press" : "timed";
  resetSeconds.value = String(savedDuration());
  showDuration();
  const showOpacity = () => { opacityValue.textContent = opacity.value + "%"; };
  const showCountSize = () => { countSizeValue.textContent = countSize.value + " px"; };
  showOpacity();
  showCountSize();

  const socket = new WebSocket(`ws://127.0.0.1:${port}`);
  const send = (event, context, payload) => {
    socket.send(JSON.stringify({ event, context, payload }));
  };

  socket.addEventListener("open", () => {
    socket.send(JSON.stringify({ event: registrationEvent, uuid }));
    send("getGlobalSettings", uuid);
    provider.disabled = false;
    opacity.disabled = false;
    countSize.disabled = false;
    resetMode.disabled = !usageKey;
    showDuration();
  });

  socket.addEventListener("message", ({ data }) => {
    const event = JSON.parse(data);
    if (event.event === "didReceiveGlobalSettings") {
      globalSettings = event.payload.settings;
      if (pendingSave) {
        pendingSave = false;
        message.textContent = korean ? "위치를 저장했습니다." : "Location saved.";
      }
      if (!pathsLoaded) {
        monitor.value = globalSettings.monitorPath ?? "";
        snapshot.value = globalSettings.statusPath ?? "";
        pathsLoaded = true;
      }
      paths.disabled = false;
    } else if (event.event === "didReceiveSettings") {
      settings = event.payload.settings;
    }
  });

  socket.addEventListener("close", () => {
    provider.disabled = true;
    opacity.disabled = true;
    countSize.disabled = true;
    resetMode.disabled = true;
    resetSeconds.disabled = true;
    paths.disabled = true;
  });

  const saveKeySettings = () => {
    settings = {
      ...settings, provider: provider.value,
      ...(usageKey
        ? { resetMode: resetMode.value, resetSeconds: Number(resetSeconds.value) }
        : { iconOpacity: Number(opacity.value), countFontSize: Number(countSize.value) }),
    };
    // The property inspector must send commands with its registered UUID.
    socket.send(JSON.stringify({ event: "setSettings", action: action.action, context: uuid, payload: settings }));
  };
  provider.addEventListener("change", saveKeySettings);
  opacity.addEventListener("input", showOpacity);
  opacity.addEventListener("change", saveKeySettings);
  countSize.addEventListener("input", showCountSize);
  countSize.addEventListener("change", saveKeySettings);
  resetMode.addEventListener("change", () => {
    showDuration();
    saveKeySettings();
  });
  resetSeconds.addEventListener("change", () => {
    if (!validDuration(Number(resetSeconds.value))) resetSeconds.value = String(savedDuration());
    saveKeySettings();
  });

  document.querySelector("#location").addEventListener("submit", (event) => {
    event.preventDefault();
    const monitorPath = monitor.value.trim();
    const statusPath = snapshot.value.trim();
    // A status override is shared by all keys and can be cleared to use the derived location.
    globalSettings = { ...globalSettings, monitorPath, statusPath };
    pendingSave = true;
    message.textContent = "";
    send("setGlobalSettings", uuid, globalSettings);
    send("getGlobalSettings", uuid);
  });
};
