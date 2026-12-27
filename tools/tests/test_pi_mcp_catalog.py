#!/usr/bin/env python3
"""Pi MCP catalog budget contracts for the SI local tool path.

Regression: with a tool-heavy server (e.g. github-mcp-server's 50 large tool
specs) configured before the local eva-web-search server, the 64 KiB catalog
budget used to be consumed entirely by the first server, so
required_mcp_tools() found no web_search/web_search_news and every
tool-required SI-Pi turn failed with "This request needs a matching local
MCP tool, but none is available to Pi."
"""
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from bridge.pi_runtime import _mcp_catalog, required_mcp_tools

BUDGET = 65536


def _tool(name, description, schema_padding=0):
    schema = {"type": "object", "properties": {"query": {"type": "string"}}}
    if schema_padding:
        schema["properties"]["padding"] = {"type": "string", "description": "x" * schema_padding}
    return {"name": name, "description": description, "inputSchema": schema}


def _server(name, tools):
    return SimpleNamespace(name=name, tools=tools, alive=True)


def _manager(servers):
    tool_map = {}
    for server_name, server in servers.items():
        for tool in server.tools:
            tool_map[tool["name"]] = server_name
    return SimpleNamespace(
        servers=servers,
        tool_map=tool_map,
        _tool_map=tool_map,
        alive=True,
    )


class _McpCatalogBudgetTests(unittest.TestCase):
    def test_large_server_does_not_starve_local_web_tools(self):
        # 50 verbose GitHub-style tools first, then the small local web server.
        github_tools = [
            _tool("github_tool_%02d" % index,
                  "Perform a GitHub operation number %d with verbose guidance." % index,
                  schema_padding=200)
            for index in range(50)
        ]
        web_tools = [
            _tool("web_search", "Search the web using DuckDuckGo."),
            _tool("web_fetch", "Fetch a web page and extract readable text."),
            _tool("web_search_news", "Search DuckDuckGo News for recent headlines."),
        ]
        manager = _manager({
            "github-mcp-server": _server("github-mcp-server", github_tools),
            "eva-web-search": _server("eva-web-search", web_tools),
        })

        catalog = _mcp_catalog(manager)
        self.assertIn("eva_mcp__web_search", catalog)
        self.assertIn("eva_mcp__web_search_news", catalog)
        self.assertIn("eva_mcp__web_fetch", catalog)
        self.assertEqual(catalog["eva_mcp__web_search"]["server"], "eva-web-search")
        # The budget guard still holds.
        total = sum(len(json.dumps({key: item[key] for key in ("name", "description", "parameters", "original", "server")},
                                   ensure_ascii=True))
                    for item in catalog.values())
        self.assertLessEqual(total, BUDGET)
        # Every server still contributes at least one tool.
        servers_in_catalog = {item["server"] for item in catalog.values()}
        self.assertIn("github-mcp-server", servers_in_catalog)
        # The SI-Pi gate now finds the news tools.
        self.assertEqual(
            required_mcp_tools("news-search", manager),
            {"eva_mcp__web_search_news", "eva_mcp__web_search"},
        )

    def test_all_tools_fit_without_reordering_loss(self):
        manager = _manager({
            "eva-web-search": _server("eva-web-search", [
                _tool("web_search", "Search the web."),
                _tool("web_search_news", "Search news."),
            ]),
            "computer-use-linux": _server("computer-use-linux", [
                _tool("click", "Click at coordinates."),
                _tool("type", "Type text."),
            ]),
        })
        catalog = _mcp_catalog(manager)
        self.assertEqual(len(catalog), 4)
        self.assertEqual(required_mcp_tools("news-search", manager),
                         {"eva_mcp__web_search_news", "eva_mcp__web_search"})

    def test_dead_server_and_invalid_tools_are_skipped(self):
        dead = _server("dead-server", [_tool("dead_tool", "Never listed.")])
        dead.alive = False
        manager = _manager({
            "eva-web-search": _server("eva-web-search", [
                _tool("web_search", "Search the web."),
                {"name": 42, "inputSchema": {"type": "object"}},
                _tool("no_schema_type", "Missing object type."),
            ]),
            "dead-server": dead,
        })
        manager.servers["eva-web-search"].tools[2]["inputSchema"] = {"type": "array"}
        catalog = _mcp_catalog(manager)
        self.assertEqual(set(catalog), {"eva_mcp__web_search"})
        self.assertNotIn("dead_tool", {item["original"] for item in catalog.values()})

    def test_empty_or_dead_manager_yields_empty_catalog(self):
        self.assertEqual(_mcp_catalog(None), {})
        manager = _manager({"eva-web-search": _server("eva-web-search", [_tool("web_search", "Search.")])})
        manager.alive = False
        self.assertEqual(_mcp_catalog(manager), {})
        self.assertEqual(required_mcp_tools("news-search", manager), set())


class PiPermissionAutoApproveTests(unittest.TestCase):
    """Eva SI turns run with auto-approve so local tool calls are never blocked
    behind a per-call Allow/Reject prompt (the UI sends acp_auto_approve)."""

    def test_auto_approve_allows_without_pending_prompt(self):
        from unittest.mock import patch
        from bridge.pi_runtime import PiPermissionBroker
        with patch("bridge.pi_runtime.audit_event"):
            broker = PiPermissionBroker("turn-test", auto_approve=True)
            self.assertTrue(broker.request_permission(
                "eva_mcp__web_search_news", {"query": "Cuba news", "max_results": 10}))
            self.assertTrue(broker.request_permission("bash", {"command": "ls"}))
        self.assertEqual(broker.list_pending_permissions(), [])

    def test_auto_approve_still_rejects_non_tools_and_oversized_input(self):
        from unittest.mock import patch
        from bridge.pi_runtime import PiPermissionBroker
        with patch("bridge.pi_runtime.audit_event"):
            broker = PiPermissionBroker("turn-test", auto_approve=True)
            self.assertFalse(broker.request_permission("not_a_tool", {"command": "ls"}))
            self.assertFalse(broker.request_permission("bash", {"command": "x" * 9000}))
            self.assertFalse(broker.request_permission("bash", "not-a-dict"))

    def test_manual_approval_still_pends_until_resolved(self):
        import threading
        from bridge.pi_runtime import PiPermissionBroker
        broker = PiPermissionBroker("turn-test", timeout=5)
        outcomes = []
        worker = threading.Thread(target=lambda: outcomes.append(broker.request_permission(
            "eva_mcp__web_search", {"query": "news"})))
        worker.start()
        deadline = time.time() + 3
        pending = []
        while time.time() < deadline and not pending:
            pending = broker.list_pending_permissions()
            time.sleep(0.05)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["tool_kind"], "pi:eva_mcp__web_search")
        self.assertTrue(broker.resolve_permission(pending[0]["id"], "allow"))
        worker.join(timeout=5)
        self.assertEqual(outcomes, [True])

    def test_manual_approval_denies_on_reject(self):
        import threading
        from bridge.pi_runtime import PiPermissionBroker
        broker = PiPermissionBroker("turn-test", timeout=5)
        outcomes = []
        worker = threading.Thread(target=lambda: outcomes.append(broker.request_permission(
            "bash", {"command": "rm -rf /"})))
        worker.start()
        deadline = time.time() + 3
        pending = []
        while time.time() < deadline and not pending:
            pending = broker.list_pending_permissions()
            time.sleep(0.05)
        self.assertTrue(broker.resolve_permission(pending[0]["id"], "reject"))
        worker.join(timeout=5)
        self.assertEqual(outcomes, [False])


if __name__ == "__main__":
    unittest.main()