"""Multiple inference endpoints for Eva agents, with availability probing
and role-based routing adapted from the CESAR model router.

Endpoints are user-configured OpenAI-compatible inference endpoints (LM
Studio / Strata providers). Each endpoint carries a *lane* — inferred from
its label or id using the CESAR lane convention (``local``, ``3080``,
``2060``) or set explicitly. When Eva dispatches an agent without a pinned
endpoint, the router probes every enabled endpoint and assigns one per agent
role using the recorded lane preferences. Every stand-in is disclosed with
a reason; no endpoint is ever used that failed its probe.

Roles and lane preferences (CESAR recorded matrix):
    production  local, 3080, 2060      coding agents doing the primary work
    assurance   3080, local, 2060      review agents, a different card when possible
    backburner  2060, 3080, local      background and goal work
Endpoints whose lane is unknown join the back of every role's queue in
configured order, so they remain usable and disclosed.
"""

import concurrent.futures
import hashlib
import ipaddress
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request

from bridge import config
from bridge.utils import _load_client_prefs, _validate_lmstudio_base_url

MAX_ENDPOINTS = 8
_ENDPOINTS_PATH = os.path.join(config.EVA_CONFIG_DIR, "agent_endpoints.json")
_LABEL_LIMIT = 80
_MODEL_LIMIT = 240
_KEY_LIMIT = 500
_LANE_LIMIT = 40

# CESAR recorded lane preferences per agent role.
ROLE_LANES = {
    "production": ("local", "3080", "2060"),
    "assurance": ("3080", "local", "2060"),
    "backburner": ("2060", "3080", "local"),
}

_PROBE_TIMEOUT = 5
_probe_lock = threading.Lock()


class EndpointError(Exception):
    pass


def lane_of(endpoint):
    """Return the endpoint lane: explicit, inferred from label/id, or None."""
    lane = str(endpoint.get("lane") or "").strip().lower()
    if lane:
        return lane
    haystack = (str(endpoint.get("label") or "") + " " + str(endpoint.get("id") or "")).lower()
    for known in ("local", "3080", "2060"):
        if known in haystack:
            return known
    return None


def _clean_text(value, limit, field):
    if not isinstance(value, str) or not value.strip():
        raise EndpointError(field + " is required.")
    text = " ".join(value.split())
    if len(text) > limit or any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise EndpointError(field + " is invalid.")
    return text


def normalize_endpoint(raw, index=0):
    """Validate and normalize one endpoint entry."""
    if not isinstance(raw, dict):
        raise EndpointError("Endpoint " + str(index + 1) + " is not an object.")
    label = _clean_text(raw.get("label"), _LABEL_LIMIT, "Endpoint label")
    base, error = _validate_lmstudio_base_url(str(raw.get("base_url") or "").strip())
    if error:
        raise EndpointError("Endpoint '" + label + "': " + error)
    model = _clean_text(raw.get("model"), _MODEL_LIMIT, "Endpoint model")
    api_key = raw.get("api_key") or ""
    if not isinstance(api_key, str):
        raise EndpointError("Endpoint '" + label + "': the API key is invalid.")
    api_key = api_key.strip()
    if len(api_key) > _KEY_LIMIT or any(ord(char) < 32 or ord(char) == 127 for char in api_key):
        raise EndpointError("Endpoint '" + label + "': the API key is invalid.")
    lane = raw.get("lane") or ""
    if not isinstance(lane, str):
        raise EndpointError("Endpoint '" + label + "': the lane is invalid.")
    lane = " ".join(lane.split()).lower()
    if len(lane) > _LANE_LIMIT:
        raise EndpointError("Endpoint '" + label + "': the lane is invalid.")
    enabled = raw.get("enabled")
    if not isinstance(enabled, bool):
        enabled = True
    endpoint_id = raw.get("id")
    endpoint_id = endpoint_id.strip() if isinstance(endpoint_id, str) else ""
    if not endpoint_id:
        endpoint_id = "ep-" + hashlib.sha256((base + "\0" + model).encode()).hexdigest()[:10]
    elif len(endpoint_id) > 80 or any(ord(char) < 32 for char in endpoint_id):
        raise EndpointError("Endpoint '" + label + "': the identifier is invalid.")
    return {
        "id": endpoint_id, "label": label, "base_url": base, "model": model,
        "api_key": api_key, "lane": lane, "enabled": enabled,
    }


