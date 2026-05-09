"""
Remote HTTP client: authentication, request handling, and remote data fetching.
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError

from fastapi import HTTPException

from backend.config import (
    REMOTE_BASE_URL, REMOTE_USERNAME, REMOTE_PASSWORD, REMOTE_TIMEOUT,
    REMOTE_POST_AS_FORM, REMOTE_ALLOW_CREATE_SCHEDULE, REMOTE_SCHEDULE_TEMPLATE,
    REMOTE_TASKINFO_TWO, REMOTE_TASKINFO_TWO_PATH,
    REMOTE_TASKINFO_TWO_BROADCAST_ID, REMOTE_TASKINFO_TWO_LIVECAST_ID,
    REMOTE_BROADCAST_TASK_TYPE, REMOTE_LIVECAST_TASK_TYPE,
    REMOTE_SCHEDULES_PATH, REMOTE_SCHEDULES_FALLBACK_PATH,
    REMOTE_LOOKUP_CACHE_SECONDS, REMOTE_TASKINFO_FILL_MEDIA,
    REMOTE_TASKINFO_FILL_TERMINAL, REMOTE_TOKEN as _INITIAL_TOKEN,
    DEBUG_REMOTE, LOGGER,
)
from backend.services.cache import cache_get, cache_set, ttl_cache_get, ttl_cache_set
from backend.services.remote_runtime import resolve_remote_base_url
from backend.services.helpers import (
    coerce_int, redact_payload, unique_list, normalize_str_list,
    parallel_map, compact_text, is_numeric_id, numeric_task_id,
    terminal_ids_from_taskterminal, terminal_names_from_taskterminal,
    format_hhmmss, clean_media_name, join_media_names,
    schedule_name_from_remote, status_from_remote, status_enabled,
    task_status_from_remote, task_state_from_label,
    weekdays_from_execmode, execmode_from_weekdays,
    extract_date_range, normalize_timelength, taskinfo_timelength,
    lookup_name_by_id, location_paths_from_terminals,
    format_hhmm, duration_minutes, unique_list, task_id as get_task_id,
)

_REMOTE_TOKEN: Optional[str] = _INITIAL_TOKEN


def remote_enabled() -> bool:
    return bool(resolve_remote_base_url())


def _debug_remote(message: str, **fields: object) -> None:
    if not DEBUG_REMOTE:
        return
    LOGGER.info("%s %s", message, fields)


def _debug_timing(message: str, elapsed_ms: float, **fields: object) -> None:
    if not DEBUG_REMOTE:
        return
    LOGGER.info("%s %s", message, {"elapsed_ms": round(elapsed_ms, 2), **fields})


def _remote_url(path: str, remote_base_url: object = None) -> str:
    resolved_remote_base_url = resolve_remote_base_url(remote_base_url)
    if not path:
        return resolved_remote_base_url
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return f"{resolved_remote_base_url}{path}"


def remote_login(force: bool = False, remote_base_url: object = None) -> Optional[str]:
    global _REMOTE_TOKEN
    if _REMOTE_TOKEN and not force:
        return _REMOTE_TOKEN
    if not REMOTE_USERNAME or not REMOTE_PASSWORD:
        raise HTTPException(status_code=500, detail="Remote credentials are missing.")
    payload = {"username": REMOTE_USERNAME, "userpwd": REMOTE_PASSWORD}
    resp = remote_request(
        "POST", "/authorizations",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        include_auth=False,
        remote_base_url=remote_base_url,
    )
    token = None
    if isinstance(resp, dict):
        data = resp.get("data")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            token = data[0].get("token")
        if not token:
            token = resp.get("token") or resp.get("access_token")
    if not token:
        raise HTTPException(status_code=502, detail="Remote login succeeded but token not found.")
    _REMOTE_TOKEN = str(token)
    return _REMOTE_TOKEN


def _remote_token(remote_base_url: object = None) -> Optional[str]:
    global _REMOTE_TOKEN
    if _REMOTE_TOKEN:
        return _REMOTE_TOKEN
    if REMOTE_USERNAME and REMOTE_PASSWORD:
        return remote_login(remote_base_url=remote_base_url)
    return None


def remote_request(
    method: str,
    path: str,
    params: Optional[dict] = None,
    json_body: Optional[dict] = None,
    form_body: Optional[dict] = None,
    include_auth: bool = True,
    allow_retry: bool = True,
    allow_form_retry: bool = True,
    remote_base_url: object = None,
) -> object:
    resolved_remote_base_url = resolve_remote_base_url(remote_base_url)
    if not resolved_remote_base_url:
        raise HTTPException(status_code=500, detail="Remote base URL is not configured.")
    url = _remote_url(path, resolved_remote_base_url)
    if params:
        query = urllib.parse.urlencode(params, doseq=True)
        url = f"{url}?{query}"
    _debug_remote(
        "remote request", method=method, url=url, params=params,
        json_body=redact_payload(json_body), form_body=redact_payload(form_body),
    )
    start = time.perf_counter()
    data = None
    headers = {"Accept": "application/json"}
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif form_body is not None:
        data = urllib.parse.urlencode(form_body, doseq=True).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if include_auth:
        token = _remote_token(resolved_remote_base_url)
        if token:
            headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=REMOTE_TIMEOUT) as resp:
            raw_bytes = resp.read()
            _debug_remote("remote response", status=resp.getcode(), bytes=len(raw_bytes))
            _debug_timing("remote request time", (time.perf_counter() - start) * 1000, method=method, url=url)
            raw = raw_bytes.decode("utf-8", errors="ignore")
            if raw.strip().startswith(("{", "[")):
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return {"raw": raw}
            return {"raw": raw}
    except HTTPError as exc:
        _debug_remote("remote http error", status=exc.code, reason=str(exc))
        if exc.code == 401 and allow_retry and include_auth:
            remote_login(force=True, remote_base_url=resolved_remote_base_url)
            return remote_request(
                method, path, params=params, json_body=json_body, form_body=form_body,
                include_auth=include_auth, allow_retry=False, allow_form_retry=allow_form_retry,
                remote_base_url=resolved_remote_base_url,
            )
        detail = exc.read().decode("utf-8", errors="ignore") if exc.fp else str(exc)
        if (
            allow_form_retry and json_body is not None and form_body is None
            and "Unsupported operand types" in detail
        ):
            return remote_request(
                method, path, params=params, json_body=None, form_body=json_body,
                include_auth=include_auth, allow_retry=allow_retry, allow_form_retry=False,
                remote_base_url=resolved_remote_base_url,
            )
        _debug_timing("remote request time", (time.perf_counter() - start) * 1000, method=method, url=url)
        extra = ""
        if DEBUG_REMOTE:
            payload_hint = {"json_body": redact_payload(json_body), "form_body": redact_payload(form_body)}
            extra = f" | method={method} url={url} payload={payload_hint}"
        raise HTTPException(status_code=exc.code, detail=f"Remote request failed: {detail}{extra}") from exc
    except URLError as exc:
        _debug_remote("remote url error", reason=str(exc))
        _debug_timing("remote request time", (time.perf_counter() - start) * 1000, method=method, url=url)
        raise HTTPException(status_code=502, detail=f"Remote request failed: {exc}") from exc


def remote_data_list(payload: object) -> list:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return data
        schedules = payload.get("schedules")
        if isinstance(schedules, list):
            return schedules
    if isinstance(payload, list):
        return payload
    return []


def remote_fetch_schedule_source() -> object:
    primary = REMOTE_SCHEDULES_PATH
    fallback = REMOTE_SCHEDULES_FALLBACK_PATH or "/task/sechinfo"
    if primary == fallback:
        return remote_request("GET", primary)
    try:
        raw = remote_request("GET", primary)
        if remote_data_list(raw):
            return raw
    except HTTPException as exc:
        if exc.status_code not in {404, 405}:
            raise
    return remote_request("GET", fallback)


def remote_mediainfo_payload(force: bool = False) -> object:
    if not force:
        cached = ttl_cache_get("mediainfo_payload")
        if cached is not None:
            return cached
    payload = remote_request("GET", "/terminal/mediainfo")
    ttl_cache_set("mediainfo_payload", payload, REMOTE_LOOKUP_CACHE_SECONDS)
    return payload


def remote_terminalinfo_payload(force: bool = False) -> object:
    if not force:
        cached = ttl_cache_get("terminalinfo_payload")
        if cached is not None:
            return cached
    payload = remote_request("GET", "/terminal/terminalinfo")
    ttl_cache_set("terminalinfo_payload", payload, REMOTE_LOOKUP_CACHE_SECONDS)
    return payload


def remote_mediainfo_items() -> list:
    return remote_data_list(remote_mediainfo_payload())


def remote_terminalinfo_items() -> list:
    from backend.services.data_store import store_get
    try:
        items = remote_data_list(remote_terminalinfo_payload())
    except HTTPException:
        items = []
    if not items:
        items = store_terminalinfo_items()
    return items


def store_terminalinfo_items() -> list:
    from backend.services.data_store import store_get, read_json_optional
    from backend.config import ALL_LOC_PATH
    payload = store_get("all_loc")
    if payload is None:
        payload = read_json_optional(ALL_LOC_PATH)
    return remote_data_list(payload)


def fetch_remote_all_audio(force: bool = False) -> object:
    return remote_mediainfo_payload(force=force)


def fetch_remote_all_loc(force: bool = False) -> object:
    return remote_terminalinfo_payload(force=force)


def remote_media_map() -> dict:
    cached = cache_get("media_map")
    if isinstance(cached, dict):
        return cached
    items = remote_mediainfo_items()
    mapping = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("medianame") or item.get("media_name")
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        if name and media_id is not None:
            mapping[str(name)] = str(media_id)
    cache_set("media_map", mapping)
    return mapping


def remote_media_lookup() -> dict:
    cached = cache_get("media_lookup")
    if isinstance(cached, dict):
        return cached
    items = remote_mediainfo_items()
    lookup = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        name = item.get("name") or item.get("medianame") or item.get("media_name")
        if media_id is not None and name:
            lookup[str(media_id)] = str(name)
    cache_set("media_lookup", lookup)
    return lookup


def store_media_lookup() -> dict:
    from backend.services.data_store import store_get
    payload = store_get("all_audio")
    items = remote_data_list(payload)
    lookup = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        name = item.get("name") or item.get("medianame") or item.get("media_name")
        if media_id is not None and name:
            lookup[str(media_id)] = str(name)
    return lookup


def remote_terminal_map() -> dict:
    cached = cache_get("terminal_map")
    if isinstance(cached, dict):
        return cached
    items = remote_terminalinfo_items()
    mapping = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        name = item.get("name")
        ip = item.get("ip")
        if terminal_id is None:
            continue
        if name:
            name_str = str(name)
            mapping[name_str] = str(terminal_id)
            c = compact_text(name_str)
            if c:
                mapping[c] = str(terminal_id)
        if ip:
            ip_str = str(ip)
            mapping[ip_str] = str(terminal_id)
            c = compact_text(ip_str)
            if c:
                mapping[c] = str(terminal_id)
    cache_set("terminal_map", mapping)
    return mapping


def remote_terminal_lookup() -> dict:
    cached = cache_get("terminal_lookup")
    if isinstance(cached, dict):
        return cached
    items = remote_terminalinfo_items()
    lookup = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        if terminal_id is None:
            continue
        zone = item.get("zone")
        name = item.get("name") or item.get("ip") or str(terminal_id)
        lookup[str(terminal_id)] = {"zone": zone, "name": str(name)}
    cache_set("terminal_lookup", lookup)
    return lookup


def remote_schedule_names() -> List[str]:
    raw = remote_request("GET", REMOTE_SCHEDULES_FALLBACK_PATH or "/task/sechinfo")
    items = remote_data_list(raw)
    names: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("sechename") or item.get("schedule_name") or item.get("name")
        if name:
            names.append(str(name))
    return names


def remote_ensure_schedule(schedule_name: str) -> None:
    if not schedule_name or not REMOTE_ALLOW_CREATE_SCHEDULE:
        return
    template = str(REMOTE_SCHEDULE_TEMPLATE or "").strip()
    if not template:
        try:
            names = remote_schedule_names()
            for name in names:
                if name != schedule_name:
                    template = name
                    break
            if not template and names:
                template = names[0]
        except HTTPException:
            template = ""
    if not template:
        raise HTTPException(status_code=502, detail="Remote schedule template not found.")
    payload = {"fromtaskname": template, "totaskname": schedule_name}
    try:
        remote_request(
            "POST", "/task/sechinfo",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException as exc:
        if exc.status_code in {400, 404, 405, 409}:
            return
        raise
    time.sleep(1.0)
    try:
        names = remote_schedule_names()
    except HTTPException:
        return
    if schedule_name not in names:
        LOGGER.warning(
            "Remote schedule did not appear after create attempt. Template=%s Target=%s",
            template, schedule_name,
        )


def remote_set_schedule_status(schedule_name: str, enabled: bool) -> None:
    payload = {"sechename": schedule_name, "state": 0 if enabled else 1}
    remote_request(
        "POST", "/task/sechenableordisable",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
    )


def remote_set_task_state(task_id_value: str, state: int) -> None:
    tid = numeric_task_id(task_id_value)
    if tid <= 0:
        raise HTTPException(status_code=400, detail="Invalid task id for remote task state.")
    payload = {"id": tid, "state": coerce_int(state, 0)}
    remote_request(
        "POST", "/task/taskenordis",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_retry=False,
    )


def remote_set_task_volume(task_id_value: str, volume: int) -> None:
    tid = numeric_task_id(task_id_value)
    if tid <= 0:
        raise HTTPException(status_code=400, detail="Invalid task id for remote task volume.")
    vol = max(0, min(100, coerce_int(volume, 0)))
    payload = {"id": tid, "state": vol}
    remote_request(
        "POST", "/task/taskvolume",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_retry=False,
    )


def remote_set_terminal_volume(terminal_id: str, volume: int) -> None:
    if not remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    terminal_id_str = str(terminal_id).strip()
    if not terminal_id_str:
        raise HTTPException(status_code=400, detail="Invalid terminal id.")
    vol = max(0, min(100, coerce_int(volume, 0)))
    payload = {"DEVICE_ID": terminal_id_str, "DEVICE_IP": "", "VOLUME": str(vol)}
    remote_request(
        "POST", "/setvolume",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_retry=False,
    )


def remote_taskinfo_path(task_type: object) -> str:
    tid = str(task_type)
    if REMOTE_TASKINFO_TWO:
        if tid == str(REMOTE_BROADCAST_TASK_TYPE):
            tid = str(REMOTE_TASKINFO_TWO_BROADCAST_ID)
        elif tid == str(REMOTE_LIVECAST_TASK_TYPE):
            tid = str(REMOTE_TASKINFO_TWO_LIVECAST_ID)
        base = REMOTE_TASKINFO_TWO_PATH.rstrip("/")
        return f"{base}/{tid}"
    return f"/task/taskinfotwo/{tid}"


def remote_task_terminal_ids(task_id_value: str) -> list:
    if not task_id_value:
        return []
    try:
        resp = remote_request("GET", f"/task/taskterminal/{task_id_value}")
    except HTTPException:
        return []
    items = remote_data_list(resp)
    ids = []
    for item in items:
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("terminalid") or item.get("id") or item.get("terminal_id")
        if terminal_id is not None:
            ids.append(terminal_id)
    return ids


def remote_task_media_ids(task_id_value: str) -> list:
    if not task_id_value:
        return []
    try:
        resp = remote_request("GET", f"/task/taskmusic/{task_id_value}")
    except HTTPException:
        return []
    items = remote_data_list(resp)
    ids = []
    for item in items:
        if not isinstance(item, dict):
            continue
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        if media_id is not None:
            ids.append(media_id)
    return ids


def remote_taskinfo_items(task_type: int) -> list:
    path = remote_taskinfo_path(task_type)
    raw = remote_request("GET", path)
    return remote_data_list(raw)


def remote_delete_task(task_id_value: str) -> None:
    tid = numeric_task_id(task_id_value)
    if tid <= 0:
        return
    remote_request("DELETE", f"/task/sechetask/{tid}", allow_retry=False)


def remote_delete_taskinfo(task_id_value: str) -> None:
    tid = numeric_task_id(task_id_value)
    if tid <= 0:
        return
    try:
        remote_request("DELETE", f"/task/taskinfo/{tid}", allow_retry=False)
    except HTTPException:
        pass


def remote_replace_taskmusic(task_id_value: str, media_ids: list) -> None:
    tid = numeric_task_id(task_id_value)
    if tid <= 0 or not media_ids:
        return
    payload = {"taskid": tid, "mediaid": [coerce_int(mid, 0) for mid in media_ids]}
    try:
        remote_request(
            "POST", "/task/taskmusic",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException:
        pass


def remote_replace_taskterminals(task_id_value: str, terminal_ids: list) -> None:
    tid = numeric_task_id(task_id_value)
    if tid <= 0 or not terminal_ids:
        return
    payload = {"taskid": tid, "terminalid": [coerce_int(t, 0) for t in terminal_ids]}
    try:
        remote_request(
            "POST", "/task/taskterminal",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException:
        pass


def check_terminal_online_status(terminal_ids: List[str]) -> Tuple[List[str], List[str]]:
    if not terminal_ids:
        return [], []
    try:
        items = remote_terminalinfo_items()
    except HTTPException:
        return terminal_ids, []
    terminal_info_map: Dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        term_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        if term_id is not None:
            terminal_info_map[str(term_id)] = item
    online_ids: List[str] = []
    offline_names: List[str] = []
    for term_id in terminal_ids:
        term_id_str = str(term_id)
        info = terminal_info_map.get(term_id_str)
        if not info:
            online_ids.append(term_id_str)
            continue
        netstate = info.get("netstate")
        name = info.get("name") or info.get("ip") or f"终端{term_id_str}"
        if str(netstate) == "0":
            offline_names.append(str(name))
        else:
            online_ids.append(term_id_str)
    return online_ids, offline_names


def get_task_terminal_ids_from_task(task: dict) -> List[str]:
    terminal_ids: List[str] = []
    value_list = task.get("terminalids") or task.get("terminal_ids") or task.get("liveterminalids")
    if isinstance(value_list, list):
        terminal_ids.extend([str(v) for v in value_list if v not in (None, "", "0")])
    for key in ("liveterminalid", "terminalid", "terminal_id"):
        value = task.get(key)
        if value not in (None, "", 0, "0"):
            terminal_ids.append(str(value))
    location = task.get("location")
    if isinstance(location, list):
        for entry in location:
            if isinstance(entry, list) and entry:
                candidate = entry[-1]
            else:
                candidate = entry
            if candidate and str(candidate).isdigit():
                terminal_ids.append(str(candidate))
    return unique_list([v for v in terminal_ids if v])
