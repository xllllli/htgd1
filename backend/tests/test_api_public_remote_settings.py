from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import socket
import sys

from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backend.api_public as api_public


def test_remote_settings_helpers_are_defined_once() -> None:
    source = Path(api_public.__file__).read_text(encoding="utf-8")
    assert source.count("def _normalize_remote_base_url(") == 1
    assert source.count("def _normalize_remote_settings_payload(") == 1


@pytest.fixture(autouse=True)
def _isolate_remote_settings(monkeypatch: pytest.MonkeyPatch):
    original_remote_settings = deepcopy(api_public.DATA_STORE["remote_settings"])
    original_sessions = deepcopy(api_public.LOCAL_AUTH_SESSIONS)
    original_remote_base_url = api_public.REMOTE_BASE_URL
    original_remote_token = api_public.REMOTE_TOKEN

    async def _passthrough_license(request, call_next):
        return await call_next(request)

    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {"remote_base_url": "", "last_verified_at": "", "last_verified_ip": "", "excluded_candidate_ips": []}
        ),
    )
    api_public.LOCAL_AUTH_SESSIONS.clear()
    api_public.REMOTE_TOKEN = None
    monkeypatch.setattr(api_public, "_init_data_store", lambda: None)
    monkeypatch.setattr(api_public, "_write_json", lambda path, payload: None)
    monkeypatch.setattr(api_public, "enforce_license_request", _passthrough_license)
    yield
    api_public.DATA_STORE["remote_settings"] = original_remote_settings
    api_public.LOCAL_AUTH_SESSIONS.clear()
    api_public.LOCAL_AUTH_SESSIONS.update(original_sessions)
    api_public.REMOTE_BASE_URL = original_remote_base_url
    api_public.REMOTE_TOKEN = original_remote_token

def test_remote_bootstrap_candidates_exclude_loopback_and_dedupe(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_psutil = SimpleNamespace(
        net_if_addrs=lambda: {
            "lo": [SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")],
            "eth0": [
                SimpleNamespace(family=socket.AF_INET, address="192.168.2.159"),
                SimpleNamespace(family=socket.AF_INET, address="192.168.2.159"),
            ],
            "eth1": [SimpleNamespace(family=socket.AF_INET, address="12.12.2.51")],
        }
    )
    monkeypatch.setattr(api_public, "psutil", fake_psutil)

    assert api_public._remote_bootstrap_candidates() == [
        {"interface": "eth0", "ip": "192.168.2.159"},
        {"interface": "eth1", "ip": "12.12.2.51"},
    ]


def test_remote_bootstrap_candidates_respect_excluded_candidate_ips(monkeypatch: pytest.MonkeyPatch) -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": ["212.218.2.1"],
            }
        ),
    )
    fake_psutil = SimpleNamespace(
        net_if_addrs=lambda: {
            "eth0": [SimpleNamespace(family=socket.AF_INET, address="192.168.3.159")],
            "eth1": [SimpleNamespace(family=socket.AF_INET, address="12.12.2.51")],
            "eth2": [SimpleNamespace(family=socket.AF_INET, address="212.218.2.1")],
        }
    )
    monkeypatch.setattr(api_public, "psutil", fake_psutil)

    assert api_public._remote_bootstrap_candidates() == [
        {"interface": "eth0", "ip": "192.168.3.159"},
        {"interface": "eth1", "ip": "12.12.2.51"},
    ]


def test_auth_remote_bootstrap_returns_suggested_remote_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        api_public,
        "psutil",
        SimpleNamespace(
            net_if_addrs=lambda: {
                "eth0": [SimpleNamespace(family=socket.AF_INET, address="192.168.2.159")],
            }
        ),
    )

    with TestClient(api_public.app) as client:
        response = client.get("/auth/remote-bootstrap")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["saved_remote_base_url"] == ""
    assert data["candidates"] == [{"interface": "eth0", "ip": "192.168.2.159"}]
    assert data["suggested_remote_base_urls"] == ["http://192.168.2.159:99/api"]
    assert data["excluded_candidate_ips"] == []


def test_remote_settings_management_routes_are_not_exposed() -> None:
    routes = {
        (path, tuple(sorted(methods)))
        for path, methods in (
            (getattr(route, "path", ""), getattr(route, "methods", set()))
            for route in api_public.app.routes
        )
    }

    assert ("/data/remote_settings", ("GET",)) not in routes
    assert ("/data/remote_settings", ("PUT",)) not in routes


def test_auth_login_uses_explicit_remote_base_url_and_persists_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: dict[str, str] = {}

    def fake_remote_request(method: str, path: str, **kwargs):
        recorded["method"] = method
        recorded["path"] = path
        recorded["remote_base_url"] = kwargs.get("remote_base_url") or ""
        return {"token": "remote-token-1"}

    monkeypatch.setattr(api_public, "_remote_request", fake_remote_request)
    monkeypatch.setattr(api_public, "_verify_and_record_remote_server", lambda token, remote_base_url: None)

    with TestClient(api_public.app) as client:
        response = client.post(
            "/auth/login",
            json={
                "username": "admin",
                "password": "123456",
                "remote_base_url": "http://192.168.2.159:99/api",
            },
        )

    assert response.status_code == 200
    assert recorded == {
        "method": "POST",
        "path": "/authorizations",
        "remote_base_url": "http://192.168.2.159:99/api",
    }
    assert api_public._load_remote_settings_payload()["remote_base_url"] == "http://192.168.2.159:99/api"