def normalize_endpoints(raw):
    if not isinstance(raw, list):
        raise EndpointError("Agent endpoints must be a list.")
    if len(raw) > MAX_ENDPOINTS:
        raise EndpointError("At most " + str(MAX_ENDPOINTS) + " agent endpoints are allowed.")
    endpoints = [normalize_endpoint(item, index) for index, item in enumerate(raw)]
    seen = set()
    labels = set()
    for endpoint in endpoints:
        if endpoint["id"] in seen:
            raise EndpointError("Two endpoints share the identifier '" + endpoint["id"] + "'.")
        seen.add(endpoint["id"])
        if endpoint["label"] in labels:
            raise EndpointError("Two endpoints share the label '" + endpoint["label"] + "'.")
        labels.add(endpoint["label"])
    return endpoints


def _seed_endpoints():
    """Build the initial endpoint list from the primary chat endpoint."""
    prefs = _load_client_prefs()
    base = str(prefs.get("lmstudio_base_url") or "").strip()
    model = str(prefs.get("lmstudio_model") or "").strip()
    if not base:
        return []
    try:
        return [normalize_endpoint({
            "label": "Primary (chat)", "base_url": base, "model": model or "local",
            "api_key": "", "enabled": True,
        })]
    except EndpointError:
        return []


def _read_stored():
    """Read the endpoint registry file; None when absent or unreadable."""
    try:
        with open(_ENDPOINTS_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            return data
    except (OSError, ValueError):
        pass
    return None


def _write_stored(endpoints):
    os.makedirs(config.EVA_CONFIG_DIR, mode=0o700, exist_ok=True)
    temporary = _ENDPOINTS_PATH + ".tmp"
    descriptor = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(endpoints, handle)
    os.replace(temporary, _ENDPOINTS_PATH)


def load_endpoints():
    """Return the configured endpoints, seeding from the primary when unset."""
    stored = _read_stored()
    if stored is None:
        seeded = _seed_endpoints()
        if seeded:
            try:
                _write_stored(seeded)
            except OSError:
                pass
        return seeded
    try:
        return normalize_endpoints(stored)
    except EndpointError:
        return _seed_endpoints()


def save_endpoints(endpoints):
    _write_stored(endpoints)
    if _read_stored() != endpoints:
        raise EndpointError("Agent endpoints could not be saved.")
    return endpoints


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def probe_endpoint(endpoint):
    """Probe one endpoint's /models route; return a bounded status record."""
    if endpoint.get("enabled") is not True:
        return {"status": "disabled", "listed": []}
    url = endpoint["base_url"].rstrip("/") + "/models"
    request = urllib.request.Request(url, method="GET")
    if endpoint.get("api_key"):
        request.add_header("Authorization", "Bearer " + endpoint["api_key"])
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=_PROBE_TIMEOUT) as response:
            body = response.read(262145)
            code = response.status
    except urllib.error.HTTPError as error:
        return {"status": "http " + str(error.code), "listed": []}
    except (OSError, ValueError, RecursionError):
        return {"status": "unreachable", "listed": []}
    if code != 200:
        return {"status": "http " + str(code), "listed": []}
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        return {"status": "unreachable", "listed": []}
    listed = []
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        listed = [entry["id"] for entry in payload["data"]
                  if isinstance(entry, dict) and isinstance(entry.get("id"), str)][:8]
    if endpoint["model"] in listed:
        return {"status": "available", "listed": listed}
    return {"status": "model not listed", "listed": listed}


def probe_all(endpoints):
    """Probe every endpoint concurrently; return {id: status record}."""
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(endpoints), 4) or 1) as pool:
        futures = {pool.submit(probe_endpoint, endpoint): endpoint for endpoint in endpoints}
        for future in concurrent.futures.as_completed(futures):
            endpoint = futures[future]
            try:
                results[endpoint["id"]] = future.result()
            except Exception:
                results[endpoint["id"]] = {"status": "unreachable", "listed": []}
    return results


