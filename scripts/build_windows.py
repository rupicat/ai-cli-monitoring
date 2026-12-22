"""Package the Windows x64 release from a single PyInstaller bundle."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monitor_app.app_version import read_app_version
from scripts.bundle_notices import check_third_party_notices

APP_NAME = "AI CLI 모니터"
ARCHIVE_ROOT = "AI CLI Monitor"
HOOK_EXE = "ai-cli-monitor-hook.exe"


def build_archive(bundle: Path, destination: Path) -> None:
    executables = (bundle / f"{APP_NAME}.exe", bundle / HOOK_EXE)
    runtime = bundle / "_internal"
    if not all(path.is_file() for path in executables) or not runtime.is_dir():
        raise FileNotFoundError(f"Incomplete PyInstaller bundle: {bundle}")
    runtime_files = sorted(file for file in runtime.rglob("*") if file.is_file())
    if not runtime_files:
        raise FileNotFoundError(f"Empty PyInstaller runtime: {runtime}")

    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for file in (*executables, *runtime_files):
            archive.write(file, f"{ARCHIVE_ROOT}/{file.relative_to(bundle).as_posix()}")


def write_checksum(artifact: Path) -> None:
    digest = hashlib.sha256()
    with artifact.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    checksum = artifact.with_suffix(f"{artifact.suffix}.sha256")
    checksum.write_text(f"{digest.hexdigest()}  {artifact.name}\n", encoding="ascii")


def build_installer(compiler: Path, bundle: Path, destination: Path, version: str) -> None:
    subprocess.run([
        str(compiler), "/Q", f"/DAppVersion={version}", f"/DBundleDir={bundle}",
        f"/O{destination.parent}", f"/F{destination.stem}", str(ROOT / "scripts" / "windows_installer.iss"),
    ], cwd=ROOT, check=True)
    if not destination.is_file():
        raise FileNotFoundError(f"Installer was not created: {destination}")


def build_release(output: Path, *, iscc: Path | None = None) -> Path:
    if os.name != "nt" or sysconfig.get_platform() != "win-amd64":
        raise RuntimeError("Build this release with 64-bit Python for Windows x64.")
    if iscc is not None and not iscc.is_file():
        raise FileNotFoundError(f"Inno Setup compiler not found: {iscc}")
    version = read_app_version()
    name = f"ai-cli-monitor-{version}-windows-x64"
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
        application_bundle = bundle / APP_NAME
        if read_app_version(application_bundle / "_internal" / "VERSION") != version:
            raise ValueError(f"Bundled VERSION does not match the release version ({version}).")
        python_license = application_bundle / "_internal" / "licenses" / "python" / "LICENSE.txt"
        if not python_license.is_file():
            raise FileNotFoundError(f"Missing Python license: {python_license}")
        check_third_party_notices(ROOT, application_bundle / "_internal", "windows")
        release = Path(staging) / name
        release.mkdir()
        archive = release / f"{name}.zip"
        build_archive(application_bundle, archive)
        write_checksum(archive)
        if iscc is not None:
            installer = release / f"{name}-setup.exe"
            build_installer(iscc, application_bundle, installer, version)
            write_checksum(installer)
        release.rename(destination)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist", help="Directory for the release output.")
    parser.add_argument("--iscc", type=Path, help="Path to Inno Setup ISCC.exe to also build the installer.")
    args = parser.parse_args()
    try:
        print(build_release(args.output.resolve(), iscc=args.iscc.resolve() if args.iscc else None))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