def test_auth_token_login_does_not_persist_remote_base_url_but_keeps_session_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved_remote_base_url = "http://117.40.88.155:99/api"
    incoming_remote_base_url = "http://192.168.2.159:99/api"
    recorded_calls: list[tuple[str, str, str]] = []

    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": saved_remote_base_url,
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )

    def fake_remote_request_with_explicit_token(method: str, path: str, remote_token, remote_base_url=None, params=None):
        recorded_calls.append((method, path, remote_base_url or ""))
        if path == "/server/serverstate":
            return {"data": [{"ip": "192.168.2.1"}]}
        return {"data": []}

    monkeypatch.setattr(api_public, "_remote_request_with_explicit_token", fake_remote_request_with_explicit_token)

    with TestClient(api_public.app) as client:
        response = client.post(
            "/auth/token-login",
            json={
                "token": "remote-token-1",
                "remote_base_url": incoming_remote_base_url,
            },
        )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["remote_base_url"] == incoming_remote_base_url
    session = api_public.LOCAL_AUTH_SESSIONS[payload["token"]]
    assert session["remote_base_url"] == incoming_remote_base_url
    assert recorded_calls == [
        ("GET", "/terminal/terzone", incoming_remote_base_url),
        ("GET", "/server/serverstate", incoming_remote_base_url),
    ]
    stored = api_public._load_remote_settings_payload()
    assert stored["remote_base_url"] == saved_remote_base_url
    assert stored["last_verified_ip"] == "192.168.2.1"
    assert stored["last_verified_at"]


def test_submit_with_current_remote_token_propagates_remote_base_url_into_worker() -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://117.40.88.155:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    reset_base_url = api_public.CURRENT_REMOTE_BASE_URL.set("http://192.168.2.159:99/api")
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = api_public._submit_with_current_remote_token(executor, api_public._resolve_remote_base_url)
            assert future.result() == "http://192.168.2.159:99/api"
    finally:
        api_public.CURRENT_REMOTE_BASE_URL.reset(reset_base_url)


def test_fetch_remote_schedule_payload_keeps_session_remote_base_url_inside_parallel_schedule_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://117.40.88.155:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    recorded_urls: list[str] = []

    monkeypatch.setattr(
        api_public,
        "_remote_fetch_schedule_sources",
        lambda force=False: [[{"sechename": "早操"}, {"sechename": "眼保健操"}]],
    )
    monkeypatch.setattr(api_public, "_remote_schedule_names", lambda: [])
    monkeypatch.setattr(api_public, "_remote_media_lookup", lambda: {})
    monkeypatch.setattr(api_public, "_remote_terminal_lookup", lambda: {})
    monkeypatch.setattr(api_public, "_fetch_remote_taskinfo_list", lambda kind, task_type: [])

    def fake_remote_fetch_schedule_tasks(schedule_name: str) -> list:
        del schedule_name
        recorded_urls.append(api_public._resolve_remote_base_url())
        return []

    monkeypatch.setattr(api_public, "_remote_fetch_schedule_tasks", fake_remote_fetch_schedule_tasks)

    reset_base_url = api_public.CURRENT_REMOTE_BASE_URL.set("http://192.168.2.159:99/api")
    try:
        payload = api_public._fetch_remote_schedule_payload(force=True)
    finally:
        api_public.CURRENT_REMOTE_BASE_URL.reset(reset_base_url)

    assert [item["schedule_name"] for item in payload["schedules"]] == ["早操", "眼保健操"]
    assert recorded_urls == [
        "http://192.168.2.159:99/api",
        "http://192.168.2.159:99/api",
    ]


def test_resolve_remote_base_url_prefers_saved_value_before_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://192.168.2.159:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    monkeypatch.setattr(api_public, "REMOTE_BASE_URL", "http://117.40.88.155:99/api")

    assert api_public._resolve_remote_base_url() == "http://192.168.2.159:99/api"


def test_verify_and_record_remote_server_updates_verification_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        api_public,
        "_remote_request_with_explicit_token",
        lambda method, path, remote_token, remote_base_url=None, params=None: {
            "data": [{"ip": "192.168.2.1"}]
        },
    )

    api_public._verify_and_record_remote_server("remote-token-2", "http://192.168.2.159:99/api")

    payload = api_public._load_remote_settings_payload()
    assert payload["remote_base_url"] == "http://192.168.2.159:99/api"
    assert payload["last_verified_ip"] == "192.168.2.1"
    assert payload["last_verified_at"]


