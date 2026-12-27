#!/usr/bin/env python3
"""Agent endpoint registry, probing, and CESAR-style role routing.

Eva supports multiple inference endpoints for agents. The router probes
every configured endpoint and assigns one per agent role (production,
assurance, backburner) using the CESAR recorded lane matrix. Every stand-in
must be disclosed; a failed probe must never receive work.
"""
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from bridge import agent_endpoints as ae


def endpoint(label, base, model="m", lane="", enabled=True, api_key=""):
    return {"label": label, "base_url": base, "model": model,
            "lane": lane, "enabled": enabled, "api_key": api_key}


LOCAL = "http://127.0.0.1:8080/v1"
R3080 = "http://192.168.1.10:8080/v1"
R2060 = "http://192.168.1.11:8080/v1"


def statuses(*available):
    """Build a probe-status map where only the named labels are available."""
    result = {}
    for item in ae.normalize_endpoints([
        endpoint("local-rtx5070", LOCAL), endpoint("remote-rtx3080", R3080),
        endpoint("remote-rtx2060", R2060),
    ]):
        result[item["id"]] = {"status": "available" if item["label"] in available else "unreachable",
                              "listed": [item["model"]]}
    return result


class LaneInferenceTests(unittest.TestCase):
    def test_lanes_are_inferred_from_labels(self):
        endpoints = ae.normalize_endpoints([
            endpoint("My local 5070 box", LOCAL),
            endpoint("Strata remote 3080", R3080),
            endpoint("old 2060 rig", R2060),
            endpoint("misc lab endpoint", "http://192.168.1.20:8080/v1"),
        ])
        self.assertEqual([ae.lane_of(item) for item in endpoints],
                         ["local", "3080", "2060", None])

    def test_explicit_lane_wins(self):
        item = ae.normalize_endpoint(endpoint("weird name", LOCAL, lane="3080"))
        self.assertEqual(ae.lane_of(item), "3080")


class RoutingMatrixTests(unittest.TestCase):
    """The CESAR recorded availability matrix, adapted to Eva agent roles."""

    def test_all_lanes_up(self):
        result = ae.recommended_routing(
            ae.normalize_endpoints([endpoint("local-rtx5070", LOCAL),
                                    endpoint("remote-rtx3080", R3080),
                                    endpoint("remote-rtx2060", R2060)]),
            statuses("local-rtx5070", "remote-rtx3080", "remote-rtx2060"))
        routing = result["routing"]
        self.assertEqual(routing["production"]["label"], "local-rtx5070")
        self.assertEqual(routing["assurance"]["label"], "remote-rtx3080")
        self.assertEqual(routing["backburner"]["label"], "remote-rtx2060")
        self.assertFalse(routing["production"]["substituted"])
        self.assertFalse(routing["assurance"]["substituted"])

    def test_missing_2060_backburner_substitutes_with_disclosure(self):
        result = ae.recommended_routing(
            ae.normalize_endpoints([endpoint("local-rtx5070", LOCAL),
                                    endpoint("remote-rtx3080", R3080)]),
            statuses("local-rtx5070", "remote-rtx3080"))
        backburner = result["routing"]["backburner"]
        self.assertEqual(backburner["label"], "remote-rtx3080")
        self.assertTrue(backburner["substituted"])
        self.assertIn("stands in", backburner["reason"])
        # Assurance still prefers the 3080 lane without substitution.
        self.assertFalse(result["routing"]["assurance"]["substituted"])

    def test_local_only_collapses_every_role_onto_local(self):
        result = ae.recommended_routing(
            ae.normalize_endpoints([endpoint("local-rtx5070", LOCAL)]),
            statuses("local-rtx5070"))
        for role in ("production", "assurance", "backburner"):
            choice = result["routing"][role]
            self.assertEqual(choice["label"], "local-rtx5070")
            self.assertEqual(choice["base_url"], LOCAL)

    def test_nothing_available_leaves_roles_empty_with_notes(self):
        result = ae.recommended_routing(
            ae.normalize_endpoints([endpoint("local-rtx5070", LOCAL),
                                    endpoint("remote-rtx3080", R3080)]),
            statuses())
        for role in ("production", "assurance", "backburner"):
            self.assertEqual(result["routing"][role]["endpoint_id"], "")
        self.assertTrue(any("local-rtx5070" in note for note in result["notes"]))

    def test_unlaned_endpoint_remains_usable_and_disclosed(self):
        endpoints = ae.normalize_endpoints([endpoint("misc lab", "http://192.168.1.20:8080/v1")])
        result = ae.recommended_routing(
            endpoints, {endpoints[0]["id"]: {"status": "available", "listed": ["m"]}})
        # ids are content-derived; find the single routed entry
        production = result["routing"]["production"]
        self.assertEqual(production["label"], "misc lab")
        choice = result["routing"]["backburner"]
        self.assertEqual(choice["label"], "misc lab")
        self.assertTrue(choice["substituted"])

    def test_route_agent_returns_full_endpoint(self):
        endpoints = ae.normalize_endpoints([endpoint("remote-rtx3080", R3080)])
        chosen, reason = ae.route_agent("production", endpoints,
                                        statuses("remote-rtx3080"))
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["base_url"], R3080)
        missing, why = ae.route_agent("production", [], {})
        self.assertIsNone(missing)
        self.assertIn("no available endpoint", why)