def recommended_routing(endpoints, statuses=None):
    """Suggest a routing per agent role from live availability (CESAR matrix).

    Never returns an endpoint that failed its probe. Every stand-in is
    named with a reason. Roles with no available endpoint carry an empty
    provider and a note.
    """
    if statuses is None:
        statuses = probe_all(endpoints)
    available = [endpoint for endpoint in endpoints
                 if statuses.get(endpoint["id"], {}).get("status") == "available"]
    by_lane = {}
    for endpoint in available:
        by_lane.setdefault(lane_of(endpoint) or "", []).append(endpoint)
    unlaned = [endpoint for endpoint in available if lane_of(endpoint) is None]

    def route(role):
        preference = ROLE_LANES.get(role, ())
        queue = []
        for group_index, lane in enumerate(preference):
            for endpoint in by_lane.get(lane, []):
                queue.append((group_index, endpoint))
        for endpoint in unlaned:
            queue.append((len(preference), endpoint))
        if not queue:
            return None, "no available endpoint for " + role
        group_index, endpoint = queue[0]
        if group_index == 0:
            return endpoint, ""
        head = preference[0] if preference else "preferred lane"
        return endpoint, head + " unavailable; " + endpoint["label"] + " stands in"

    routing = {}
    for role in ROLE_LANES:
        endpoint, reason = route(role)
        routing[role] = {
            "endpoint_id": endpoint["id"] if endpoint else "",
            "label": endpoint["label"] if endpoint else "",
            "base_url": endpoint["base_url"] if endpoint else "",
            "model": endpoint["model"] if endpoint else "",
            "substituted": bool(endpoint) and bool(reason),
            "reason": reason,
        }
    notes = []
    for endpoint in endpoints:
        status = statuses.get(endpoint["id"], {}).get("status", "unreachable")
        if status == "available":
            continue
        listed = statuses.get(endpoint["id"], {}).get("listed") or []
        if status == "model not listed" and listed:
            notes.append(endpoint["label"] + ": serves " + ", ".join(listed)
                         + " instead of " + endpoint["model"])
        else:
            notes.append(endpoint["label"] + ": " + status)
    for role, choice in routing.items():
        if not choice["endpoint_id"]:
            notes.append(role + ": " + choice["reason"])
    return {"routing": routing, "notes": notes}


def route_agent(role, endpoints=None, statuses=None):
    """Return (endpoint, reason) for one agent role, or (None, reason)."""
    if endpoints is None:
        endpoints = load_endpoints()
    result = recommended_routing(endpoints, statuses)["routing"].get(role) or {}
    if not result.get("endpoint_id"):
        return None, result.get("reason") or "no available endpoint"
    for endpoint in endpoints:
        if endpoint["id"] == result["endpoint_id"]:
            return endpoint, result["reason"]
    return None, "routing and endpoint list disagree"


def mask_endpoint(endpoint, status=None):
    """Public view of an endpoint: the API key is never returned in full."""
    api_key = str(endpoint.get("api_key") or "")
    masked = ""
    if api_key:
        masked = "•".join([""] * min(8, max(4, len(api_key) - 4))) + api_key[-4:]
    record = {
        "id": endpoint["id"], "label": endpoint["label"], "base_url": endpoint["base_url"],
        "model": endpoint["model"], "lane": lane_of(endpoint) or "",
        "enabled": endpoint.get("enabled") is True,
        "api_key": masked, "has_api_key": bool(api_key),
    }
    if status is not None:
        record["status"] = status.get("status", "unreachable")
        record["listed_models"] = list(status.get("listed") or [])
    return record


def provider_config_for(endpoint, max_tokens=16384):
    """Build a workspace provider_config from a routed endpoint."""
    return {"base_url": endpoint["base_url"], "model": endpoint["model"],
            "max_tokens": max_tokens}


def is_auto_config(config):
    """True when a provider_config asks Eva to route the endpoint."""
    if not isinstance(config, dict):
        return False
    if config.get("auto") is True:
        return True
    return not str(config.get("base_url") or "").strip()


def restore_masked_keys(endpoints, stored_endpoints):
    """Replace masked API keys with the stored secret for the same endpoint."""
    stored = {item["id"]: item.get("api_key", "") for item in stored_endpoints}
    for endpoint in endpoints:
        if "\u2022" in str(endpoint.get("api_key") or ""):
            endpoint["api_key"] = stored.get(endpoint["id"], "")
    return endpoints


def _is_loopback(base_url):
    host = urllib.parse.urlsplit(base_url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def route_goal_config(endpoints=None, statuses=None, max_tokens=16384):
    """Route automatic goal work: backburner role restricted to loopback.

    Automatic goal rounds run unattended on a schedule, so Eva's existing
    policy keeps them on a loopback endpoint. Returns (provider_config,
    reason); provider_config is None when no loopback endpoint can serve.
    """
    if endpoints is None:
        endpoints = load_endpoints()
    loopback = [item for item in endpoints if _is_loopback(item["base_url"])]
    if not loopback:
        return None, ("Automatic goal work requires a loopback endpoint; add one "
                      "in Settings or pin an endpoint for this goal.")
    if statuses is None:
        statuses = probe_all(loopback)
    chosen, reason = route_agent("backburner", loopback, statuses)
    if chosen is None:
        return None, reason or "no available loopback endpoint"
    return provider_config_for(chosen, max_tokens), reason