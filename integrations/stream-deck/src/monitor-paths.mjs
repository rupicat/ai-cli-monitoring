// Locate the packaged AI CLI Monitor executable and its status file.
import { execFile } from "node:child_process";
import { statSync } from "node:fs";
import { homedir } from "node:os";
import { posix, win32 } from "node:path";
import { PROVIDERS } from "./status.mjs";

const windowsExecutable = "AI CLI 모니터.exe";
const macExecutable = "AI CLI Monitor";
const macBundle = `${macExecutable}.app`;
const snapshotName = "status-v1.json";

function isFile(path) {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

function absolutePath(value, paths, home) {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  const expanded = /^~[\\/]/.test(trimmed) ? paths.join(home, trimmed.slice(2)) : trimmed;
  return paths.isAbsolute(expanded) ? paths.normalize(expanded) : undefined;
}

export function resolveMonitorPaths(settings, {
  platform = process.platform, home = homedir(), localAppData = process.env.LOCALAPPDATA, fileExists = isFile,
} = {}) {
  const paths = platform === "win32" ? win32 : posix;
  const defaultData = platform === "darwin"
    ? paths.join(home, "Library", "Application Support", macExecutable, "data")
    : undefined;
  const configuredExe = absolutePath(settings.monitorPath, paths, home);
  const configuredSnapshot = absolutePath(settings.statusPath, paths, home);
  let executable;

  if (platform === "win32") {
    if (!settings.monitorPath && localAppData) {
      executable = paths.join(localAppData, "Programs", "AI CLI Monitoring", windowsExecutable);
    } else if (configuredExe && paths.basename(configuredExe).toLowerCase() === windowsExecutable.toLowerCase()) {
      executable = configuredExe;
    }
  } else if (platform === "darwin") {
    if (!settings.monitorPath) {
      executable = [paths.join(home, "Applications"), "/Applications"]
        .map((directory) => paths.join(directory, macBundle, "Contents", "MacOS", macExecutable))
        .find(fileExists);
    } else if (configuredExe && paths.basename(configuredExe) === macBundle) {
      executable = paths.join(configuredExe, "Contents", "MacOS", macExecutable);
    } else if (configuredExe && configuredExe.endsWith(`/${macBundle}/Contents/MacOS/${macExecutable}`)) {
      executable = configuredExe;
    }
  }

  const data = defaultData ?? (executable && paths.join(paths.dirname(executable), "data"));
  const defaultSnapshot = data && paths.join(data, "integrations", snapshotName);
  return { executable, snapshot: settings.statusPath ? configuredSnapshot : defaultSnapshot };
}

export function openMonitorService(executable, provider, onFailure, execute = execFile) {
  if (!executable || !PROVIDERS.includes(provider)) {
    onFailure();
    return;
  }
  execute(executable, ["--open-service", provider], { windowsHide: true }, (error) => {
    if (error) onFailure();
  });
}
