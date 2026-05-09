"""Remote-backed license activation and local enforcement helpers."""
from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
import threading
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from backend.config import LICENSE_CODES_PATH, LICENSE_STATE_PATH
from backend.services.data_store import read_json_optional, write_json
from backend.services.remote_client import remote_request
from backend.services.remote_runtime import resolve_remote_base_url_details

HARDWARE_ID_CACHE: Optional[str] = None
HARDWARE_ID_LOCK = threading.Lock()
LICENSE_LOCK = threading.Lock()
LICENSE_REQUIRED_PATHS = frozenset((
    "/license/status",
    "/license/activate",
    "/healthz",
    "/readyz",
    "/ops/status",
    "/auth/session",
    "/auth/login",
    "/auth/logout",
    "/auth/token-login",
))
LICENSE_PUBLIC_PATHS = frozenset(("/", "/index.html", "/favicon.ico"))
LICENSE_PUBLIC_PREFIXES = ("/static/", "/auth/")
HARDWARE_ID_OVERRIDE_ENV = "AI_SPEAKER_HARDWARE_ID"
LICENSE_ENFORCE_ENV = "AI_SPEAKER_LICENSE_ENFORCE"
DEV_AUTH_ENV = "AI_SPEAKER_DEV_AUTH"
UNIVERSAL_LICENSE_CODE_ENV = "AI_SPEAKER_UNIVERSAL_LICENSE_CODE"
LEGACY_PREM_COMPAT_ENV = "AI_SPEAKER_LICENSE_ALLOW_LEGACY_PREM_STATE"
REMOTE_REGISTER_PATH = os.getenv("REMOTE_REGISTER_PATH", "/log/registai").strip() or "/log/registai"
REMOTE_REGISTER_PERMANENT_VALUE = "0"
REMOTE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> date:
    return datetime.now().date()


def _clean_text(value: object) -> str:
    return str(value or "").strip()


def _run_command(args: List[str]) -> str:
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            check=False,
            text=True,
            timeout=5,
        )
    except Exception:
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout or ""


def _split_lines(raw: str) -> List[str]:
    values: List[str] = []
    for line in str(raw or "").splitlines():
        text = line.strip().strip('"').strip("'")
        if not text:
            continue
        lower = text.lower()
        if lower in {"serialnumber", "uniqueid", "uuid"}:
            continue
        values.append(text)
    return values


def _unique_list(values: List[str]) -> List[str]:
    seen = set()
    result: List[str] = []
    for value in values:
        text = _clean_text(value)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _windows_disk_tokens() -> List[str]:
    commands = [
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_DiskDrive | Select-Object -ExpandProperty SerialNumber",
        ],
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_PhysicalMedia | Select-Object -ExpandProperty SerialNumber",
        ],
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "$drive=($env:SystemDrive -replace ':',''); "
            "Get-Volume | Where-Object { $_.DriveLetter -eq $drive } | Select-Object -ExpandProperty UniqueId",
        ],
    ]
    tokens: List[str] = []
    for args in commands:
        tokens.extend(_split_lines(_run_command(args)))
        if tokens:
            break
    return _unique_list(tokens)


def _linux_disk_tokens() -> List[str]:
    candidates = [
        Path("/etc/machine-id"),
        Path("/var/lib/dbus/machine-id"),
        Path("/sys/class/dmi/id/product_uuid"),
    ]
    tokens: List[str] = []
    for path in candidates:
        try:
            if path.exists():
                text = path.read_text(encoding="utf-8", errors="ignore").strip()
                if text:
                    tokens.append(text)
        except Exception:
            continue
    return _unique_list(tokens)


def _darwin_disk_tokens() -> List[str]:
    tokens = _split_lines(_run_command(["system_profiler", "SPHardwareDataType"]))
    filtered = [line for line in tokens if "serial" in line.lower() or "uuid" in line.lower()]
    return _unique_list(filtered or tokens)


