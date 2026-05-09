from __future__ import annotations

import json
from pathlib import Path
import sys

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import build_app
import backend.api_public as api_public
from backend.services import license_service


@pytest.fixture
def isolated_license(monkeypatch):
    state_path = Path("license_state.test.json")
    stored = {}

    def fake_read_json_optional(path: Path):
        payload = stored.get(str(path))
        if payload is None:
            return None
        return json.loads(json.dumps(payload, ensure_ascii=False))

    def fake_write_json(path: Path, payload: dict):
        stored[str(path)] = json.loads(json.dumps(payload, ensure_ascii=False))

    monkeypatch.setattr(license_service, "LICENSE_STATE_PATH", state_path)
    monkeypatch.setattr(license_service, "license_enforcement_enabled", lambda: True)
    monkeypatch.setattr(license_service, "get_current_hardware_id", lambda: "HW-TEST-A")
    monkeypatch.setattr(license_service, "read_json_optional", fake_read_json_optional)
    monkeypatch.setattr(license_service, "write_json", fake_write_json)
    monkeypatch.setattr(api_public, "_startup_load_data", lambda: None)
    monkeypatch.delenv("AI_SPEAKER_UNIVERSAL_LICENSE_CODE", raising=False)
    monkeypatch.delenv("AI_SPEAKER_LICENSE_ALLOW_LEGACY_PREM_STATE", raising=False)
    yield state_path, stored


def _client() -> TestClient:
    return TestClient(build_app())


@pytest.mark.parametrize(
    ("info_text", "expected"),
    [
        (
            "success 0",
            {"activated": True, "license_state": "success", "expires_at": None, "error_code": ""},
        ),
        (
            "success 2026-04-20",
            {"activated": True, "license_state": "success", "expires_at": "2026-04-20", "error_code": ""},
        ),
        (
            "expired 2026-04-14",
            {"activated": False, "license_state": "expired", "expires_at": "2026-04-14", "error_code": "expired_code"},
        ),
        (
            "failed",
            {"activated": False, "license_state": "failed", "expires_at": None, "error_code": "register_failed"},
        ),
    ],
)
def test_parse_remote_activation_result_variants(info_text: str, expected: dict) -> None:
    result = license_service._parse_remote_activation_result(info_text)

    assert result["activated"] is expected["activated"]
    assert result["license_state"] == expected["license_state"]
    assert result["expires_at"] == expected["expires_at"]
    assert result["error_code"] == expected["error_code"]


def test_parse_remote_activation_result_rejects_malformed_payload() -> None:
    result = license_service._parse_remote_activation_result("nonsense payload")

    assert result["activated"] is False
    assert result["license_state"] == "failed"
    assert result["error_code"] == "invalid_remote_response"


def test_extract_remote_payload_helpers_handle_missing_fields() -> None:
    assert license_service._extract_remote_machine_code({}) == ""
    assert license_service._extract_remote_info_text({}) == ""


def test_extract_remote_machine_code_supports_registerais_key() -> None:
    payload = {"data": [{"registerais": ["2820126443862306594"]}]}

    assert license_service._extract_remote_machine_code(payload) == "2820126443862306594"


def test_unactivated_instance_blocks_business_routes(isolated_license, monkeypatch) -> None:
    monkeypatch.setattr(
        license_service,
        "remote_request",
        lambda method, path, **kwargs: {"data": [{"registerais": ["MC-TEST-001"]}]},
    )

    with _client() as client:
        status = client.get("/license/status")
        blocked = client.get("/data/assistant_settings")

    assert status.status_code == 200
    assert status.json()["activated"] is False
    assert status.json()["machine_code"] == "MC-TEST-001"
    assert blocked.status_code == 423
    assert blocked.json()["error_code"] == "license_required"