class RegistryTests(unittest.TestCase):
    def test_normalization_rejects_bad_entries(self):
        with self.assertRaises(ae.EndpointError):
            ae.normalize_endpoints([endpoint("bad url", "ftp://example.com")])
        with self.assertRaises(ae.EndpointError):
            ae.normalize_endpoints([endpoint("", LOCAL)])
        with self.assertRaises(ae.EndpointError):
            ae.normalize_endpoints([endpoint("dup", LOCAL), endpoint("dup", R3080)])
        with self.assertRaises(ae.EndpointError):
            ae.normalize_endpoints([endpoint("n" + str(i), LOCAL) for i in range(9)])

    def test_ids_are_stable_and_enabled_defaults_true(self):
        first = ae.normalize_endpoints([endpoint("a", LOCAL)])[0]
        second = ae.normalize_endpoints([endpoint("a", LOCAL)])[0]
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(first["enabled"])
        explicit = ae.normalize_endpoint(endpoint("a", LOCAL, enabled=False))
        self.assertFalse(explicit["enabled"])

    def test_masking_never_leaks_the_full_key(self):
        item = ae.normalize_endpoint(endpoint("a", LOCAL, api_key="sk-strata-secret-key-value"))
        record = ae.mask_endpoint(item, {"status": "available", "listed": ["m"]})
        self.assertNotIn("sk-strata-secret-key-value", json.dumps(record))
        self.assertTrue(record["has_api_key"])
        self.assertTrue(record["api_key"].endswith("alue"))

    def test_seed_from_primary_endpoint(self):
        prefs = {"lmstudio_base_url": LOCAL, "lmstudio_model": "qwen"}
        written = {}
        with patch.object(ae, "_load_client_prefs", lambda: dict(prefs)), \
                patch.object(ae, "_read_stored", lambda: None), \
                patch.object(ae, "_write_stored",
                             lambda endpoints: written.update(list=endpoints)):
            endpoints = ae.load_endpoints()
        self.assertEqual(len(endpoints), 1)
        self.assertEqual(endpoints[0]["base_url"], LOCAL)
        self.assertEqual(written["list"][0]["model"], "qwen")

    def test_registry_file_round_trip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "agent_endpoints.json")
            with patch.object(ae, "_ENDPOINTS_PATH", path), \
                    patch.object(ae, "_load_client_prefs", lambda: {}):
                self.assertEqual(ae.load_endpoints(), [])
                endpoints = ae.normalize_endpoints([
                    endpoint("local box", LOCAL, api_key="sk-secret-value"),
                    endpoint("remote 3080", R3080),
                ])
                ae.save_endpoints(endpoints)
                loaded = ae.load_endpoints()
            self.assertEqual([item["label"] for item in loaded], ["local box", "remote 3080"])
            self.assertEqual(loaded[0]["api_key"], "sk-secret-value")
            mode = os.stat(path).st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_provider_config_and_auto_detection(self):
        item = ae.normalize_endpoint(endpoint("local", LOCAL))
        config = ae.provider_config_for(item)
        self.assertEqual(config, {"base_url": LOCAL, "model": "m", "max_tokens": 16384})
        self.assertTrue(ae.is_auto_config({}))
        self.assertTrue(ae.is_auto_config({"auto": True}))
        self.assertTrue(ae.is_auto_config({"base_url": "  "}))
        self.assertFalse(ae.is_auto_config({"base_url": LOCAL}))


class _FakeResponse:
    def __init__(self, body, status=200):
        self._body = body
        self.status = status

    def read(self, limit):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _fake_opener(handler):
    class _Opener:
        def open(self, request, timeout=None):
            return handler(request)
    return _Opener()


class ProbeTests(unittest.TestCase):
    def _probe(self, handler, item):
        with patch.object(ae.urllib.request, "build_opener",
                          lambda *a, **k: _fake_opener(handler)):
            return ae.probe_endpoint(ae.normalize_endpoint(item))

    def test_available_when_pinned_model_is_listed(self):
        body = json.dumps({"data": [{"id": "other"}, {"id": "m"}]}).encode()
        result = self._probe(lambda request: _FakeResponse(body), endpoint("a", LOCAL))
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["listed"], ["other", "m"])

    def test_model_not_listed_reports_served_models(self):
        body = json.dumps({"data": [{"id": "different-model"}]}).encode()
        result = self._probe(lambda request: _FakeResponse(body), endpoint("a", LOCAL))
        self.assertEqual(result["status"], "model not listed")
        self.assertEqual(result["listed"], ["different-model"])

    def test_http_error_and_unreachable(self):
        def denied(request):
            raise urllib.error.HTTPError("http://url", 401, "Unauthorized", {}, io.BytesIO(b""))
        self.assertEqual(self._probe(denied, endpoint("a", LOCAL))["status"], "http 401")

        def dead(request):
            raise OSError("connection refused")
        self.assertEqual(self._probe(dead, endpoint("a", LOCAL))["status"], "unreachable")

    def test_disabled_endpoint_is_not_probed(self):
        item = ae.normalize_endpoint(endpoint("a", LOCAL, enabled=False))
        self.assertEqual(ae.probe_endpoint(item)["status"], "disabled")


if __name__ == "__main__":
    unittest.main()