def _hardware_seed() -> str:
    override = _clean_text(os.getenv(HARDWARE_ID_OVERRIDE_ENV))
    if override:
        return override
    system = platform.system().lower()
    if system == "windows":
        tokens = _windows_disk_tokens()
    elif system == "linux":
        tokens = _linux_disk_tokens()
    elif system == "darwin":
        tokens = _darwin_disk_tokens()
    else:
        tokens = []
    if not tokens:
        tokens = [
            platform.node(),
            hex(uuid.getnode()),
        ]
    return "|".join(_unique_list(tokens))


def get_current_hardware_id() -> str:
    global HARDWARE_ID_CACHE
    if HARDWARE_ID_CACHE:
        return HARDWARE_ID_CACHE
    with HARDWARE_ID_LOCK:
        if HARDWARE_ID_CACHE:
            return HARDWARE_ID_CACHE
        seed = _hardware_seed()
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest().upper()[:32]
        HARDWARE_ID_CACHE = f"HW-{digest}"
        return HARDWARE_ID_CACHE


def _mask_code(code: object) -> str:
    text = _clean_text(code)
    if not text:
        return ""
    if len(text) <= 4:
        return "*" * len(text)
    if len(text) <= 8:
        return f"{text[:2]}{'*' * (len(text) - 4)}{text[-2:]}"
    return f"{text[:4]}{'*' * (len(text) - 8)}{text[-4:]}"


def _parse_date(value: object) -> Optional[date]:
    text = _clean_text(value)
    if not text or not REMOTE_DATE_RE.match(text):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _normalize_date_text(value: object) -> Optional[str]:
    parsed = _parse_date(value)
    if parsed is None:
        return None
    return parsed.isoformat()


def _is_valid_until(expires_at: object) -> bool:
    parsed = _parse_date(expires_at)
    if parsed is None:
        return True
    return parsed >= _today()


def _status_message(license_state: str, error_code: str, expires_at: Optional[str]) -> str:
    if license_state == "success":
        if expires_at:
            return f"Authorized until {expires_at}."
        return "Authorized permanently."
    if license_state == "expired":
        if expires_at:
            return f"Authorization expired on {expires_at}."
        return "Authorization has expired."
    if error_code == "register_failed" or license_state == "failed":
        return "Authorization code verification failed."
    if error_code == "machine_code_unavailable":
        return "Machine code is unavailable."
    if error_code == "remote_request_failed":
        return "Authorization service is unavailable."
    if error_code == "invalid_remote_response":
        return "Authorization service returned an invalid response."
    return ""


def _legacy_prem_compat_enabled() -> bool:
    return _clean_text(os.getenv(LEGACY_PREM_COMPAT_ENV)) == "1"


def _configured_universal_license_code() -> str:
    return _clean_text(os.getenv(UNIVERSAL_LICENSE_CODE_ENV))