def test_unactivated_instance_allows_runtime_health_routes(isolated_license, monkeypatch) -> None:
    monkeypatch.setattr(
        api_public,
        "readyz",
        lambda: JSONResponse(status_code=200, content={"status": "ready", "service": "ai-speaker-api"}),
    )
    monkeypatch.setattr(
        api_public,
        "get_ops_status",
        lambda: {"status": "ok", "service": "ai-speaker-api"},
    )

    with _client() as client:
        ready = client.get("/readyz")
        ops = client.get("/ops/status")

    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert ops.status_code == 200
    assert ops.json()["status"] == "ok"


def test_license_status_returns_machine_code_before_activation(isolated_license, monkeypatch) -> None:
    monkeypatch.setattr(
        license_service,
        "remote_request",
        lambda method, path, **kwargs: {"data": [{"registerais": ["2677714429328564504"]}]},
    )

    with _client() as client:
        response = client.get("/license/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["activated"] is False
    assert payload["machine_code"] == "2677714429328564504"
    assert payload["license_state"] == "inactive"


def test_license_status_uses_saved_remote_base_url_when_env_is_blank(isolated_license, monkeypatch) -> None:
    recorded: dict[str, str] = {}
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
    monkeypatch.setattr(api_public, "REMOTE_BASE_URL", "")

    def fake_remote_request(method: str, path: str, **kwargs):
        recorded["method"] = method
        recorded["path"] = path
        recorded["remote_base_url"] = str(kwargs.get("remote_base_url") or "")
        return {"data": [{"registerais": ["MC-SAVED-001"]}]}

    monkeypatch.setattr(license_service, "remote_request", fake_remote_request)

    with _client() as client:
        response = client.get("/license/status")

    assert response.status_code == 200
    assert response.json()["machine_code"] == "MC-SAVED-001"
    assert recorded == {
        "method": "GET",
        "path": "/log/registai",
        "remote_base_url": "http://192.168.2.159:99/api",
    }


def test_fetch_machine_code_prefers_session_remote_base_url_over_saved_and_env(isolated_license, monkeypatch) -> None:
    recorded: dict[str, str] = {}
    api_public._store_set(
        "remote_settings",
        api_public._normalize_remote_settings_payload(
            {
                "remote_base_url": "http://10.0.0.8:99/api",
                "last_verified_at": "",
                "last_verified_ip": "",
                "excluded_candidate_ips": [],
            }
        ),
    )
    monkeypatch.setattr(api_public, "REMOTE_BASE_URL", "http://10.0.0.9:99/api")

    def fake_remote_request(method: str, path: str, **kwargs):
        recorded["method"] = method
        recorded["path"] = path
        recorded["remote_base_url"] = str(kwargs.get("remote_base_url") or "")
        return {"data": [{"registerais": ["MC-SESSION-001"]}]}

    monkeypatch.setattr(license_service, "remote_request", fake_remote_request)

    reset_base_url = api_public.CURRENT_REMOTE_BASE_URL.set("http://192.168.3.20:99/api")
    try:
        machine_code = license_service._fetch_machine_code_or_raise()
    finally:
        api_public.CURRENT_REMOTE_BASE_URL.reset(reset_base_url)

    assert machine_code == "MC-SESSION-001"
    assert recorded == {
        "method": "GET",
        "path": "/log/registai",
        "remote_base_url": "http://192.168.3.20:99/api",
    }


def test_activate_license_permanent_success_unlocks_business_routes(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license

    def fake_remote_request(method: str, path: str, **kwargs):
        if method == "GET":
            return {"data": [{"registerais": ["MC-REMOTE-001"]}]}
        assert kwargs["json_body"] == {"code": "REG-OK-0001"}
        return {"data": [{"info": ["success 0"], "state": 0}]}

    monkeypatch.setattr(license_service, "remote_request", fake_remote_request)

    with _client() as client:
        response = client.post("/license/activate", json={"code": "REG-OK-0001"})
        unlocked = client.get("/data/assistant_settings")

    assert response.status_code == 200
    payload = response.json()
    assert payload["activated"] is True
    assert payload["machine_code"] == "MC-REMOTE-001"
    assert payload["license_state"] == "success"
    assert payload["expires_at"] is None
    assert unlocked.status_code == 200

    state_payload = stored[str(state_path)]
    assert state_payload["activated"] is True
    assert state_payload["machine_code"] == "MC-REMOTE-001"
    assert state_payload["last_remote_result"] == "success 0"
    assert "code" not in state_payload or not state_payload["code"]
    assert "bound_code_mask" not in state_payload or not state_payload["bound_code_mask"]


def test_activate_license_dated_success_returns_expiry(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license

    def fake_remote_request(method: str, path: str, **kwargs):
        if method == "GET":
            return {"data": [{"registerais": ["MC-REMOTE-002"]}]}
        return {"data": [{"info": ["success 2026-04-20"], "state": 0}]}

    monkeypatch.setattr(license_service, "remote_request", fake_remote_request)

    with _client() as client:
        response = client.post("/license/activate", json={"code": "REG-TIME-0002"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["activated"] is True
    assert payload["expires_at"] == "2026-04-20"
    assert payload["license_state"] == "success"

    state_payload = stored[str(state_path)]
    assert state_payload["activated"] is True
    assert state_payload["expires_at"] == "2026-04-20"


def test_activate_license_expired_blocks_access_and_persists_state(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license

    def fake_remote_request(method: str, path: str, **kwargs):
        if method == "GET":
            return {"data": [{"registerais": ["MC-REMOTE-003"]}]}
        return {"data": [{"info": ["expired 2026-04-14"], "state": 0}]}

    monkeypatch.setattr(license_service, "remote_request", fake_remote_request)

    with _client() as client:
        response = client.post("/license/activate", json={"code": "REG-EXP-0003"})
        blocked = client.get("/data/assistant_settings")

    assert response.status_code == 200
    payload = response.json()
    assert payload["activated"] is False
    assert payload["license_state"] == "expired"
    assert payload["error_code"] == "expired_code"
    assert payload["expires_at"] == "2026-04-14"
    assert blocked.status_code == 423

    state_payload = stored[str(state_path)]
    assert state_payload["activated"] is False
    assert state_payload["license_state"] == "expired"


def test_activate_license_failed_blocks_access_and_persists_state(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license

    def fake_remote_request(method: str, path: str, **kwargs):
        if method == "GET":
            return {"data": [{"registerais": ["MC-REMOTE-004"]}]}
        return {"data": [{"info": ["failed"], "state": 0}]}

    monkeypatch.setattr(license_service, "remote_request", fake_remote_request)

    with _client() as client:
        response = client.post("/license/activate", json={"code": "REG-FAIL-0004"})
        blocked = client.get("/data/assistant_settings")

    assert response.status_code == 200
    payload = response.json()
    assert payload["activated"] is False
    assert payload["license_state"] == "failed"
    assert payload["error_code"] == "register_failed"
    assert blocked.status_code == 423

    state_payload = stored[str(state_path)]
    assert state_payload["activated"] is False
    assert state_payload["license_state"] == "failed"
    assert state_payload["last_remote_result"] == "failed"


def test_activate_env_controlled_universal_code_succeeds_without_remote_registration(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license

    def should_not_run(*args, **kwargs):
        raise AssertionError("remote_request should not be called for the universal test code")

    monkeypatch.setattr(license_service, "remote_request", should_not_run)
    monkeypatch.setenv("AI_SPEAKER_UNIVERSAL_LICENSE_CODE", "PREM-TEST-2026-0007")

    with _client() as client:
        response = client.post("/license/activate", json={"code": "PREM-TEST-2026-0007"})
        unlocked = client.get("/data/assistant_settings")

    assert response.status_code == 200
    payload = response.json()
    assert payload["activated"] is True
    assert payload["license_state"] == "success"
    assert payload["expires_at"] is None
    assert payload["last_remote_result"] == "success 0"
    assert unlocked.status_code == 200

    state_payload = stored[str(state_path)]
    assert state_payload["activated"] is True
    assert state_payload["last_remote_result"] == "success 0"
    assert state_payload["machine_code"] == "HW-TEST-A"


def test_activate_universal_code_is_disabled_without_env_override(isolated_license, monkeypatch) -> None:
    def fake_remote_request(method: str, path: str, **kwargs):
        if method == "GET":
            return {"data": [{"registerais": ["MC-REMOTE-ENV-001"]}]}
        assert kwargs["json_body"] == {"code": "PREM-TEST-2026-0007"}
        return {"data": [{"info": ["failed"], "state": 0}]}

    monkeypatch.setattr(license_service, "remote_request", fake_remote_request)

    with _client() as client:
        response = client.post("/license/activate", json={"code": "PREM-TEST-2026-0007"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["activated"] is False
    assert payload["license_state"] == "failed"
    assert payload["error_code"] == "register_failed"


def test_expired_local_state_blocks_business_routes_without_remote_check(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license
    stored[str(state_path)] = {
        "activated": True,
        "hardware_id": "MC-LOCAL-005",
        "machine_code": "MC-LOCAL-005",
        "activated_at": "2026-04-01 08:00:00",
        "expires_at": "2026-04-13",
        "license_state": "success",
        "bound_code_mask": "REG-********0005",
    }

    def should_not_run(*args, **kwargs):
        raise AssertionError("remote_request should not be called for expired cached state")

    monkeypatch.setattr(license_service, "remote_request", should_not_run)

    with _client() as client:
        status = client.get("/license/status")
        blocked = client.get("/data/assistant_settings")

    assert status.status_code == 200
    assert status.json()["activated"] is False
    assert status.json()["license_state"] == "expired"
    assert blocked.status_code == 423


def test_legacy_prem_local_state_is_inactive_and_requires_reregistration(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license
    stored[str(state_path)] = {
        "activated": True,
        "hardware_id": "HW-LEGACY-001",
        "activated_at": "2026-04-14 20:45:18",
        "code": "PREM-TEST-2026-0007",
        "bound_code_mask": "PREM***********0007",
        "customer_id": "qa-test",
        "order_id": "demo-007",
    }

    monkeypatch.setattr(
        license_service,
        "remote_request",
        lambda method, path, **kwargs: {"data": [{"registerais": ["2820126443862306594"]}]},
    )

    with _client() as client:
        status = client.get("/license/status")
        blocked = client.get("/data/assistant_settings")

    assert status.status_code == 200
    payload = status.json()
    assert payload["activated"] is False
    assert payload["license_state"] == "inactive"
    assert payload["machine_code"] == "2820126443862306594"
    assert blocked.status_code == 423


def test_legacy_prem_local_state_can_pass_with_explicit_compat_switch(isolated_license, monkeypatch) -> None:
    state_path, stored = isolated_license
    stored[str(state_path)] = {
        "activated": True,
        "hardware_id": "HW-LEGACY-002",
        "activated_at": "2026-04-14 20:45:18",
        "code": "PREM-TEST-2026-0008",
        "bound_code_mask": "PREM***********0008",
        "customer_id": "qa-test",
        "order_id": "demo-008",
    }
    monkeypatch.setenv("AI_SPEAKER_LICENSE_ALLOW_LEGACY_PREM_STATE", "1")
    monkeypatch.setattr(
        license_service,
        "remote_request",
        lambda method, path, **kwargs: {"data": [{"registerais": ["2820126443862306595"]}]},
    )

    with _client() as client:
        status = client.get("/license/status")
        unlocked = client.get("/data/assistant_settings")

    assert status.status_code == 200
    payload = status.json()
    assert payload["activated"] is True
    assert payload["license_state"] == "success"
    assert payload["machine_code"] == "2820126443862306595"
    assert unlocked.status_code == 200
