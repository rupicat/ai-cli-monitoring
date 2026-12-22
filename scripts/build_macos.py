"""Package the macOS release: the .app from the PyInstaller bundle, in a ZIP with its checksum."""

from __future__ import annotations

import argparse
from pathlib import Path
import platform
import plistlib
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monitor_app.app_version import read_app_version
from scripts.build_windows import write_checksum
from scripts.bundle_notices import check_third_party_notices

APP_NAME = "AI CLI Monitor"
HOOK_EXE = "ai-cli-monitor-hook.exe"


def check_app(app: Path, version: str) -> None:
    """Raise unless app is a whole bundle that Finder can open and whose version everywhere is version."""
    contents = app / "Contents"
    required = (contents / "MacOS" / APP_NAME, contents / "MacOS" / HOOK_EXE,
                contents / "Frameworks" / "PySide6" / "QtWidgets.abi3.so",
                contents / "Resources" / "licenses" / "python" / "LICENSE.txt",
                contents / "Resources" / "licenses" / "qt" / "QT-NOTICE.txt")
    missing = [str(path.relative_to(app)) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Incomplete application bundle, missing {', '.join(missing)}")
    check_third_party_notices(ROOT, contents / "Resources", "macos")
    with (contents / "Info.plist").open("rb") as stream:
        properties = plistlib.load(stream)
    shown = {properties.get("CFBundleShortVersionString"), properties.get("CFBundleVersion"),
             read_app_version(contents / "Resources" / "VERSION")}
    if shown != {version}:
        raise ValueError(f"Bundled version does not match the release version ({version}).")
    if properties.get("CFBundleExecutable") != APP_NAME or properties.get("LSBackgroundOnly"):
        raise ValueError("Info.plist does not open the monitor as an application with windows.")


def build_release(output: Path) -> Path:
    if sys.platform != "darwin":
        raise RuntimeError("Build this release on macOS.")
    version = read_app_version()
    name = f"ai-cli-monitor-{version}-macos-{platform.machine()}"
    output.mkdir(parents=True, exist_ok=True)
    destination = output / name
    if destination.exists():
        raise FileExistsError(f"Release already exists: {destination}")

    with (TemporaryDirectory(prefix="monitor-build-") as directory,
          TemporaryDirectory(prefix="monitor-release-", dir=output) as staging):
        work = Path(directory)
        bundle = work / "bundle"
        subprocess.run([
            sys.executable, "-m", "PyInstaller",
            "--distpath", str(bundle), "--workpath", str(work / "work"), str(ROOT / "usage.spec"),
        ], cwd=ROOT, check=True)
        app = bundle / f"{APP_NAME}.app"
        check_app(app, version)
        # PyInstaller only warns when it cannot sign the bundle, and Apple silicon runs no bundle without a signature.
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        release = Path(staging) / name
        release.mkdir()
        archive = release / f"{name}.zip"
        # ditto keeps the links and the signature inside the bundle, which a plain ZIP writer loses.
        subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app), str(archive)], check=True)
        write_checksum(archive)
        release.rename(destination)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist", help="Directory for the release output.")
    args = parser.parse_args()
    try:
        print(build_release(args.output.resolve()))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