def _looks_like_legacy_prem_state(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    if _clean_text(payload.get("last_remote_result")):
        return False
    explicit_new_fields = (
        _clean_text(payload.get("machine_code")),
        _clean_text(payload.get("license_state")),
        _clean_text(payload.get("expires_at")),
        _clean_text(payload.get("error_code")),
        _clean_text(payload.get("message")),
    )
    if any(explicit_new_fields):
        return False
    legacy_markers = (
        _clean_text(payload.get("code")),
        _clean_text(payload.get("bound_code_mask")),
        _clean_text(payload.get("customer_id")),
        _clean_text(payload.get("order_id")),
    )
    if not any(legacy_markers):
        return False
    # Legacy PREM records stored local activation data without remote POST result tracking.
    return True


def _normalize_license_state(payload: object) -> dict:
    if not isinstance(payload, dict):
        payload = {}
    legacy_prem_state = _looks_like_legacy_prem_state(payload)
    code = _clean_text(payload.get("code"))
    raw_machine_code = _clean_text(payload.get("machine_code"))
    raw_hardware_id = _clean_text(payload.get("hardware_id"))
    machine_code = raw_machine_code
    expires_at = _normalize_date_text(payload.get("expires_at"))
    activated = bool(payload.get("activated")) and (not legacy_prem_state or _legacy_prem_compat_enabled())
    license_state = _clean_text(payload.get("license_state")).lower()
    error_code = _clean_text(payload.get("error_code")).lower()
    if activated and expires_at and not _is_valid_until(expires_at):
        activated = False
        license_state = "expired"
        error_code = error_code or "expired_code"
    if legacy_prem_state:
        if _legacy_prem_compat_enabled():
            if not license_state:
                license_state = "success" if activated else "inactive"
        else:
            license_state = "inactive"
            error_code = ""
    elif not license_state:
        if activated:
            license_state = "success"
        elif error_code == "expired_code" or (expires_at and not _is_valid_until(expires_at)):
            license_state = "expired"
        elif error_code:
            license_state = "failed"
        else:
            license_state = "inactive"
    message = _clean_text(payload.get("message")) or _status_message(license_state, error_code, expires_at)
    hardware_id = raw_hardware_id or machine_code or get_current_hardware_id()
    return {
        "activated": activated,
        "hardware_id": hardware_id,
        "machine_code": machine_code,
        "activated_at": _clean_text(payload.get("activated_at")) or None,
        "expires_at": expires_at,
        "code": code,
        "bound_code_mask": _clean_text(payload.get("bound_code_mask")) or _mask_code(code),
        "license_state": license_state,
        "error_code": error_code,
        "message": message,
        "last_remote_result": _clean_text(payload.get("last_remote_result")),
        "customer_id": _clean_text(payload.get("customer_id")),
        "order_id": _clean_text(payload.get("order_id")),
        "activation_mode": _clean_text(payload.get("activation_mode")) or "remote_registai_cached",
    }


def load_license_state() -> dict:
    return _normalize_license_state(read_json_optional(LICENSE_STATE_PATH))


def save_license_state(payload: dict) -> dict:
    normalized = _normalize_license_state(payload)
    write_json(LICENSE_STATE_PATH, normalized)
    return normalized


def load_license_codes() -> dict:
    return {"codes": []}


def save_license_codes(payload: dict) -> dict:
    return {"codes": []}


def _license_error(status_code: int, error_code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={
            "activated": False,
            "error_code": error_code,
            "message": message,
        },
    )


def _extract_first_text(value: object) -> str:
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, (int, float)):
        return _clean_text(value)
    if isinstance(value, list):
        for item in value:
            text = _extract_first_text(item)
            if text:
                return text
    if isinstance(value, dict):
        for item in value.values():
            text = _extract_first_text(item)
            if text:
                return text
    return ""


