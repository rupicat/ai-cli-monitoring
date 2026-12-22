import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from monitor_app import ai_cli_monitor
from monitor_app import app_logging
from monitor_app import startup_shortcut


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ApplicationVersionTests(unittest.TestCase):
    def test_source_version_matches_the_version_file(self):
        from monitor_app.app_version import read_app_version

        source = PROJECT_ROOT / "VERSION"
        self.assertEqual(read_app_version(), source.read_text(encoding="utf-8").strip())

    def test_frozen_version_reads_the_bundled_file(self):
        from monitor_app.app_version import read_app_version

        with TemporaryDirectory() as directory:
            install = Path(directory).resolve()
            resources = install / "_internal"
            resources.mkdir()
            (install / "VERSION").write_text("0.0.0\n", encoding="utf-8")
            (resources / "VERSION").write_text("1.2.3\n", encoding="utf-8")
            with (
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "executable", str(install / "AI CLI 모니터.exe")),
                patch.object(sys, "_MEIPASS", str(resources), create=True),
            ):
                self.assertEqual(read_app_version(), "1.2.3")

    def test_version_file_requires_three_windows_compatible_components(self):
        from monitor_app.app_version import read_app_version

        with TemporaryDirectory() as directory:
            version = Path(directory) / "VERSION"
            version.write_bytes(b"0.8.65535\r\n")
            self.assertEqual(read_app_version(version), "0.8.65535")
            for invalid in ("", "0.8", "0.8.1.0", "0.08.1", "v0.8.1", "0.8.1-rc.1", "0.8.65536", "０.8.1"):
                with self.subTest(version=invalid):
                    version.write_text(invalid, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        read_app_version(version)


class PackagingTests(unittest.TestCase):
    def add_third_party_notices(self, resources, platform):
        from scripts.bundle_notices import third_party_notice_files

        for path in third_party_notice_files(PROJECT_ROOT, platform):
            bundled = resources / path
            bundled.parent.mkdir(parents=True, exist_ok=True)
            copy2(PROJECT_ROOT / path, bundled)

    def test_third_party_notices_select_each_platform_and_reject_altered_files(self):
        from scripts.bundle_notices import check_third_party_notices, third_party_notice_files

        qt = Path("licenses/qt/third-party")
        common = qt / "common/pcre2/LICENCE.md"
        windows_only = qt / "windows/mesa-llvmpipe/LLVM-LICENSE.TXT"
        macos_only = qt / "macos/cocoa-platform-plugin/LICENSE.COCOA.txt"
        openssl = Path("licenses/openssl/LICENSE.txt")
        for platform, included, excluded in (
            ("windows", windows_only, macos_only),
            ("macos", macos_only, windows_only),
        ):
            with self.subTest(platform=platform), TemporaryDirectory() as directory:
                resources = Path(directory)
                paths = third_party_notice_files(PROJECT_ROOT, platform)
                self.assertTrue({common, openssl, included}.issubset(paths))
                self.assertNotIn(excluded, paths)
                self.add_third_party_notices(resources, platform)
                check_third_party_notices(PROJECT_ROOT, resources, platform)
                (resources / included).write_bytes(b"altered")
                with self.assertRaisesRegex(ValueError, "differs from its source"):
                    check_third_party_notices(PROJECT_ROOT, resources, platform)
                (resources / included).unlink()
                with self.assertRaisesRegex(FileNotFoundError, "Missing bundled third-party notice"):
                    check_third_party_notices(PROJECT_ROOT, resources, platform)

    def test_once_reports_codex_usage_json_without_launching_the_gui(self):
        client = Mock()
        client.read_limits.return_value = {
            "rateLimits": {"planType": "pro", "primary": {"usedPercent": 25, "windowDurationMins": 300}},
        }
        output = StringIO()
        with (
            patch.object(sys, "argv", ["ai_cli_monitor.py", "--once"]),
            patch.object(ai_cli_monitor, "CodexAppServer") as server,
            patch.object(ai_cli_monitor, "main_gui") as gui,
            redirect_stdout(output),
        ):
            server.return_value.__enter__.return_value = client
            self.assertEqual(ai_cli_monitor._main(), 0)
        gui.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), {
            "plan": "PRO",
            "limits": [{"label": "5시간 한도", "remainingPercent": 75, "resetsAt": None}],
            "credits": None,
        })

    def test_release_archive_contains_only_the_executables_and_runtime(self):
        from zipfile import ZipFile
        from scripts.build_windows import APP_NAME, ARCHIVE_ROOT, HOOK_EXE, build_archive

        with TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "_internal"
            runtime.mkdir()
            members = (root / f"{APP_NAME}.exe", root / HOOK_EXE, runtime / "python.dll")
            data = root / "data"
            data.mkdir()
            for file in (*members, data / "settings.json", data / "codex-status.json", root / "usage.log"):
                file.write_bytes(b"fixture")
            destination = root / "release.zip"
            build_archive(root, destination)
            with ZipFile(destination) as archive:
                self.assertEqual(set(archive.namelist()),
                                 {f"{ARCHIVE_ROOT}/{file.relative_to(root).as_posix()}" for file in members})
                self.assertIsNone(archive.testzip())

    @unittest.skipUnless(os.name == "nt", "Windows release build")
    def test_release_uses_one_version_for_the_installer_and_portable_bundle(self):
        from zipfile import ZipFile
        from monitor_app.app_version import read_app_version
        from scripts.build_windows import APP_NAME, ARCHIVE_ROOT, HOOK_EXE, build_release

        version = read_app_version()
        expected = f"ai-cli-monitor-{version}-windows-x64"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            compiler = root / "ISCC.exe"
            compiler.touch()

            def compile_bundle(command, **_):
                if command[:3] == [sys.executable, "-m", "PyInstaller"]:
                    bundle = Path(command[command.index("--distpath") + 1]) / APP_NAME
                    (bundle / "_internal").mkdir(parents=True)
                    (bundle / f"{APP_NAME}.exe").touch()
                    (bundle / HOOK_EXE).touch()
                    (bundle / "_internal" / "VERSION").write_text(f"{version}\n", encoding="utf-8")
                    license_dir = bundle / "_internal" / "licenses" / "python"
                    license_dir.mkdir(parents=True)
                    (license_dir / "LICENSE.txt").write_text("Python license", encoding="utf-8")
                    self.add_third_party_notices(bundle / "_internal", "windows")
                    return
                self.assertEqual(command[0], str(compiler))
                self.assertIn(f"/DAppVersion={version}", command)
                self.assertIn(f"/F{expected}-setup", command)
                output = Path(next(option[2:] for option in command if option.startswith("/O")))
                (output / f"{expected}-setup.exe").touch()

            with (
                patch("scripts.build_windows.sysconfig.get_platform", return_value="win-amd64"),
                patch("scripts.build_windows.subprocess.run", side_effect=compile_bundle) as compile_tool,
            ):
                release = build_release(root / "dist", iscc=compiler)
            self.assertEqual(compile_tool.call_count, 2)
            self.assertEqual(release.name, expected)
            self.assertEqual({path.name for path in release.iterdir()}, {
                f"{expected}.zip", f"{expected}.zip.sha256",
                f"{expected}-setup.exe", f"{expected}-setup.exe.sha256",
            })
            with ZipFile(release / f"{expected}.zip") as archive:
                self.assertEqual(archive.read(f"{ARCHIVE_ROOT}/_internal/VERSION").decode("utf-8").strip(), version)
                self.assertEqual(archive.read(f"{ARCHIVE_ROOT}/_internal/licenses/python/LICENSE.txt"), b"Python license")
                mesa = "licenses/qt/third-party/windows/mesa-llvmpipe/LLVM-LICENSE.TXT"
                self.assertEqual(archive.read(f"{ARCHIVE_ROOT}/_internal/{mesa}"), (PROJECT_ROOT / mesa).read_bytes())
                self.assertFalse(any("/third-party/macos/" in name for name in archive.namelist()))

    @unittest.skipUnless(os.name == "nt", "Windows release build")
    def test_release_rejects_a_mismatched_bundled_version(self):
        from monitor_app.app_version import read_app_version
        from scripts.build_windows import APP_NAME, build_release

        version = read_app_version()
        mismatched = "0.0.0" if version != "0.0.0" else "0.0.1"
        with TemporaryDirectory() as directory:
            output = Path(directory) / "dist"

            def compile_bundle(command, **_):
                bundle = Path(command[command.index("--distpath") + 1]) / APP_NAME / "_internal"
                bundle.mkdir(parents=True)
                (bundle / "VERSION").write_text(mismatched, encoding="utf-8")

            with (
                patch("scripts.build_windows.sysconfig.get_platform", return_value="win-amd64"),
                patch("scripts.build_windows.subprocess.run", side_effect=compile_bundle),
            ):
                with self.assertRaisesRegex(ValueError, "Bundled VERSION does not match"):
                    build_release(output)
            self.assertEqual(list(output.iterdir()), [])

    def macos_app(self, folder, version, *, plist_version=None, leave_out=(), properties=()):
        """A stand-in for the .app PyInstaller builds: the files the release check looks at, nothing else."""
        import plistlib
        from scripts.build_macos import APP_NAME, HOOK_EXE

        contents = folder / f"{APP_NAME}.app" / "Contents"
        files = {
            "MacOS/" + APP_NAME: "", "MacOS/" + HOOK_EXE: "", "Resources/VERSION": f"{version}\n",
            "Frameworks/PySide6/QtWidgets.abi3.so": "",
            "Resources/licenses/python/LICENSE.txt": "Python license",
            "Resources/licenses/qt/QT-NOTICE.txt": "Qt notice",
        }
        for name, words in files.items():
            if name not in leave_out:
                (contents / name).parent.mkdir(parents=True, exist_ok=True)
                (contents / name).write_text(words, encoding="utf-8")
        self.add_third_party_notices(contents / "Resources", "macos")
        shown = plist_version or version
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleShortVersionString": shown, "CFBundleVersion": shown, "CFBundleExecutable": APP_NAME,
            **dict(properties)}))
        return contents.parent

    def test_macos_app_must_be_whole_and_show_one_version_everywhere(self):
        from scripts.build_macos import check_app

        with TemporaryDirectory() as directory:
            root = Path(directory)
            check_app(self.macos_app(root / "whole", "1.2.3"), "1.2.3")
            with self.assertRaisesRegex(ValueError, "does not match the release version"):
                check_app(self.macos_app(root / "old-file", "1.2.2"), "1.2.3")
            with self.assertRaisesRegex(ValueError, "does not match the release version"):
                check_app(self.macos_app(root / "old-properties", "1.2.3", plist_version="1.2.2"), "1.2.3")
            for wrong in ({"CFBundleExecutable": "Another program"}, {"LSBackgroundOnly": True}):
                with self.subTest(properties=wrong), self.assertRaisesRegex(ValueError, "application with windows"):
                    check_app(self.macos_app(root / "-".join(wrong), "1.2.3", properties=wrong.items()), "1.2.3")
            for name in ("MacOS/ai-cli-monitor-hook.exe", "Frameworks/PySide6/QtWidgets.abi3.so",
                         "Resources/licenses/qt/QT-NOTICE.txt"):
                with self.subTest(missing=name), self.assertRaisesRegex(FileNotFoundError, re.escape(str(Path("Contents") / name))):
                    check_app(self.macos_app(root / name.replace("/", "-"), "1.2.3", leave_out=(name,)), "1.2.3")

    def test_macos_release_is_the_app_in_a_zip_with_its_checksum(self):
        from monitor_app.app_version import read_app_version
        from scripts import build_macos

        version = read_app_version()
        expected = f"ai-cli-monitor-{version}-macos-arm64"
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def run_tool(command, **_):
                if command[:3] == [sys.executable, "-m", "PyInstaller"]:
                    self.macos_app(Path(command[command.index("--distpath") + 1]), version)
                    return
                if command[0] == "codesign":
                    self.assertEqual(command[1], "--verify")
                    self.assertEqual(Path(command[-1]).name, f"{build_macos.APP_NAME}.app")
                    self.assertEqual(list(root.rglob("*.zip")), [])  # the signature is checked before the ZIP is made
                    return
                self.assertEqual(command[:2], ["ditto", "-c"])  # keeps the links inside the bundle
                self.assertEqual(Path(command[-2]).name, f"{build_macos.APP_NAME}.app")
                Path(command[-1]).write_bytes(b"archive")

            with (
                patch.object(sys, "platform", "darwin"),
                patch.object(build_macos.platform, "machine", return_value="arm64"),
                patch.object(build_macos.subprocess, "run", side_effect=run_tool) as tools,
            ):
                release = build_macos.build_release(root / "dist")
                self.assertEqual(tools.call_count, 3)
                with self.assertRaises(FileExistsError):  # a release that was made is never written over
                    build_macos.build_release(root / "dist")
            self.assertEqual(release.name, expected)
            self.assertEqual({path.name for path in release.iterdir()}, {f"{expected}.zip", f"{expected}.zip.sha256"})
            self.assertEqual((release / f"{expected}.zip.sha256").read_text(encoding="ascii"),
                             f"{hashlib.sha256(b'archive').hexdigest()}  {expected}.zip\n")
            with patch.object(sys, "platform", "win32"), self.assertRaisesRegex(RuntimeError, "on macOS"):
                build_macos.build_release(root / "elsewhere")
            self.assertFalse((root / "elsewhere").exists())

    def test_macos_release_with_a_mismatched_version_leaves_nothing_behind(self):
        from monitor_app.app_version import read_app_version
        from scripts import build_macos

        mismatched = "0.0.0" if read_app_version() != "0.0.0" else "0.0.1"
        with TemporaryDirectory() as directory:
            output = Path(directory) / "dist"

            def build_old(command, **_):
                self.macos_app(Path(command[command.index("--distpath") + 1]), mismatched)

            with (
                patch.object(sys, "platform", "darwin"),
                patch.object(build_macos.subprocess, "run", side_effect=build_old),
            ):
                with self.assertRaisesRegex(ValueError, "does not match the release version"):
                    build_macos.build_release(output)
            self.assertEqual(list(output.iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows batch launcher")
    def test_source_launcher_uses_python_if_py_cannot_start_and_ignores_neighbor_exe(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source_launcher = PROJECT_ROOT / "start.cmd"
            copy2(source_launcher, root / "start.cmd")
            copy2(Path(os.environ["SystemRoot"]) / "System32" / "where.exe", root / "py.exe")
            (root / startup_shortcut.APP_EXE_NAME).touch()
            copy2(PROJECT_ROOT / "ai_cli_monitor.py", root / "ai_cli_monitor.py")
            package = root / "monitor_app"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "ai_cli_monitor.py").write_text(
                "import sys\ndef main():\n    print('SOURCE:' + sys.argv[1])\n    return 0\n",
                encoding="utf-8",
            )
            env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
            result = subprocess.run(["cmd.exe", "/d", "/c", "start.cmd", "--demo"], cwd=root, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("SOURCE:--demo", result.stdout)

    def test_source_application_directory_is_project_folder(self):
        with patch.object(sys, 'frozen', False, create=True):
            from monitor_app.app_storage import resource_directory

            self.assertEqual(app_logging.application_directory(), PROJECT_ROOT)
            self.assertEqual(resource_directory(), PROJECT_ROOT)

    @patch.object(sys, "platform", "win32")
    def test_windows_app_and_hooks_share_data_next_to_the_launchers(self):
        from monitor_app.antigravity_hook import antigravity_status_path
        from monitor_app.claude_status import claude_status_path
        from monitor_app.claude_usage import claude_usage_path
        from monitor_app.codex_session_store import codex_status_path
        from monitor_app.monitor_preferences import preferences_path

        paths = (preferences_path, codex_status_path, claude_status_path, claude_usage_path,
                 antigravity_status_path)
        with patch.object(sys, "frozen", False, create=True):
            self.assertEqual({path().parent for path in paths}, {PROJECT_ROOT / "data"})
        with TemporaryDirectory() as directory, patch.object(sys, "frozen", True, create=True):
            root = Path(directory).resolve()
            for exe in ("AI CLI 모니터.exe", "ai-cli-monitor-hook.exe"):
                with self.subTest(exe=exe), patch.object(sys, "executable", str(root / exe)):
                    self.assertEqual({path().parent for path in paths}, {root / "data"})

    def test_existing_root_hook_launcher_dispatches_to_provider(self):
        from monitor_app import antigravity_hook, claude_status, codex_hook

        launcher = PROJECT_ROOT / "ai_cli_monitor_hook.py"
        for mode, provider, args in (
            ("codex", codex_hook, (["hook"],)),
            ("claude", claude_status, (["hook"],)),
            ("claude-statusline", claude_status, (["statusline"],)),
            ("antigravity", antigravity_hook, ()),
        ):
            with (
                self.subTest(mode=mode),
                patch.object(sys, "argv", [str(launcher), mode]),
                patch.object(provider, "main", return_value=0) as provider_main,
                self.assertRaises(SystemExit) as exited,
            ):
                runpy.run_path(str(launcher), run_name="__main__")
            self.assertEqual(exited.exception.code, 0)
            provider_main.assert_called_once_with(*args)

    def test_hook_install_registers_the_existing_launcher_locations(self):
        from monitor_app import hook_integrations

        with TemporaryDirectory() as directory:
            install = Path(directory).resolve()
            integration = hook_integrations.Integration("codex", "Codex", install / "hooks.json")
            installed_hook = install / "ai-cli-monitor-hook.exe"
            installed_hook.touch()
            with patch.object(hook_integrations, "data_directory", return_value=install / "data"):
                for frozen, hook in (
                    (False, PROJECT_ROOT / "ai_cli_monitor_hook.py"),
                    (True, installed_hook),
                ):
                    with (
                        self.subTest(frozen=frozen),
                        patch.object(sys, "frozen", frozen, create=True),
                        patch.object(sys, "executable", str(install / "AI CLI 모니터.exe")) if frozen
                        else patch.object(sys, "executable", sys.executable),
                    ):
                        self.assertTrue(integration.apply())
                        saved = json.loads(integration.path.read_text(encoding="utf-8"))
                        command = saved["hooks"]["SessionStart"][0]["hooks"][0]["command"].replace("\\", "/")
                        self.assertIn(hook.as_posix(), command)

    def test_macos_app_and_hooks_use_the_same_user_data_folder(self):
        from monitor_app.antigravity_hook import antigravity_status_path
        from monitor_app.claude_status import claude_status_path, claude_sessions_path
        from monitor_app.claude_usage import claude_usage_path
        from monitor_app.codex_session_store import codex_status_path
        from monitor_app.monitor_preferences import Preferences, load_preferences, preferences_path, save_preferences

        with TemporaryDirectory() as directory:
            home = Path(directory)
            data = home / "Library/Application Support/AI CLI Monitor/data"
            with patch.object(sys, "platform", "darwin"), patch.object(Path, "home", return_value=home):
                settings = Preferences(language="ko", show_gpt_usage=False)
                save_preferences(settings)
                self.assertEqual(load_preferences(), settings)
                for path in (preferences_path, codex_status_path, claude_status_path,
                             claude_sessions_path, claude_usage_path, antigravity_status_path):
                    self.assertEqual(path().parent, data)
                self.assertEqual(app_logging.run_logged(lambda: 0), 0)
            log = home / "Library/Logs/AI CLI Monitor/usage.log"
            self.assertIn("APP_EXIT status=normal", log.read_text(encoding="utf-8"))

    @patch.object(sys, "platform", "win32")
    def test_exe_logs_stay_next_to_executable(self):
        with TemporaryDirectory() as directory, \
             patch.object(sys, 'frozen', True, create=True), \
             patch.object(sys, 'executable', str(Path(directory) / 'AI CLI 모니터.exe')):
            self.assertEqual(app_logging.run_logged(lambda: 0), 0)
            files = list((Path(directory) / 'logs').glob('*.log'))
            self.assertEqual(files, [Path(directory) / 'logs' / 'usage.log'])
            self.assertIn('APP_EXIT status=normal', files[0].read_text(encoding='utf-8'))

    @patch.object(sys, "platform", "win32")
    def test_read_only_install_uses_per_user_log(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            install = root / "install"
            install.mkdir()
            (install / "logs").write_text("cannot use as directory", encoding="utf-8")
            user_data = root / "data"
            with patch.object(app_logging, "application_directory", return_value=install), \
                 patch.dict("os.environ", {"LOCALAPPDATA": str(user_data)}):
                self.assertEqual(app_logging.run_logged(lambda: 0), 0)
            log = user_data / "ai-cli-monitor" / "logs" / "usage.log"
            self.assertIn("APP_EXIT status=normal", log.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "Windows instance identity")
    def test_source_and_exe_use_same_single_instance_identity(self):
        from monitor_app.qt import app as qt_app

        identities = []
        for frozen in (False, True):
            with patch.object(sys, 'frozen', frozen, create=True), \
                 patch.object(sys, 'executable', str(PROJECT_ROOT / 'AI CLI 모니터.exe')), \
                 patch('monitor_app.os_integration.windows_instance.InstanceLock') as factory:
                qt_app.instance_lock(False, Mock())
                identities.append(factory.call_args.args[0])
        self.assertEqual(identities[0], identities[1])

    def test_demo_launch_does_not_read_windows_autostart(self):
        from monitor_app.qt import app as qt_app

        lock = Mock()
        with (
            patch.object(qt_app, "instance_lock", return_value=lock),
            patch.object(qt_app.process_job, "bind_children"),
            patch.object(qt_app.startup_shortcut, "autostart_enabled") as autostart,
            patch.object(qt_app, "_run_window", return_value="quit") as run_window,
        ):
            self.assertEqual(qt_app.run_app(demo=True), "quit")
        run_window.assert_called_once()
        autostart.assert_not_called()
        lock.close.assert_called_once()



if __name__ == '__main__':
    unittest.main()
