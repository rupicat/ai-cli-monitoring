"""Verify how the Codex App Server client reads thread metadata."""
import unittest
from unittest.mock import patch

from monitor_app.codex_app_server import CodexAppServer, CodexRpcError


class CodexAppServerTests(unittest.TestCase):
    def test_thread_reads_use_metadata_only_and_distinguish_absence_from_failure(self):
        client = CodexAppServer()
        with patch.object(client, "request", return_value={"thread": {"id": "a", "name": "[PM] 제목"}}) as request:
            self.assertEqual(client.read_thread("a")["name"], "[PM] 제목")
            request.assert_called_once_with("thread/read", {"threadId": "a", "includeTurns": False}, timeout=0.6)
        with patch.object(client, "request", side_effect=CodexRpcError(-32600, "thread not loaded: a")):
            self.assertIsNone(client.read_thread("a"))
        with patch.object(client, "request", side_effect=CodexRpcError(-32600, "configuration failed")):
            with self.assertRaises(CodexRpcError):
                client.read_thread("a")
