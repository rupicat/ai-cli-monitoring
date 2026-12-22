"""Compile and run the native approval watcher against a temporary Windows test window."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def check():
    framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    assemblies = ("UIAutomationClient", "UIAutomationTypes", "UIAutomationProvider",
                  "PresentationFramework", "PresentationCore", "WindowsBase")
    with TemporaryDirectory(prefix="monitor-approval-") as directory:
        exe = Path(directory) / "fixture.exe"
        subprocess.run([
            str(framework / "csc.exe"), "/nologo", "/main:ApprovalFixture", f"/out:{exe}", "/codepage:65001", "/r:System.Xaml.dll",
            *(f"/r:{framework / 'WPF' / (assembly + '.dll')}" for assembly in assemblies),
            str(ROOT / "codex_approval_watch.cs"), str(Path(__file__).with_suffix(".cs")),
        ], check=True)
        subprocess.run([str(exe)], check=True, timeout=30)


if __name__ == "__main__":
    check()