def test_verify_and_record_remote_server_preserves_saved_remote_base_url_when_not_persisting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://117.40.88.155:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    monkeypatch.setattr(
        api_public,
        "_remote_request_with_explicit_token",
        lambda method, path, remote_token, remote_base_url=None, params=None: {
            "data": [{"ip": "192.168.2.1"}]
        },
    )

    api_public._verify_and_record_remote_server(
        "remote-token-2",
        "http://192.168.2.159:99/api",
        persist_remote_base_url=False,
    )

    payload = api_public._load_remote_settings_payload()
    assert payload["remote_base_url"] == "http://117.40.88.155:99/api"
    assert payload["last_verified_ip"] == "192.168.2.1"
    assert payload["last_verified_at"]


def test_verify_and_record_remote_server_keeps_remote_base_url_empty_when_not_persisting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        api_public,
        "_remote_request_with_explicit_token",
        lambda method, path, remote_token, remote_base_url=None, params=None: {
            "data": [{"ip": "192.168.2.1"}]
        },
    )

    api_public._verify_and_record_remote_server(
        "remote-token-3",
        "http://192.168.2.159:99/api",
        persist_remote_base_url=False,
    )

    payload = api_public._load_remote_settings_payload()
    assert payload["remote_base_url"] == ""
    assert payload["last_verified_ip"] == "192.168.2.1"
    assert payload["last_verified_at"]


def test_sync_data_route_prefers_session_remote_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://117.40.88.155:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    recorded: dict[str, str] = {}

    def fake_sync_remote_data(force: bool = False, keys=None):
        del force, keys
        recorded["remote_base_url"] = api_public._resolve_remote_base_url()
        return {"broadcast_schedules": False}

    monkeypatch.setattr(api_public, "_sync_remote_data", fake_sync_remote_data)
    monkeypatch.setattr(api_public, "_reload_engine_assets", lambda: None)

    session = api_public._create_local_session(
        "remote-token-4",
        "Token User",
        "token",
        remote_base_url="http://192.168.2.159:99/api",
    )

    with TestClient(api_public.app) as client:
        response = client.post(
            "/admin/sync_data?repair_catalog=false",
            headers={"X-Token": session["token"]},
        )

    assert response.status_code == 200
    assert recorded["remote_base_url"] == "http://192.168.2.159:99/api"


def test_remote_request_does_not_raise_when_logging_remote_base_url_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"data":[]}'

        def getcode(self) -> int:
            return 200

    def fake_urlopen(request, timeout=None):
        recorded["url"] = request.full_url
        recorded["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(api_public.urllib.request, "urlopen", fake_urlopen)

    payload = api_public._remote_request(
        "GET",
        "/terminal/terzone",
        include_auth=False,
        remote_base_url="http://192.168.2.159:99/api",
    )

    assert payload == {"data": []}
    assert recorded["url"] == "http://192.168.2.159:99/api/terminal/terzone"


def test_remote_request_prefers_session_remote_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://117.40.88.155:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    recorded: dict[str, object] = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"data":[]}'

        def getcode(self) -> int:
            return 200

    def fake_urlopen(request, timeout=None):
        recorded["url"] = request.full_url
        recorded["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(api_public.urllib.request, "urlopen", fake_urlopen)

    reset_base_url = api_public.CURRENT_REMOTE_BASE_URL.set("http://192.168.2.159:99/api")
    try:
        payload = api_public._remote_request(
            "GET",
            "/terminal/terzone",
            include_auth=False,
        )
    finally:
        api_public.CURRENT_REMOTE_BASE_URL.reset(reset_base_url)

    assert payload == {"data": []}
    assert recorded["url"] == "http://192.168.2.159:99/api/terminal/terzone"


def test_all_terminal_data_route_keeps_session_remote_base_url_in_parallel_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://117.40.88.155:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    recorded_urls: list[str] = []

    def fake_remote_terzone_cached(force: bool = False):
        del force
        recorded_urls.append(api_public._resolve_remote_base_url())
        return {"data": [{"id": "zone-1"}, {"id": "zone-2"}]}

    def fake_remote_terminalinfo_payload(force: bool = False):
        del force
        recorded_urls.append(api_public._resolve_remote_base_url())
        return {"data": []}

    def fake_remote_zoneterminal_cached(zone_id: str, force: bool = False):
        del zone_id, force
        recorded_urls.append(api_public._resolve_remote_base_url())
        return {"data": []}

    monkeypatch.setattr(api_public, "_remote_terzone_cached", fake_remote_terzone_cached)
    monkeypatch.setattr(api_public, "_remote_terminalinfo_payload", fake_remote_terminalinfo_payload)
    monkeypatch.setattr(api_public, "_remote_zoneterminal_cached", fake_remote_zoneterminal_cached)

    session = api_public._create_local_session(
        "remote-token-5",
        "Token User",
        "token",
        remote_base_url="http://192.168.2.159:99/api",
    )

    with TestClient(api_public.app) as client:
        response = client.get(
            "/terminal/alldata",
            headers={"X-Token": session["token"]},
        )

    assert response.status_code == 200
    assert recorded_urls == [
        "http://192.168.2.159:99/api",
        "http://192.168.2.159:99/api",
        "http://192.168.2.159:99/api",
        "http://192.168.2.159:99/api",
    ]
