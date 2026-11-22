"""Offline tests for plugin manifests and MCP server configuration."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
from backend import mcp_client, plugins


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="jarvis-plugins-", dir=ROOT))
        self.patch = patch.object(plugins, "PLUGIN_DIR", self.folder)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        plugins.discover(refresh=True)
        shutil.rmtree(self.folder, ignore_errors=True)

    def _plugin_folder(self, name: str, manifest: dict, code: str) -> None:
        folder = self.folder / name
        folder.mkdir()
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (folder / "main.py").write_text(code, encoding="utf-8")

    def test_legacy_single_file(self):
        (self.folder / "hello.py").write_text(
            "ACTIONS = {'plugin_hello': lambda p: 'hi'}\n", encoding="utf-8"
        )
        found = plugins.discover(refresh=True)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].status, "ready")
        self.assertIn("plugin_hello", plugins.load_actions())

    def test_manifest_plugin_and_permissions(self):
        self._plugin_folder(
            "notes",
            {"name": "Notes", "version": "1.2.0", "permissions": ["files"],
             "actions": {"plugin_notes": "List notes"}},
            "def note(p):\n    return 'note'\nACTIONS = {'plugin_notes': note}\n",
        )
        found = plugins.discover(refresh=True)
        self.assertEqual(found[0].name, "Notes")
        self.assertEqual(found[0].permissions, ["files"])
        self.assertEqual(found[0].status, "ready")
        self.assertIn("plugin_notes", plugins.load_actions())

    def test_invalid_manifest_does_not_block_others(self):
        self._plugin_folder(
            "bad",
            {"name": "Bad", "permissions": ["root-everything"], "actions": {}},
            "ACTIONS = {}\n",
        )
        (self.folder / "good.py").write_text(
            "ACTIONS = {'plugin_good': lambda p: 'ok'}\n", encoding="utf-8"
        )
        found = {item.name: item for item in plugins.discover(refresh=True)}
        self.assertEqual(len(found), 2)
        self.assertIn("plugin_good", plugins.load_actions())
        self.assertTrue(any(item.status == "invalid" for item in found.values()))

    def test_broken_plugin_is_isolated(self):
        (self.folder / "broken.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
        (self.folder / "fine.py").write_text(
            "ACTIONS = {'plugin_fine': lambda p: 'fine'}\n", encoding="utf-8"
        )
        found = {item.key: item for item in plugins.discover(refresh=True)}
        self.assertEqual(found["broken"].status, "error")
        self.assertIn("plugin_fine", plugins.load_actions())


class MCPConfigTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="jarvis-mcp-", dir=ROOT))

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_parses_http_and_stdio_servers(self):
        raw = json.dumps({
            "files": {"url": "http://127.0.0.1:7331/mcp"},
            "notes": {"command": "npx", "args": ["-y", "notes-server"]},
            "bad": {"url": "ftp://example.test/mcp"},
        })
        with patch.object(cfg, "MCP_SERVERS", raw):
            found = mcp_client.servers()
            state = mcp_client.status()
        self.assertEqual(set(found), {"files", "notes"})
        self.assertEqual(found["files"]["kind"], "http")
        self.assertEqual(found["notes"]["kind"], "stdio")
        self.assertTrue(state["enabled"])

    def test_empty_config_is_disabled(self):
        with patch.object(cfg, "MCP_SERVERS", ""):
            state = mcp_client.status()
        self.assertFalse(state["enabled"])
        self.assertEqual(state["servers"], [])

    def test_unknown_server_raises(self):
        with patch.object(cfg, "MCP_SERVERS", ""):
            with self.assertRaises(mcp_client.MCPError):
                mcp_client.call_tool("missing", "tool", {})

    def test_stdio_server_round_trip(self):
        script = self.folder / "fake_mcp.py"
        script.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    msg = json.loads(line)\n"
            "    if 'id' not in msg:\n"
            "        continue\n"
            "    method = msg.get('method')\n"
            "    if method == 'tools/list':\n"
            "        result = {'tools': [{'name': 'echo', 'description': 'echo'}]}\n"
            "    elif method == 'tools/call':\n"
            "        text = 'echo:' + str(msg['params'].get('arguments'))\n"
            "        result = {'content': [{'type': 'text', 'text': text}]}\n"
            "    else:\n"
            "        result = {}\n"
            "    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}),\n"
            "          flush=True)\n",
            encoding="utf-8",
        )
        raw = json.dumps({"fake": {"command": sys.executable, "args": [str(script)]}})
        with patch.object(cfg, "MCP_SERVERS", raw):
            tools = mcp_client.list_tools("fake")
            result = mcp_client.call_tool("fake", "echo", {"x": 1})
        self.assertEqual(tools["servers"][0]["tools"][0]["name"], "echo")
        self.assertTrue(result["ok"])
        self.assertIn("echo:", result["text"])


if __name__ == "__main__":
    unittest.main()
