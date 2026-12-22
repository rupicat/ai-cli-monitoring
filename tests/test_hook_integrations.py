import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from monitor_app import hook_integrations as hooks
from monitor_app.monitor_i18n import error_text


class HookIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        data_dir = patch.object(hooks, "data_directory", return_value=self.root / "data")
        data_dir.start()
        self.addCleanup(data_dir.stop)
        self.launcher = self.root / hooks.HOOK_EXE
        self.launcher.touch()
        runner = patch.object(hooks, "_runner", return_value=(self.launcher,))
        self.runner = runner.start()
        self.addCleanup(runner.stop)

    def integration(self, provider, data=None):
        integration = hooks.Integration(provider, provider, self.root / f"{provider}.json")
        if data is not None:
            integration.path.write_text(json.dumps(data), encoding="utf-8")
        return integration

    def read(self, integration):
        return json.loads(integration.path.read_text(encoding="utf-8"))

    def test_codex_repairs_only_monitor_commands_and_keeps_exact_backup(self):
        foreign = {"type": "command", "command": "review.ps1"}
        old = {"type": "command", "command": f'"C:/previous install/{hooks.HOOK_EXE}" codex'}
        shared = {"matcher": "^request_user_input$", "hooks": [foreign, old]}
        integration = self.integration("codex", {"hooks": {"PreToolUse": [shared]}, "description": "Keep"})
        original = integration.path.read_bytes()
        self.assertEqual(integration.status(), hooks.IntegrationStatus.REPAIR_NEEDED)
        self.assertTrue(integration.apply())
        self.assertEqual(integration.status(), hooks.IntegrationStatus.INSTALLED)
        pre_hooks = self.read(integration)["hooks"]["PreToolUse"]
        self.assertEqual(len(pre_hooks), 1)
        self.assertEqual(pre_hooks[0]["matcher"], shared["matcher"])
        self.assertEqual(pre_hooks[0]["hooks"][0], foreign)
        self.assertEqual(pre_hooks[0]["hooks"][1]["timeout"], 3)
        self.assertFalse(integration.apply())
        backups = list(self.root.glob("codex.json.ai-cli-monitor-*.bak"))
        self.assertEqual([file.read_bytes() for file in backups], [original])
        relocated = self.root / "moved" / hooks.HOOK_EXE
        relocated.parent.mkdir()
        relocated.touch()
        self.runner.return_value = (relocated,)
        self.assertEqual(integration.status(), hooks.IntegrationStatus.REPAIR_NEEDED)
        self.assertTrue(integration.apply())
        self.assertEqual(integration.status(), hooks.IntegrationStatus.INSTALLED)
        self.assertTrue(integration.apply(remove=True))
        self.assertEqual(self.read(integration), {
            "hooks": {"PreToolUse": [{**shared, "hooks": [foreign]}]}, "description": "Keep",
        })

    def test_repair_from_portable_to_installed_replaces_duplicate_monitor_hooks(self):
        from copy import deepcopy
        import os

        if os.name != "nt":
            self.skipTest("Windows packaged launchers")

        portable = self.root / "Portable app" / hooks.HOOK_EXE
        installed = self.root / "Installed app" / hooks.HOOK_EXE
        for launcher in (portable, installed):
            launcher.parent.mkdir()
            launcher.touch()

        other = {"type": "command", "command": "existing-hook"}
        statusline = {"type": "command", "command": "custom-statusline"}
        for provider in ("codex", "claude", "antigravity"):
            with self.subTest(provider=provider):
                existing_statusline = {"statusLine": statusline} if provider == "claude" else {}
                integration = self.integration(provider, existing_statusline)
                self.runner.return_value = (portable,)
                self.assertTrue(integration.apply())
                data = self.read(integration)
                group = hooks.ANTIGRAVITY_GROUP if provider == "antigravity" else "hooks"
                events = data[group]
                for entries in events.values():
                    entries.extend(deepcopy(entries))
                if provider == "antigravity":
                    data["Other integration"] = {"Stop": [other]}
                    data["Old duplicate integration"] = deepcopy(events)
                else:
                    events["Stop"][0]["hooks"].append(other)
                integration.path.write_text(json.dumps(data), encoding="utf-8")

                self.runner.return_value = (installed,)
                self.assertEqual(integration.status(), hooks.IntegrationStatus.REPAIR_NEEDED)
                self.assertTrue(integration.apply())
                repaired_bytes = integration.path.read_bytes()
                repaired = self.read(integration)
                self.assertFalse(integration.apply())
                self.assertEqual(integration.path.read_bytes(), repaired_bytes)

                repaired_events = repaired[group]
                self.assertEqual(set(repaired_events), set(events))
                for event, entries in repaired_events.items():
                    commands = [handler["command"] for entry in entries for handler in entry.get("hooks", [entry])]
                    if provider != "antigravity" and event == "Stop":
                        self.assertIn(other["command"], commands)
                        commands.remove(other["command"])
                    self.assertEqual(len(commands), 1, event)
                    self.assertIn(str(installed), commands[0])
                self.assertNotIn(portable.parent.name, json.dumps(repaired))
                if provider == "antigravity":
                    self.assertEqual(repaired["Other integration"], {"Stop": [other]})
                    self.assertNotIn("Old duplicate integration", repaired)
                elif provider == "claude":
                    self.assertEqual(repaired["statusLine"], statusline)
                expected = (hooks.IntegrationStatus.STATUSLINE_KEPT if provider == "claude"
                            else hooks.IntegrationStatus.INSTALLED)
                self.assertEqual(integration.status(), expected)

    def test_claude_leaves_a_users_statusline_and_preferences_in_place(self):
        original = {"statusLine": {"type": "command", "command": "my-statusline"}, "theme": "dark"}
        integration = self.integration("claude", original)
        self.assertTrue(integration.apply())
        self.assertEqual(self.read(integration)["statusLine"], original["statusLine"])
        self.assertEqual(integration.status(), hooks.IntegrationStatus.STATUSLINE_KEPT)
        self.assertTrue(integration.apply(remove=True))
        self.assertEqual(self.read(integration), original)

    def test_claude_manages_its_own_statusline(self):
        integration = self.integration("claude")
        self.assertEqual(integration.status(), hooks.IntegrationStatus.NOT_INSTALLED)
        self.assertTrue(integration.apply())
        self.assertTrue(hooks._owns(self.read(integration)["statusLine"], "claude", statusline=True))
        self.assertTrue(integration.apply(remove=True))
        self.assertEqual(self.read(integration), {})

    def test_repair_preserves_disabled_antigravity_group_and_its_position(self):
        integration = self.integration("antigravity", {"before": {}, "after": {}})
        self.assertTrue(integration.apply())
        config = self.read(integration)
        monitor = config.pop(hooks.ANTIGRAVITY_GROUP)
        monitor.update(enabled=False, description="Keep")
        monitor["Stop"][0]["timeout"] = 99
        config = {"before": {}, hooks.ANTIGRAVITY_GROUP: monitor, "after": {}}
        integration.path.write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(integration.status(), hooks.IntegrationStatus.REPAIR_NEEDED)
        self.assertTrue(integration.apply())
        repaired = self.read(integration)
        self.assertEqual(list(repaired), list(config))
        self.assertEqual(repaired[hooks.ANTIGRAVITY_GROUP]["description"], "Keep")
        self.assertIs(repaired[hooks.ANTIGRAVITY_GROUP]["enabled"], False)
        self.assertEqual(integration.status(), hooks.IntegrationStatus.DISABLED)
        self.assertFalse(integration.apply())
        self.assertFalse(integration.path.with_suffix(".json.lock").exists())

    def test_foreign_group_after_monitor_is_not_moved_or_reported_as_broken(self):
        integration = self.integration("claude")
        self.assertTrue(integration.apply())
        config = self.read(integration)
        groups = config["hooks"]["Stop"]
        groups.append({"hooks": [{"type": "command", "command": "existing-hook"}]})
        groups[0]["hooks"][0] = {
            "type": "command", "command": f"C:/previous install/{hooks.HOOK_EXE}", "args": ["claude"],
        }
        integration.path.write_text(json.dumps(config), encoding="utf-8")
        self.assertTrue(integration.apply())
        repaired = self.read(integration)["hooks"]["Stop"]
        self.assertEqual(repaired[1], groups[1])
        self.assertEqual(integration.status(), hooks.IntegrationStatus.INSTALLED)
        self.assertFalse(integration.apply())

    def test_claude_windows_exec_hook_preserves_paths_with_spaces_apostrophes_and_korean(self):
        import os
        if os.name != "nt":
            self.skipTest("Windows command layout")

        directory = self.root / "배포 및 개발's folder"
        directory.mkdir()
        hook_script = directory / hooks.HOOK_SCRIPT
        hook_script.touch()
        python = directory / "python.exe"
        python.touch()
        self.runner.return_value = (python, hook_script)
        existing = {"type": "command", "command": "other.exe", "args": ["--own-flag"]}
        integration = self.integration("claude", {"hooks": {"Stop": [{"hooks": [existing]}]}})
        self.assertTrue(integration.apply())
        installed = self.read(integration)
        handler = installed["hooks"]["Stop"][1]["hooks"][0]
        self.assertEqual(handler["command"], str(python))
        self.assertEqual(handler["args"], ["-B", str(hook_script), "claude"])
        self.assertEqual(handler["onFailure"], "continue")
        self.assertTrue(hooks._owns(installed["statusLine"], "claude", statusline=True))
        self.assertEqual(integration.status(), hooks.IntegrationStatus.INSTALLED)
        self.assertTrue(integration.apply(remove=True))
        self.assertEqual(self.read(integration), {"hooks": {"Stop": [{"hooks": [existing]}]}})

    def test_posix_provider_install_repair_and_remove(self):
        import os
        import shlex
        from types import SimpleNamespace

        folder = self.root / "한글 project with 'apostrophe'"
        folder.mkdir()
        python = folder / "python3"
        script = folder / hooks.HOOK_SCRIPT
        python.touch()
        script.touch()
        self.runner.return_value = (python, script)
        foreign = {"type": "command", "command": "another-hook"}
        statusline = {"type": "command", "command": "user-statusline"}
        for provider in ("codex", "claude", "antigravity"):
            with self.subTest(provider=provider), patch.object(
                hooks, "os", SimpleNamespace(name="posix", path=os.path, link=os.link),
            ):
                extra = {"statusLine": statusline} if provider == "claude" else {}
                existing = {"hooks": {"Stop": [{"hooks": [foreign]}]}, **extra}
                if provider == "antigravity":
                    existing = {"existing-hook": {"Stop": [foreign]}}
                integration = self.integration(provider, existing)
                self.assertTrue(integration.apply())
                data = self.read(integration)
                if provider == "antigravity":
                    installed = data[hooks.ANTIGRAVITY_GROUP]["Stop"][0]
                else:
                    installed = data["hooks"]["Stop"][-1]["hooks"][0]
                self.assertEqual(shlex.split(installed["command"]), [python.as_posix(), "-B", script.as_posix(), provider])
                self.assertFalse(integration.apply())
                installed["timeout"] = 99
                integration.path.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(integration.status(), hooks.IntegrationStatus.REPAIR_NEEDED)
                self.assertTrue(integration.apply())
                self.assertTrue(integration.apply(remove=True))
                self.assertEqual(self.read(integration), existing)

    def test_claude_starts_turn_and_registers_tool_before_background_completion(self):
        integration = self.integration("claude")
        self.assertTrue(integration.apply())
        events = self.read(integration)["hooks"]
        self.assertFalse(events["UserPromptSubmit"][0]["hooks"][0].get("async"))
        self.assertFalse(events["PreToolUse"][0]["hooks"][0].get("async"))
        self.assertTrue(events["PostToolUse"][0]["hooks"][0].get("async"))
        self.assertIn("PostToolUseFailure", events)
        self.assertIn("StopFailure", events)

    def test_concurrent_creation_never_replaces_external_settings(self):
        integration = self.integration("codex")
        external = b'{"theme": "changed"}'
        publish = hooks._publish_new

        def competing_creation(temporary, path):
            path.write_bytes(external)
            publish(temporary, path)

        with patch.object(hooks, "_publish_new", side_effect=competing_creation):
            with self.assertRaisesRegex(OSError, "다시 시도"):
                integration.apply()
        self.assertEqual(integration.path.read_bytes(), external)
        self.assertTrue(integration.apply())
        self.assertEqual(self.read(integration)["theme"], "changed")

    def test_edit_in_final_replace_window_is_restored_and_backed_up(self):
        integration = self.integration("codex", {"theme": "before"})
        external = b'{"theme": "changed", "unrelated": [1, 2]}'
        replace_with_backup = hooks._replace_with_backup

        def competing_edit(temporary, path, backup):
            if not list(self.root.glob("*.bak")):
                path.write_bytes(external)
            replace_with_backup(temporary, path, backup)

        with patch.object(hooks, "_replace_with_backup", side_effect=competing_edit):
            with self.assertRaisesRegex(OSError, "동시 저장"):
                integration.apply()
        self.assertEqual(integration.path.read_bytes(), external)
        self.assertEqual([path.read_bytes() for path in self.root.glob("*.bak")], [external])
        self.assertTrue(integration.apply())
        self.assertEqual(self.read(integration)["unrelated"], [1, 2])

    def test_hook_format_errors_are_localized_without_rewriting_settings(self):
        integration = self.integration("codex", {"hooks": "invalid"})
        original = integration.path.read_bytes()
        with self.assertRaises(ValueError) as raised:
            integration.apply()
        self.assertEqual(error_text("en", raised.exception), "Check the existing hooks configuration format.")
        self.assertEqual(error_text("ko", raised.exception), "기존 hooks 설정 형식을 확인해주세요.")
        self.assertEqual(integration.path.read_bytes(), original)

    def test_invalid_or_duplicate_json_is_preserved(self):
        integration = self.integration("codex")
        for invalid in (b"{ broken", b'{"hooks": {}, "hooks": {}}'):
            with self.subTest(invalid=invalid):
                integration.path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    integration.apply()
                self.assertEqual(integration.path.read_bytes(), invalid)
        self.assertEqual(list(self.root.glob("*.bak")), [])