def _extract_remote_machine_code(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data")
    if not isinstance(data, list):
        return ""
    preferred_keys = ("registerais", "registerai", "registairs", "registair", "machine_code", "hardware_id")
    for item in data:
        if not isinstance(item, dict):
            continue
        for key in preferred_keys:
            text = _extract_first_text(item.get(key))
            if text:
                return text
        for key, value in item.items():
            if "regist" not in str(key).lower():
                continue
            text = _extract_first_text(value)
            if text:
                return text
    return ""


def _extract_remote_info_text(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data")
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            for key in ("info", "message", "result"):
                text = _extract_first_text(item.get(key))
                if text:
                    return text
    return _extract_first_text(payload.get("info")) or _extract_first_text(payload.get("raw"))


def _parse_remote_activation_result(info_text: object) -> dict:
    raw_text = _clean_text(info_text)
    if not raw_text:
        return {
            "activated": False,
            "expires_at": None,
            "license_state": "failed",
            "error_code": "invalid_remote_response",
            "message": _status_message("failed", "invalid_remote_response", None),
            "last_remote_result": "",
        }
    match = re.match(r"^(success|expired|failed)\b(?:\s+(.*))?$", raw_text, flags=re.IGNORECASE)
    if not match:
        return {
            "activated": False,
            "expires_at": None,
            "license_state": "failed",
            "error_code": "invalid_remote_response",
            "message": _status_message("failed", "invalid_remote_response", None),
            "last_remote_result": raw_text,
        }
    state = match.group(1).lower()
    suffix = _clean_text(match.group(2))
    expires_at = _normalize_date_text(suffix)
    if state == "success":
        if suffix in {"", REMOTE_REGISTER_PERMANENT_VALUE}:
            return {
                "activated": True,
                "expires_at": None,
                "license_state": "success",
                "error_code": "",
                "message": _status_message("success", "", None),
                "last_remote_result": raw_text,
            }
        if expires_at:
            activated = _is_valid_until(expires_at)
            license_state = "success" if activated else "expired"
            error_code = "" if activated else "expired_code"
            return {
                "activated": activated,
                "expires_at": expires_at,
                "license_state": license_state,
                "error_code": error_code,
                "message": _status_message(license_state, error_code, expires_at),
                "last_remote_result": raw_text,
            }
        return {
            "activated": False,
            "expires_at": None,
            "license_state": "failed",
            "error_code": "invalid_remote_response",
            "message": _status_message("failed", "invalid_remote_response", None),
            "last_remote_result": raw_text,
        }
    if state == "expired":
        return {
            "activated": False,
            "expires_at": expires_at,
            "license_state": "expired",
            "error_code": "expired_code",
            "message": _status_message("expired", "expired_code", expires_at),
            "last_remote_result": raw_text,
        }
    return {
        "activated": False,
        "expires_at": None,
        "license_state": "failed",
        "error_code": "register_failed",
        "message": _status_message("failed", "register_failed", None),
        "last_remote_result": raw_text,
    }


def _fetch_machine_code_or_raise() -> str:
    remote_base_url, remote_base_url_source = resolve_remote_base_url_details()
    try:
        payload = remote_request("GET", REMOTE_REGISTER_PATH, remote_base_url=remote_base_url)
    except HTTPException as exc:
        raise _license_error(
            502,
            "machine_code_unavailable",
            f"Failed to fetch machine code: {exc.detail}",
        ) from exc
    machine_code = _extract_remote_machine_code(payload)
    if not machine_code:
        detail = "Machine code was not returned by remote service."
        if remote_base_url:
            detail = f"{detail} remote_base_url={remote_base_url} source={remote_base_url_source}"
        raise _license_error(502, "machine_code_unavailable", detail)
    return machine_code


def _current_status_payload(machine_code_override: Optional[str] = None) -> dict:
    state = load_license_state()
    expires_at = state.get("expires_at")
    activated = bool(state.get("activated"))
    license_state = _clean_text(state.get("license_state")).lower()
    error_code = _clean_text(state.get("error_code")).lower()
    if activated and expires_at and not _is_valid_until(expires_at):
        activated = False
        license_state = "expired"
        error_code = error_code or "expired_code"
    machine_code = _clean_text(machine_code_override) or _clean_text(state.get("machine_code"))
    hardware_id = _clean_text(state.get("hardware_id")) or get_current_hardware_id()
    if not license_state:
        license_state = "success" if activated else "inactive"
    message = _status_message(license_state, error_code, expires_at)
    return {
        "activated": activated,
        "hardware_id": hardware_id,
        "machine_code": machine_code,
        "bound_code_mask": _clean_text(state.get("bound_code_mask")),
        "activated_at": state.get("activated_at"),
        "expires_at": expires_at,
        "license_state": license_state,
        "error_code": error_code,
        "message": message,
        "last_remote_result": _clean_text(state.get("last_remote_result")),
        "customer_id": _clean_text(state.get("customer_id")),
        "order_id": _clean_text(state.get("order_id")),
        "activation_mode": _clean_text(state.get("activation_mode")) or "remote_registai_cached",
    }


def get_license_status() -> dict:
    if os.getenv(DEV_AUTH_ENV) == "1":
        hardware_id = get_current_hardware_id()
        return {
            "activated": True,
            "hardware_id": hardware_id,
            "machine_code": hardware_id,
            "bound_code_mask": "DEV************AUTH",
            "activated_at": None,
            "expires_at": None,
            "license_state": "success",
            "error_code": "",
            "message": "Development authentication is enabled.",
            "last_remote_result": "dev_auth",
            "customer_id": "local-dev",
            "order_id": "",
            "activation_mode": "development",
        }
    state = load_license_state()
    machine_code = _clean_text(state.get("machine_code"))
    if machine_code:
        return _current_status_payload(machine_code_override=machine_code)
    try:
        machine_code = _fetch_machine_code_or_raise()
    except HTTPException:
        payload = _current_status_payload()
        if not payload.get("activated"):
            payload["machine_code"] = ""
        return payload
    return _current_status_payload(machine_code_override=machine_code)


def activate_license(code: str) -> dict:
    code_text = _clean_text(code)
    if not code_text:
        raise _license_error(400, "invalid_code", "Authorization code is required.")
    with LICENSE_LOCK:
        current = _current_status_payload()
        if current.get("activated"):
            return current
        universal_code = _configured_universal_license_code()
        if universal_code and code_text == universal_code:
            machine_code = _clean_text(current.get("machine_code")) or _clean_text(current.get("hardware_id")) or get_current_hardware_id()
            state_payload = {
                "activated": True,
                "hardware_id": machine_code,
                "machine_code": machine_code,
                "activated_at": _now_str(),
                "expires_at": None,
                "license_state": "success",
                "error_code": "",
                "message": _status_message("success", "", None),
                "last_remote_result": "success 0",
                "activation_mode": "remote_registai_cached",
            }
            save_license_state(state_payload)
            return _current_status_payload(machine_code_override=machine_code)
        machine_code = _fetch_machine_code_or_raise()
        try:
            payload = remote_request("POST", REMOTE_REGISTER_PATH, json_body={"code": code_text})
        except HTTPException as exc:
            raise _license_error(
                502,
                "remote_request_failed",
                f"Authorization service is unavailable: {exc.detail}",
            ) from exc
        result = _parse_remote_activation_result(_extract_remote_info_text(payload))
        state_payload = {
            "activated": bool(result.get("activated")),
            "hardware_id": machine_code,
            "machine_code": machine_code,
            "activated_at": _now_str() if result.get("activated") else None,
            "expires_at": result.get("expires_at"),
            "license_state": result.get("license_state"),
            "error_code": result.get("error_code"),
            "message": result.get("message"),
            "last_remote_result": result.get("last_remote_result"),
            "activation_mode": "remote_registai_cached",
        }
        save_license_state(state_payload)
        return _current_status_payload(machine_code_override=machine_code)


def license_enforcement_enabled() -> bool:
    if os.getenv(DEV_AUTH_ENV) == "1":
        return False
    explicit = os.getenv(LICENSE_ENFORCE_ENV)
    if explicit is not None:
        return explicit == "1"
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return True


def is_license_exempt_request(request: Request) -> bool:
    if request.method.upper() == "OPTIONS":
        return True
    path = request.url.path
    if path in LICENSE_REQUIRED_PATHS or path in LICENSE_PUBLIC_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in LICENSE_PUBLIC_PREFIXES)


def build_locked_response() -> JSONResponse:
    status = get_license_status()
    return JSONResponse(
        status_code=423,
        content={
            "activated": False,
            "error_code": "license_required",
            "message": "Instance is not activated.",
            "hardware_id": status.get("hardware_id") or get_current_hardware_id(),
            "machine_code": status.get("machine_code") or status.get("hardware_id") or get_current_hardware_id(),
            "license_state": status.get("license_state") or "inactive",
            "expires_at": status.get("expires_at"),
        },
    )


async def enforce_license_request(request: Request, call_next):
    if not license_enforcement_enabled():
        return await call_next(request)
    if is_license_exempt_request(request):
        return await call_next(request)
    if get_license_status().get("activated"):
        return await call_next(request)
    return build_locked_response()


__all__ = [
    "HARDWARE_ID_OVERRIDE_ENV",
    "LICENSE_CODES_PATH",
    "DEV_AUTH_ENV",
    "LICENSE_ENFORCE_ENV",
    "LICENSE_PUBLIC_PATHS",
    "LICENSE_PUBLIC_PREFIXES",
    "LICENSE_REQUIRED_PATHS",
    "LICENSE_STATE_PATH",
    "REMOTE_REGISTER_PATH",
    "activate_license",
    "build_locked_response",
    "enforce_license_request",
    "get_current_hardware_id",
    "get_license_status",
    "license_enforcement_enabled",
    "load_license_codes",
    "load_license_state",
    "save_license_codes",
    "save_license_state",
    "_extract_remote_info_text",
    "_extract_remote_machine_code",
    "_parse_remote_activation_result",
]
