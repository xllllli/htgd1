"""
FastAPI wrapper for engine inference. 
"""
from __future__ import annotations
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
import difflib
from fastapi import Body, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel

from src.adaptation import load_adaptation_assets
from src.engine import load_engine
from fastapi.middleware.cors import CORSMiddleware


app = FastAPI(title="AI Speaker NLU API", version="1.0.0")
ENGINE = load_engine()
# 在 app = FastAPI() 之后加入

def _extract_number_set(text: str) -> set:
    """
    提取文本中包含的所有数字含义 (无论是1还是一)，用于防止张冠李戴。
    例如："测试任务一" -> {'1'}
    """
    if not text: return set()
    import re
    # 1. 提取阿拉伯数字
    arab_nums = re.findall(r'\d+', text)
    result = set(arab_nums)

    # 2. 提取中文数字并转义
    cn_nums = re.findall(r'[零一二三四五六七八九十]+', text)
    mapping = {
        '零': '0', '一': '1', '二': '2', '两': '2', '三': '3', '四': '4',
        '五': '5', '六': '6', '七': '7', '八': '8', '九': '9', '十': '10'
    }
    for n in cn_nums:
        for char in n:
            if char in mapping:
                result.add(mapping[char])
    return result

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 允许所有来源（本地 Vue 常用）
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# intent→必填槽位配置
REQUIRED_SLOTS = {
    "SET_SCHEDULE": ["time", "content"],
    "DELETE_TASK": ["time", "content"],
    "INSTANT_PLAY": ["content"],
    "VOL_ADJUST": ["value"],
}

OTHERS_MESSAGE = "您好！我是校园广播小助手小电。我目前主要负责设置播放任务、取消广播记录以及调节音量。暂时还不会陪您聊天或处理其他事务哦。您可以试着对我说：‘明天早上八点播放国歌’。"

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
HISTORY_DIR = DATA_DIR / ".history"
ALL_AUDIO_PATH = DATA_DIR / "all_audio.json"
ALL_LOC_PATH = DATA_DIR / "all_loc.json"
ALL_TASK_PATH = DATA_DIR / "all_task.json"
SCHEDULES_PATH = DATA_DIR / "broadcast_schedules.json"
OVERRIDES_PATH = DATA_DIR / "task_overrides.json"

REMOTE_BASE_URL = os.getenv("REMOTE_BASE_URL", "http://117.40.88.155:99/api").rstrip("/")
REMOTE_USERNAME = os.getenv("REMOTE_USERNAME", "admin")  # 填写你的登录用户名
REMOTE_PASSWORD = os.getenv("REMOTE_PASSWORD", "123456") # 填写你的登录密码
REMOTE_TIMEOUT = float(os.getenv("REMOTE_TIMEOUT", "15"))
REMOTE_POST_AS_FORM = os.getenv("REMOTE_POST_AS_FORM", "1") == "1"
REMOTE_ALLOW_CREATE_SCHEDULE = os.getenv("REMOTE_ALLOW_CREATE_SCHEDULE", "1") == "1"
REMOTE_SCHEDULE_TEMPLATE = os.getenv("REMOTE_SCHEDULE_TEMPLATE", "请添加作息")
REMOTE_TASKINFO_DURATION_AS_SECONDS = os.getenv("REMOTE_TASKINFO_DURATION_AS_SECONDS", "0") == "1"
REMOTE_TASKINFO_TWO = os.getenv("REMOTE_TASKINFO_TWO", "1") == "1"
REMOTE_TASKINFO_TWO_PATH = os.getenv("REMOTE_TASKINFO_TWO_PATH", "/task/taskinfotwo").strip() or "/task/taskinfotwo"
REMOTE_TASKINFO_TWO_BROADCAST_ID = os.getenv("REMOTE_TASKINFO_TWO_BROADCAST_ID", "2")
REMOTE_TASKINFO_TWO_LIVECAST_ID= os.getenv("REMOTE_TASKINFO_TWO_LIVECAST_ID", "3")
REMOTE_BROADCAST_TASK_TYPE = os.getenv("REMOTE_BROADCAST_TASK_TYPE", "2")
REMOTE_LIVECAST_TASK_TYPE = os.getenv("REMOTE_LIVECAST_TASK_TYPE", "3")
REMOTE_CACHE_SECONDS = float(os.getenv("REMOTE_CACHE_SECONDS", "8"))
REMOTE_FETCH_WORKERS = max(1, int(os.getenv("REMOTE_FETCH_WORKERS", "6")))
REMOTE_SCHEDULES_PATH = os.getenv("REMOTE_SCHEDULES_PATH", "/task/sechinfoall").strip() or "/task/sechinfo"
REMOTE_SCHEDULES_FALLBACK_PATH = os.getenv("REMOTE_SCHEDULES_FALLBACK_PATH", "/task/sechinfo").strip() or "/task/sechinfo"
REMOTE_LOOKUP_CACHE_SECONDS = float(os.getenv("REMOTE_LOOKUP_CACHE_SECONDS", "60"))
REMOTE_TASKINFO_FILL_MEDIA = os.getenv("REMOTE_TASKINFO_FILL_MEDIA", "1") == "1"
REMOTE_TASKINFO_FILL_TERMINAL = os.getenv("REMOTE_TASKINFO_FILL_TERMINAL", "1") == "1"
REMOTE_AUTO_SYNC_SECONDS = float(os.getenv("REMOTE_AUTO_SYNC_SECONDS", "300"))
REMOTE_TOKEN: Optional[str] = os.getenv("REMOTE_TOKEN") or None

# 👇👇👇 必须加上这一行，否则代码会报错说找不到 templates.json 👇👇👇

TEMPLATES_PATH = DATA_DIR / "templates.json"
PHASE1_SCHEDULE_TEMPLATE_PATH = DATA_DIR / "schedule_template"
PHASE1_TEMPLATE_DEFAULT_NAME = "夏季作息"
PHASE1_INTENTS = {
    "move_schedule",
    "swap_schedule",
    "cancel_schedule",
    "create_scheme",
    "play_task",
    "stop_task",
    "task_pause",
    "task_resume",
    "pause_task",
    "resume_task",
    "play_media",
    "replace_media",
    "enable_schedule",
    "disable_schedule",
    "shift_schedule_later",
    "shift_schedule_earlier",
    "delete_schedule",
    "replace_media_in_task",
    "query_terminal",
    "enable_terminal",
    "disable_terminal",
    "sync_terminal_time",
    "check_terminal",
    "create_zone",
    "delete_zone",
    "add_terminal_to_zone",
    "remove_terminal_from_zone",
    "add_terminal_to_task",
    "remove_terminal_from_task",
    "query_task",
    "adjust_volume",
}
DEBUG_REMOTE = os.getenv("DEBUG_REMOTE", "1") == "1"
LOGGER = logging.getLogger("ai_speaker_api")
if DEBUG_REMOTE and not LOGGER.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

PENDING_ACTION: Optional[Dict[str, Any]] = None
PENDING_EXPIRE_SECONDS = 180
REMOTE_CACHE: Dict[str, Tuple[float, object]] = {}
TTL_CACHE: Dict[str, Tuple[float, float, object]] = {}
DATA_STORE_LOCK = threading.Lock()
DATA_STORE: Dict[str, Dict[str, object]] = {
    "all_audio": {"path": ALL_AUDIO_PATH, "payload": None, "loaded": False},
    "all_loc": {"path": ALL_LOC_PATH, "payload": None, "loaded": False},
    "all_task": {"path": ALL_TASK_PATH, "payload": None, "loaded": False},
    "broadcast_schedules": {"path": SCHEDULES_PATH, "payload": None, "loaded": False},
    "task_overrides": {"path": OVERRIDES_PATH, "payload": None, "loaded": False},
}


def _read_json(path: Path) -> object:
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Missing file: {path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read {path.name}") from exc


def _read_json_optional(path: Path) -> Optional[object]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _backup_file(path: Path, keep: int = 20) -> None:
    if not path.exists():
        return
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = HISTORY_DIR / f"{path.stem}-{stamp}.json"
    backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    backups = sorted(HISTORY_DIR.glob(f"{path.stem}-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[keep:]:
        old.unlink(missing_ok=True)


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup_file(path)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_cache_json(path: Path, payload: object) -> None:
    try:
        _write_json(path, payload)
    except PermissionError:
        return


def _store_get(key: str) -> Optional[object]:
    entry = DATA_STORE.get(key)
    if not entry:
        return None
    with DATA_STORE_LOCK:
        if not entry.get("loaded"):
            return None
        return entry.get("payload")


def _store_set(key: str, payload: object) -> None:
    entry = DATA_STORE.get(key)
    if not entry:
        return
    with DATA_STORE_LOCK:
        entry["payload"] = payload
        entry["loaded"] = True
        entry["updated_at"] = time.time()


def _store_require(key: str, label: str, status_code: int) -> object:
    payload = _store_get(key)
    if payload is None:
        raise HTTPException(status_code=status_code, detail=f"{label} is not available yet.")
    return payload


def _store_load_from_file(
    key: str,
    normalize: Optional[Callable[[object], object]] = None,
    default: Optional[object] = None,
) -> bool:
    entry = DATA_STORE.get(key)
    if not entry:
        return False
    path = entry.get("path")
    if not isinstance(path, Path):
        return False
    payload = _read_json_optional(path)
    if payload is None:
        if default is None:
            return False
        payload = default
    if normalize:
        try:
            payload = normalize(payload)
        except Exception:
            return False
    _store_set(key, payload)
    return True


def _clone_payload(payload: object) -> object:
    try:
        return json.loads(json.dumps(payload, ensure_ascii=False))
    except Exception:
        return payload


def _remote_enabled() -> bool:
    return bool(REMOTE_BASE_URL)


def _cache_get(key: str) -> Optional[object]:
    if REMOTE_CACHE_SECONDS <= 0:
        return None
    cached = REMOTE_CACHE.get(key)
    if not cached:
        return None
    ts, payload = cached
    if time.time() - ts > REMOTE_CACHE_SECONDS:
        return None
    return payload


def _cache_set(key: str, payload: object) -> None:
    if REMOTE_CACHE_SECONDS <= 0:
        return
    REMOTE_CACHE[key] = (time.time(), payload)


def _ttl_cache_get(key: str) -> Optional[object]:
    cached = TTL_CACHE.get(key)
    if not cached:
        return None
    ts, ttl_seconds, payload = cached
    if ttl_seconds <= 0:
        return payload
    if time.time() - ts > ttl_seconds:
        return None
    return payload


def _ttl_cache_set(key: str, payload: object, ttl_seconds: float) -> None:
    TTL_CACHE[key] = (time.time(), ttl_seconds, payload)


def _unique_list(values: List[str]) -> List[str]:
    seen: set[str] = set()
    ordered: List[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _normalize_str_list(values: object) -> List[str]:
    if not isinstance(values, list):
        return []
    cleaned = [str(value).strip() for value in values if value not in (None, "")]
    cleaned = [value for value in cleaned if value]
    cleaned = [value for value in cleaned if value.lower() != "string"]
    return _unique_list(cleaned)


def _join_media_names(values: object, separator: str = " / ") -> str:
    cleaned = _normalize_str_list(values)
    if not cleaned:
        return ""
    return separator.join(cleaned)


def _clean_media_name(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return _join_media_names(value)
    text = str(value).strip()
    if not text:
        return ""
    if text.lower() == "string":
        return ""
    if "/" not in text:
        return text
    parts = [part.strip() for part in text.split("/") if part.strip()]
    parts = [part for part in parts if part.lower() != "string"]
    return " / ".join(parts)


def _parallel_map(values: List[str], func) -> List[Optional[object]]:
    if REMOTE_FETCH_WORKERS <= 1 or len(values) <= 1:
        return [func(value) for value in values]
    results: List[Optional[object]] = [None] * len(values)
    with ThreadPoolExecutor(max_workers=REMOTE_FETCH_WORKERS) as executor:
        future_map = {executor.submit(func, value): idx for idx, value in enumerate(values)}
        for future in as_completed(future_map):
            idx = future_map[future]
            try:
                results[idx] = future.result()
            except Exception:
                results[idx] = None
    return results


def _redact_payload(payload: Optional[dict]) -> Optional[dict]:
    if not isinstance(payload, dict):
        return payload
    redacted = dict(payload)
    for key in ("userpwd", "password", "Authorization", "token"):
        if key in redacted:
            redacted[key] = "***"
    return redacted


def _debug_remote(message: str, **fields: object) -> None:
    if not DEBUG_REMOTE:
        return
    LOGGER.info("%s %s", message, fields)


def _debug_timing(message: str, elapsed_ms: float, **fields: object) -> None:
    if not DEBUG_REMOTE:
        return
    LOGGER.info("%s %s", message, {"elapsed_ms": round(elapsed_ms, 2), **fields})


def _remote_url(path: str) -> str:
    if not path:
        return REMOTE_BASE_URL
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return f"{REMOTE_BASE_URL}{path}"


async def _extract_text_from_request(request: Request) -> Optional[str]:
    if request.query_params:
        for key in ("text", "message", "query", "content", "input"):
            value = request.query_params.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    try:
        data = await request.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        for key in ("text", "message", "query", "content", "input"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    try:
        form = await request.form()
    except Exception:
        form = None
    if form:
        for key in ("text", "message", "query", "content", "input"):
            value = form.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    raw = await request.body()
    if raw:
        text = raw.decode("utf-8", errors="ignore").strip()
        if text:
            if "=" in text:
                parsed = urllib.parse.parse_qs(text)
                for key in ("text", "message", "query", "content", "input"):
                    value = parsed.get(key)
                    if value:
                        return str(value[0]).strip()
            return text
    return None


def _remote_login(force: bool = False) -> Optional[str]:
    global REMOTE_TOKEN
    if REMOTE_TOKEN and not force:
        return REMOTE_TOKEN
    if not REMOTE_USERNAME or not REMOTE_PASSWORD:
        raise HTTPException(status_code=500, detail="Remote credentials are missing (REMOTE_USERNAME/REMOTE_PASSWORD).")
    payload = {"username": REMOTE_USERNAME, "userpwd": REMOTE_PASSWORD}
    resp = _remote_request(
        "POST",
        "/authorizations",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        include_auth=False,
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
    REMOTE_TOKEN = str(token)
    return REMOTE_TOKEN


def _remote_token() -> Optional[str]:
    if REMOTE_TOKEN:
        return REMOTE_TOKEN
    if REMOTE_USERNAME and REMOTE_PASSWORD:
        return _remote_login()
    return None


def _remote_request(
    method: str,
    path: str,
    params: Optional[dict] = None,
    json_body: Optional[dict] = None,
    form_body: Optional[dict] = None,
    include_auth: bool = True,
    allow_retry: bool = True,
    allow_form_retry: bool = True,
) -> object:
    if not _remote_enabled():
        raise HTTPException(status_code=500, detail="Remote base URL is not configured.")
    url = _remote_url(path)
    if params:
        query = urllib.parse.urlencode(params, doseq=True)
        url = f"{url}?{query}"
    _debug_remote(
        "remote request",
        method=method,
        url=url,
        params=params,
        json_body=_redact_payload(json_body),
        form_body=_redact_payload(form_body),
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
        token = _remote_token()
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
            _remote_login(force=True)
            return _remote_request(
                method,
                path,
                params=params,
                json_body=json_body,
                form_body=form_body,
                include_auth=include_auth,
                allow_retry=False,
                allow_form_retry=allow_form_retry,
            )
        detail = exc.read().decode("utf-8", errors="ignore") if exc.fp else str(exc)
        if (
            allow_form_retry
            and json_body is not None
            and form_body is None
            and "Unsupported operand types" in detail
        ):
            return _remote_request(
                method,
                path,
                params=params,
                json_body=None,
                form_body=json_body,
                include_auth=include_auth,
                allow_retry=allow_retry,
                allow_form_retry=False,
            )
        _debug_timing("remote request time", (time.perf_counter() - start) * 1000, method=method, url=url)
        extra = ""
        if DEBUG_REMOTE:
            payload_hint = {
                "json_body": _redact_payload(json_body),
                "form_body": _redact_payload(form_body),
            }
            extra = f" | method={method} url={url} payload={payload_hint}"
        raise HTTPException(status_code=exc.code, detail=f"Remote request failed: {detail}{extra}") from exc
    except URLError as exc:
        _debug_remote("remote url error", reason=str(exc))
        _debug_timing("remote request time", (time.perf_counter() - start) * 1000, method=method, url=url)
        raise HTTPException(status_code=502, detail=f"Remote request failed: {exc}") from exc


def _remote_data_list(payload: object) -> list:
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


def _remote_fetch_schedule_source() -> object:
    primary = REMOTE_SCHEDULES_PATH
    fallback = REMOTE_SCHEDULES_FALLBACK_PATH or "/task/sechinfo"
    if primary == fallback:
        return _remote_request("GET", primary)
    try:
        raw = _remote_request("GET", primary)
        if _remote_data_list(raw):
            return raw
    except HTTPException as exc:
        if exc.status_code not in {404, 405}:
            raise
    return _remote_request("GET", fallback)


def _remote_mediainfo_payload(force: bool = False) -> object:
    if not force:
        cached = _ttl_cache_get("mediainfo_payload")
        if cached is not None:
            return cached
    payload = _remote_request("GET", "/terminal/mediainfo")
    _ttl_cache_set("mediainfo_payload", payload, REMOTE_LOOKUP_CACHE_SECONDS)
    return payload


def _remote_terminalinfo_payload(force: bool = False) -> object:
    if not force:
        cached = _ttl_cache_get("terminalinfo_payload")
        if cached is not None:
            return cached
    payload = _remote_request("GET", "/terminal/terminalinfo")
    _ttl_cache_set("terminalinfo_payload", payload, REMOTE_LOOKUP_CACHE_SECONDS)
    return payload


def _remote_mediainfo_items() -> list:
    return _remote_data_list(_remote_mediainfo_payload())


def _remote_terminalinfo_items() -> list:
    try:
        items = _remote_data_list(_remote_terminalinfo_payload())
    except HTTPException:
        items = []
    if not items:
        items = _store_terminalinfo_items()
    return items



def _fetch_remote_all_audio(force: bool = False) -> object:
    return _remote_mediainfo_payload(force=force)


def _fetch_remote_all_loc(force: bool = False) -> object:
    return _remote_terminalinfo_payload(force=force)



def _schedule_name_from_remote(item: dict, index: int) -> str:
    name = item.get("sechename") or item.get("schedule_name") or item.get("name")
    return str(name or f"方案{index + 1}")


def _status_from_remote(item: dict) -> str:
    value = item.get("status") or item.get("state") or item.get("projectstate")
    value_str = str(value)
    if value_str in {"0", "启用", "执行中", "enabled", "true", "True"}:
        return "启用"
    if value_str in {"1", "停用", "禁用", "disabled", "false", "False"}:
        return "停用"
    return "启用"


def _status_enabled(value: object) -> bool:
    value_str = str(value)
    if value_str in {"0", "启用", "执行中", "enabled", "true", "True"}:
        return True
    if value_str in {"1", "停用", "禁用", "disabled", "false", "False"}:
        return False
    return True


def _task_status_from_remote(item: dict) -> str:
    value = item.get("taskstate")
    source = "taskstate"
    if value is None:
        value = item.get("state")
        source = "state"
    if value is None:
        value = item.get("enablestate")
        source = "enablestate"
    value_str = str(value)
    if value_str in {"1", "执行", "执行中", "running"}:
        return "执行中"
    if value_str in {"2", "暂停", "paused"}:
        return "暂停"
    if value_str in {"3", "恢复", "resume"}:
        return "执行中"
    if value_str in {"0", "停止", "停用", "disabled"}:
        return "停止" if source in {"taskstate", "state"} else "停用"
    return "待执行"


def _task_state_from_label(value: object) -> int:
    text = str(value or "")
    if text in {"执行中", "执行", "启用", "running", "enabled"}:
        return 1
    if text in {"暂停", "paused"}:
        return 2
    if text in {"恢复", "resume"}:
        return 3
    if text in {"停止", "停用", "disabled", "stopped"}:
        return 0
    if text in {"待执行", "排队中", "queued"}:
        return 0
    try:
        return int(text)
    except Exception:
        return 0


def _task_display_status(state: int, fallback: Optional[str] = None) -> str:
    if state in {1, 3}:
        return "执行中"
    if state == 2:
        return "暂停"
    if state == 0:
        return "停止"
    if fallback:
        return str(fallback)
    return "待执行"


def _extract_schedule_tasks(item: dict) -> list:
    for key in ("tasks", "tasklist", "taskList", "task_list", "taskinfo", "taskInfo", "sechetask"):
        value = item.get(key)
        if isinstance(value, list):
            return value
    return []


def _looks_like_task(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    return any(key in item for key in ("starttime", "start_time", "taskname", "mediaid", "terminalid"))


def _normalize_remote_task(task: dict) -> dict:
    if not isinstance(task, dict):
        return {}
    mapped = dict(task)
    if mapped.get("taskid") is None:
        for key in ("taskid", "id", "task_id", "taskId", "sechetaskid"):
            if key in mapped and mapped.get(key) is not None:
                mapped["taskid"] = mapped.get(key)
                break
    if "taskname" not in mapped:
        for key in ("taskname", "name", "medianame", "media_name", "title"):
            if mapped.get(key):
                mapped["taskname"] = mapped.get(key)
                break
    if "customName" not in mapped:
        mapped["customName"] = mapped.get("taskname") or ""
    if "audio" not in mapped:
        mapped["audio"] = mapped.get("taskname") or mapped.get("medianame") or mapped.get("media") or ""
    if "starttime" not in mapped:
        for key in ("start_time", "time", "stime"):
            if mapped.get(key):
                mapped["starttime"] = mapped.get(key)
                break
    if "startdate" not in mapped:
        for key in ("start_date", "startDate"):
            if mapped.get(key):
                mapped["startdate"] = mapped.get(key)
                break
    if "enddate" not in mapped:
        for key in ("end_date", "endDate"):
            if mapped.get(key):
                mapped["enddate"] = mapped.get(key)
                break
    if "timelength" not in mapped and mapped.get("duration") is not None:
        mapped["timelength"] = mapped.get("duration")
    if "timelength" not in mapped and mapped.get("length") is not None:
        mapped["timelength"] = mapped.get("length")
    if "timelengthtype" not in mapped and mapped.get("timelength") is not None:
        mapped["timelengthtype"] = 1
    if "timelengthtype" not in mapped and mapped.get("lengthtype") is not None:
        mapped["timelengthtype"] = mapped.get("lengthtype")
    if mapped.get("mediaid") is None:
        task_media = mapped.get("taskmedia") or mapped.get("taskMedia")
        if isinstance(task_media, list) and task_media:
            media_item = task_media[0]
            if isinstance(media_item, dict):
                media_id = media_item.get("mediaid") or media_item.get("media_id") or media_item.get("id")
                if media_id is not None:
                    mapped["mediaid"] = media_id
                if not mapped.get("medianame") and media_item.get("medianame"):
                    mapped["medianame"] = media_item.get("medianame")
    task_terminal = mapped.get("taskterminal") or mapped.get("taskTerminal")
    terminal_ids = _terminal_ids_from_taskterminal(task_terminal)
    terminal_names = _terminal_names_from_taskterminal(task_terminal)
    if terminal_ids:
        mapped["terminalids"] = terminal_ids
    if terminal_names:
        mapped["terminalnames"] = terminal_names
    if mapped.get("terminalid") is None and mapped.get("liveterminalid") is None:
        if terminal_ids:
            mapped["terminalid"] = terminal_ids[0]
        if terminal_names and not mapped.get("terminalname"):
            mapped["terminalname"] = terminal_names[0]
    if mapped.get("medianame") and (
        not mapped.get("audio")
        or mapped.get("audio") in {mapped.get("taskname"), mapped.get("customName"), ""}
    ):
        mapped["audio"] = mapped.get("medianame")
    if not isinstance(mapped.get("weekdays"), list):
        weekdays = _weekdays_from_execmode(mapped.get("execmode"))
        if weekdays:
            mapped["weekdays"] = weekdays
            if len(weekdays) >= 7:
                startdate = mapped.get("startdate")
                enddate = mapped.get("enddate")
                if startdate and enddate and startdate == enddate and startdate != "0-00-00":
                    mapped["startdate"] = "0-00-00"
                    mapped["enddate"] = "0-00-00"
    return mapped


def _task_dedupe_key(task: dict) -> str:
    if not isinstance(task, dict):
        return ""
    for key in ("taskid", "id", "task_id", "taskId", "sechetaskid"):
        value = task.get(key)
        if value is not None:
            return f"id:{value}"
    parts = [
        task.get("starttime"),
        task.get("taskname"),
        task.get("customName"),
        task.get("audio"),
        task.get("startdate"),
        task.get("enddate"),
    ]
    return "|".join(str(part or "") for part in parts)


def _merge_tasks(existing: list, incoming: list) -> list:
    merged: List[dict] = []
    seen: set[str] = set()
    for task in (existing or []) + (incoming or []):
        if not isinstance(task, dict):
            continue
        key = _task_dedupe_key(task)
        if key in seen:
            continue
        seen.add(key)
        merged.append(task)
    return merged


def _has_task_details(task: dict) -> bool:
    if not isinstance(task, dict):
        return False
    for key in (
        "starttime",
        "start_time",
        "taskname",
        "customName",
        "audio",
        "mediaid",
        "medianame",
        "ttsterminal",
        "liveterminalid",
        "terminalid",
    ):
        value = task.get(key)
        if value not in (None, ""):
            return True
    return False


def _remote_fetch_schedule_tasks(schedule_name: str) -> list:
    payload = {"name": schedule_name, "sechename": schedule_name}
    resp = _remote_request(
        "POST",
        "/task/sechetaskinfo",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
    )
    return _remote_data_list(resp)


def _adapt_remote_schedules(raw: object) -> dict:
    if isinstance(raw, dict) and isinstance(raw.get("schedules"), list):
        return raw
    items = _remote_data_list(raw)
    if not items:
        return {"version": "remote", "generated_at": _now_str(), "schedules": [], "broadcasts": [], "livecasts": []}
    if _looks_like_task(items[0]):
        grouped: Dict[str, List[dict]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("sechename") or item.get("schedule_name") or "未命名方案")
            normalized = _normalize_remote_task(item)
            if not _has_task_details(normalized):
                continue
            grouped[name] = _merge_tasks(grouped.get(name, []), [normalized])
        schedules = [
            {"schedule_name": name, "status": "启用", "tasks": tasks} for name, tasks in grouped.items()
        ]
        return {"version": "remote", "generated_at": _now_str(), "schedules": schedules, "broadcasts": [], "livecasts": []}
    schedules_by_name: Dict[str, dict] = {}
    tasks_cache: Dict[str, list] = {}
    schedule_rows: List[Tuple[str, str, list]] = []
    schedule_names_to_fetch: List[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        name = _schedule_name_from_remote(item, index)
        status = _status_from_remote(item)
        tasks = _extract_schedule_tasks(item)
        if not tasks and name:
            schedule_names_to_fetch.append(name)
        schedule_rows.append((name, status, tasks))
    unique_names = _unique_list(schedule_names_to_fetch)
    if unique_names:
        fetched = _parallel_map(unique_names, _remote_fetch_schedule_tasks)
        for name, tasks in zip(unique_names, fetched):
            tasks_cache[name] = tasks or []
    for name, status, tasks in schedule_rows:
        if not tasks and name:
            tasks = tasks_cache.get(name, [])
        tasks = [_normalize_remote_task(task) for task in tasks if isinstance(task, dict)]
        tasks = [task for task in tasks if _has_task_details(task)]
        if name in schedules_by_name:
            existing = schedules_by_name[name]
            existing["tasks"] = _merge_tasks(existing.get("tasks"), tasks)
            if existing.get("status") != "启用" and status == "启用":
                existing["status"] = status
        else:
            schedules_by_name[name] = {"schedule_name": name, "status": status, "tasks": tasks}
    schedules = list(schedules_by_name.values())
    return {"version": "remote", "generated_at": _now_str(), "schedules": schedules, "broadcasts": [], "livecasts": []}


def _load_local_broadcasts() -> dict:
    payload = _store_get("broadcast_schedules")
    if isinstance(payload, dict):
        return {
            "broadcasts": payload.get("broadcasts", []) if isinstance(payload.get("broadcasts"), list) else [],
            "livecasts": payload.get("livecasts", []) if isinstance(payload.get("livecasts"), list) else [],
        }
    return {"broadcasts": [], "livecasts": []}


def _fetch_remote_schedule_payload() -> dict:
    start = time.perf_counter()
    raw = _remote_fetch_schedule_source()
    payload = _adapt_remote_schedules(raw)
    local = _load_local_broadcasts()
    media_lookup = {}
    terminal_lookup = {}
    try:
        media_lookup = _remote_media_lookup()
    except HTTPException:
        media_lookup = {}
    try:
        terminal_lookup = _remote_terminal_lookup()
    except HTTPException:
        terminal_lookup = {}
    _apply_media_lookup_to_schedules(payload.get("schedules", []), media_lookup)
    _apply_terminal_lookup_to_schedules(payload.get("schedules", []), terminal_lookup)  # 👈 加这行
    broadcasts = None
    livecasts = None
    try:
        broadcasts = _fetch_remote_taskinfo_list("broadcast", str(REMOTE_BROADCAST_TASK_TYPE))
    except HTTPException:
        broadcasts = None
    try:
        livecasts = _fetch_remote_taskinfo_list("livecast", str(REMOTE_LIVECAST_TASK_TYPE))
    except HTTPException:
        livecasts = None
 
    payload["broadcasts"] = broadcasts if broadcasts is not None else local.get("broadcasts", [])
    payload["livecasts"] = livecasts if livecasts is not None else local.get("livecasts", [])
    payload["generated_at"] = _now_str()
    _debug_timing("fetch remote schedules payload", (time.perf_counter() - start) * 1000)
    return payload


def _fetch_remote_schedule_summary() -> dict:
    start = time.perf_counter()
    raw = _remote_fetch_schedule_source()
    items = _remote_data_list(raw)
    if not items:
        payload = {"version": "remote", "generated_at": _now_str(), "schedules": [], "broadcasts": [], "livecasts": []}
        _debug_timing("fetch remote schedules summary", (time.perf_counter() - start) * 1000)
        return payload
    if _looks_like_task(items[0]):
        grouped: Dict[str, List[dict]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("sechename") or item.get("schedule_name") or f"方案{len(grouped) + 1}")
            grouped[name] = _merge_tasks(grouped.get(name, []), [item])
        schedules = []
        for name, tasks in grouped.items():
            schedules.append({
                "schedule_name": name,
                "status": "启用",
                "tasks": [],
                "tasks_loaded": False,
                "task_count": len(tasks),
            })
        payload = {"version": "remote", "generated_at": _now_str(), "schedules": schedules, "broadcasts": [], "livecasts": []}
        _debug_timing("fetch remote schedules summary", (time.perf_counter() - start) * 1000)
        return payload
    schedules_map: Dict[str, dict] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        name = _schedule_name_from_remote(item, index)
        status = _status_from_remote(item)
        task_count = item.get("taskcount")
        if task_count is None:
            task_count = item.get("count")
        if task_count is None:
            task_count = item.get("all")
        count_value = int(task_count) if str(task_count).isdigit() else task_count
        existing = schedules_map.get(name)
        if existing:
            if existing.get("status") != "启用" and status == "启用":
                existing["status"] = status
            if isinstance(count_value, int):
                prior = existing.get("task_count")
                if not isinstance(prior, int) or count_value > prior:
                    existing["task_count"] = count_value
            continue
        schedules_map[name] = {
            "schedule_name": name,
            "status": status,
            "tasks": [],
            "tasks_loaded": False,
            "task_count": count_value,
        }
    payload = {
        "version": "remote",
        "generated_at": _now_str(),
        "schedules": list(schedules_map.values()),
        "broadcasts": [],
        "livecasts": []
    }
    _debug_timing("fetch remote schedules summary", (time.perf_counter() - start) * 1000)
    return payload


def _fetch_remote_taskinfo_list(kind: str, task_type: str) -> list:
    media_lookup = {}
    terminal_lookup = {}
    try:
        media_lookup = _remote_media_lookup()
    except HTTPException:
        media_lookup = {}
    try:
        terminal_lookup = _remote_terminal_lookup()
    except HTTPException:
        terminal_lookup = {}
    path = _remote_taskinfo_path(task_type)
    raw_response = _remote_request("GET", path)
    items = _remote_data_list(raw_response)
    LOGGER.debug("远端原始返回: %s", raw_response)
    LOGGER.debug("第一条任务: %s", items[0] if items else 'empty')
    return _map_remote_taskinfo_items(items, media_lookup, terminal_lookup, kind)


def _load_remote_taskinfo(kind: str, task_type: str) -> list:
    cache_key = f"taskinfo:{kind}"
    cached = _cache_get(cache_key)
    if isinstance(cached, list):
        return cached
    try:
        items = _fetch_remote_taskinfo_list(kind, task_type)
    except HTTPException:
        items = []
    _cache_set(cache_key, items)
    return items
def _remote_taskinfo_path(task_type: object) -> str:
    task_id = str(task_type)
    if REMOTE_TASKINFO_TWO:
        if task_id == str(REMOTE_BROADCAST_TASK_TYPE):
            task_id = str(REMOTE_TASKINFO_TWO_BROADCAST_ID)
        elif task_id == str(REMOTE_LIVECAST_TASK_TYPE):
            task_id = str(REMOTE_TASKINFO_TWO_LIVECAST_ID)

        base = REMOTE_TASKINFO_TWO_PATH.rstrip("/")
        return f"{base}/{task_id}"
    return f"/task/taskinfotwo/{task_id}"


def _remote_schedule_names() -> List[str]:
    raw = _remote_request("GET", REMOTE_SCHEDULES_FALLBACK_PATH or "/task/sechinfo")
    items = _remote_data_list(raw)
    names: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("sechename") or item.get("schedule_name") or item.get("name")
        if name:
            names.append(str(name))
    return names


def _remote_ensure_schedule(schedule_name: str) -> None:
    if not schedule_name or not REMOTE_ALLOW_CREATE_SCHEDULE:
        return
    template = str(REMOTE_SCHEDULE_TEMPLATE or "").strip()
    if not template:
        try:
            names = _remote_schedule_names()
            for name in names:
                if name != schedule_name:
                    template = name
                    break
            if not template and names:
                template = names[0]
        except HTTPException:
            template = ""
    if not template:
        raise HTTPException(status_code=502, detail="Remote schedule template not found; set REMOTE_SCHEDULE_TEMPLATE.")
    payload = {"fromtaskname": template, "totaskname": schedule_name}
    try:
        _remote_request(
            "POST",
            "/task/sechinfo",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException as exc:
        if exc.status_code in {400, 404, 405, 409}:
            return
        raise
    
    
    # ==================================================
    # 【修复问题#5】改进等待机制：增加重试次数确保数据库落盘
    # ==================================================
    max_retries = 3
    retry_delay = 0.5
    for attempt in range(max_retries):
        if attempt > 0:
            time.sleep(retry_delay)
        try:
            names = _remote_schedule_names()
            if schedule_name in names:
                return
        except HTTPException:
            if attempt == max_retries - 1:
                break
    
    LOGGER.warning(
        "Remote schedule %s not found after retries; will rely on task creation.",
        schedule_name,
    )

def _remote_set_schedule_status(schedule_name: str, enabled: bool) -> None:
    payload = {"sechename": schedule_name, "state": 0 if enabled else 1}
    _remote_request(
        "POST",
        "/task/sechenableordisable",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
    )
def _remote_set_task_state(task_id: str, state: int) -> None:
    task_id_value = _numeric_task_id(task_id)
    if task_id_value <= 0:
        raise HTTPException(status_code=400, detail="Invalid task id for remote task state.")
    payload = {"id": task_id_value, "state": _coerce_int(state, 0)}
    _remote_request(
        "POST",
        "/task/taskenordis",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_retry=False,
    )


def _remote_add_temp_task(
    media_ids: List[str],
    terminal_ids: List[str],
    volume: int,
    playtype: int,
    playlength: int,
    playpriority: int = 10,
) -> Optional[str]:
    clean_media_ids = [str(item).strip() for item in media_ids if str(item).strip() and str(item).strip() != "0"]
    clean_terminal_ids = [str(item).strip() for item in terminal_ids if str(item).strip() and str(item).strip() != "0"]
    if not clean_media_ids:
        raise HTTPException(status_code=400, detail="Missing media id for remote temp task.")
    if not clean_terminal_ids:
        raise HTTPException(status_code=400, detail="Missing terminal id for remote temp task.")

    volume_value = max(0, min(100, _coerce_int(volume, 50)))
    playtype_value = 2 if _coerce_int(playtype, 2) == 2 else 1
    playlength_value = max(1, _coerce_int(playlength, 1))
    playpriority_value = max(10, min(109, _coerce_int(playpriority, 10)))
    params = {
        "volume": volume_value,
        "playtype": playtype_value,
        "playlength": playlength_value,
        "playpriority": playpriority_value,
        "mediacount": len(clean_media_ids),
        "mediaids": ",".join(clean_media_ids),
        "terminalcount": len(clean_terminal_ids),
        "terminalids": ",".join(clean_terminal_ids),
    }
    resp = _remote_request("POST", "/task/addtemptask", params=params, allow_retry=False)
    return _remote_extract_taskid(resp)


def _remote_set_task_volume(task_id: str, volume: int) -> None:
    task_id_value = _numeric_task_id(task_id)
    if task_id_value <= 0:
        raise HTTPException(status_code=400, detail="Invalid task id for remote task volume.")
    volume_value = _coerce_int(volume, 0)
    volume_value = max(1, min(100, volume_value))
    payload = {"id": task_id_value, "state": volume_value}
    _remote_request(
        "POST",
        "/task/taskvolume",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_retry=False,
    )


def _remote_set_terminal_volume(terminal_id: str, volume: int) -> None:
    if not _remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    terminal_id_str = str(terminal_id).strip()
    if not terminal_id_str:
        raise HTTPException(status_code=400, detail="Invalid terminal id for remote setvolume.")
    volume_value = _coerce_int(volume, 0)
    volume_value = max(0, min(100, volume_value))
    payload = {
        "DEVICE_ID": terminal_id_str,
        "DEVICE_IP": "",
        "VOLUME": str(volume_value),
    }
    _remote_request(
        "POST",
        "/setvolume",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_retry=False,
    )




def _save_schedules_payload(
    payload: dict,
    sync_schedules: bool = True,
    sync_broadcasts: bool = True,
    sync_livecasts: bool = True,
    update_all_task: bool = True,
) -> None:
    payload = _normalize_schedules_payload(payload)
    if _remote_enabled():
        if sync_schedules:
            _sync_remote_schedules(payload)
        if sync_broadcasts:
            _sync_remote_taskinfo("broadcast", REMOTE_BROADCAST_TASK_TYPE, payload.get("broadcasts") or [])
        if sync_livecasts:
            _sync_remote_taskinfo("livecast", REMOTE_LIVECAST_TASK_TYPE, payload.get("livecasts") or [])
        _store_set("broadcast_schedules", payload)
        _write_cache_json(SCHEDULES_PATH, payload)
        _write_engine_schedules(payload)
        if update_all_task:
            all_task_payload = _build_all_task_payload(payload)
            _store_set("all_task", all_task_payload)
            _write_cache_json(ALL_TASK_PATH, all_task_payload)
            _write_engine_all_task(all_task_payload)
    else:
        _store_set("broadcast_schedules", payload)
        _write_json(SCHEDULES_PATH, payload)
        _write_engine_schedules(payload)
        if update_all_task:
            all_task_payload = _build_all_task_payload(payload)
            _store_set("all_task", all_task_payload)
            _write_json(ALL_TASK_PATH, all_task_payload)
            _write_engine_all_task(all_task_payload)
    _reload_engine_assets()


def _reload_engine_schedules() -> None:
    ENGINE.schedule_map = {}
    ENGINE.schedule_names = []
    payload = _store_get("broadcast_schedules")
    if not isinstance(payload, dict):
        cfg = ENGINE.cfg
        if not cfg.schedule_path.exists():
            return
        try:
            payload = json.loads(cfg.schedule_path.read_text(encoding="utf-8"))
        except Exception:
            ENGINE.schedule_map = {}
            return
    ENGINE.schedule_map = _clone_payload(payload)
    schedules = ENGINE.schedule_map.get("schedules", [])
    if isinstance(schedules, list):
        for item in schedules:
            if isinstance(item, dict):
                name = str(item.get("schedule_name", "")).strip()
                if name:
                    ENGINE.schedule_names.append(name)


def _reload_engine_assets() -> None:
    LOGGER.info("【AI热重载】正在同步路径并重新加载资源...")
    
    # 强制转换 Path 对象为字符串，防止某些库不支持 Path 对象
    # ALL_AUDIO_PATH, ALL_LOC_PATH, ALL_TASK_PATH 是你在 main.py 开头定义的那个正确的路径
    media_path = str(ALL_AUDIO_PATH)
    loc_path = str(ALL_LOC_PATH)
    task_path = str(ALL_TASK_PATH)
    
    # 打印出来确认一下，这就是你要的 "backend/data/..."
    LOGGER.debug("AI 正在读取: %s", task_path)

    # 使用 API 定义的路径传给 AI 引擎
    ENGINE.media_index, ENGINE.loc_index, ENGINE.task_index, ENGINE.zone_index = load_adaptation_assets(
        media_path,  # 音频路径
        loc_path,    # 终端/区域路径
        task_path,   # 任务路径 (最关键的！)
        loc_path     # 区域路径 (通常和终端是同一个文件)
    )
    
    # 打印一下结果验证
    count = len(ENGINE.task_index) if ENGINE.task_index else 0
    LOGGER.info(f"【AI热重载】完成！当前加载任务数: {count}")

    _reload_engine_schedules()


def _normalize_schedules_payload(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Invalid schedules payload")
    schedules = payload.get("schedules")
    if not isinstance(schedules, list):
        payload["schedules"] = []
    if not isinstance(payload.get("broadcasts"), list):
        payload["broadcasts"] = []
    if not isinstance(payload.get("livecasts"), list):
        payload["livecasts"] = []
    if not isinstance(payload.get("directories"), list):
        payload["directories"] = []
    return payload


def _task_to_all_task_row(task: dict, schedule_name: str) -> dict:
    if not isinstance(task, dict):
        return {}
    starttime = _format_hhmmss(task.get("starttime") or task.get("time") or "")
    return {
        "taskid": str(task.get("taskid") or task.get("id") or ""),
        "prepower": _coerce_int(task.get("prepower"), 0),
        "level": _coerce_int(task.get("level"), 0),
        "volume": _coerce_int(task.get("volume"), 50),
        "priority": _coerce_int(task.get("priority"), 0),
        "datasendmodel": _coerce_int(task.get("datasendmodel") or task.get("datasendmode"), 0),
        "startdate": str(task.get("startdate") or "0-00-00"),
        "enddate": str(task.get("enddate") or "0-00-00"),
        "execmode": _coerce_int(task.get("execmode"), 0),
        "tasktype": _coerce_int(task.get("tasktype"), 1),
        "taskname": str(task.get("taskname") or task.get("customName") or task.get("audio") or ""),
        "starttime": starttime,
        "timelength": str(task.get("timelength") or task.get("length") or "1"),
        "timelengthtype": str(task.get("timelengthtype") or task.get("lengthtype") or "1"),
        "israndomplay": _coerce_int(task.get("israndomplay"), 0),
        "medianame": str(_clean_media_name(task.get("medianame") or task.get("audio") or "")),
        "sechename": str(schedule_name or ""),
        "cmd": _coerce_int(task.get("cmd"), 0),
        "cmdargs": str(task.get("cmdargs") or ""),
        "bandrate": _coerce_int(task.get("bandrate"), 0),
        "liveterminalid": _coerce_int(task.get("liveterminalid") or task.get("terminalid"), 0),
        "liveterminalname": str(task.get("liveterminalname") or ""),
        "samplerate": _coerce_int(task.get("samplerate"), 0),
        "caiboprepower": _coerce_int(task.get("caiboprepower"), 0),
        "taskstate": task.get("taskstate"),
        "state": task.get("state"),
        "enablestate": _coerce_int(task.get("enablestate"), 1),
    }

def _row_to_all_task_row(row: dict, task_type: int) -> dict:
    if not isinstance(row, dict):
        return {}
    
    # 1. 状态处理 (保持不变)
    state_value = row.get("taskstate")
    if state_value is None:
        state_value = row.get("state")
    if state_value is None and row.get("status"):
        state_value = _task_state_from_label(row.get("status"))
    state_value = None if state_value is None else _coerce_int(state_value, _task_state_from_label(row.get("status") or ""))

    # 👇👇👇【核心修复：时长/循环参数保卫战】👇👇👇
    # 先尝试获取原始值 (防止被误杀)
    timelength = row.get("timelength")
    timelengthtype = row.get("timelengthtype")

    # 如果有前端的 View 字段，则以 View 字段为准进行覆盖
    duration_mode = row.get("durationMode")
    if duration_mode:
        if duration_mode == "loop":
            timelength = row.get("loop") or 1
            timelengthtype = "2" # 类型2 = 次数
        else:
            timelength = row.get("duration") or 1
            timelengthtype = "1" # 类型1 = 时长
    
    # 兜底：如果啥都没有，才给默认值
    if timelength is None: timelength = 1
    if timelengthtype is None: timelengthtype = 1
    # 👆👆👆 =========================================

    # 3. 媒体名处理 (保持不变)
    medianame = _join_media_names(row.get("medianames")) or row.get("medianame") or row.get("audio") or ""
    medianame = _clean_media_name(medianame)
    if str(medianame).strip().lower() == "string":
        medianame = ""
    if not medianame:
        candidate = row.get("audio") or row.get("name") or row.get("taskname")
        if candidate:
            medianame = str(candidate)
        else:
            media_id = row.get("mediaid")
            if media_id is not None:
                lookup = _store_media_lookup()
                resolved = lookup.get(str(media_id))
                if resolved:
                    medianame = str(resolved)
    
    # 4. 终端ID处理 (保留刚才修好的逻辑)
    terminal_id = _coerce_int(row.get("liveterminalid") or row.get("terminalid"), 0)
    terminal_name = str(row.get("liveterminalname") or row.get("terminalname") or "")
    terminal_ids: List[str] = []
    terminal_names: List[str] = []
    value_list = row.get("terminalids") or row.get("terminal_ids") or row.get("liveterminalids")
    if isinstance(value_list, list):
        terminal_ids.extend(value_list)
    if terminal_id:
        terminal_ids.append(str(terminal_id))
    terminal_ids = _unique_list([str(value) for value in terminal_ids if value not in (None, "")])
    name_list = row.get("terminalnames") or row.get("terminal_names") or row.get("liveterminalnames")
    if isinstance(name_list, list):
        terminal_names.extend(name_list)
    if terminal_name:
        terminal_names.append(terminal_name)
    terminal_names = _unique_list([str(value) for value in terminal_names if value not in (None, "")])

    payload = {
        "taskid": str(row.get("id") or ""),
        "prepower": 0,
        "level": 0,
        "volume": _coerce_int(row.get("volume"), 50),
        "priority": 0,
        "datasendmodel": 0,
        "startdate": "0-00-00",
        "enddate": "0-00-00",
        "execmode": 0,
        "tasktype": _coerce_int(task_type, 1),
        "taskname": str(row.get("name") or row.get("audio") or ""),
        "starttime": _format_hhmmss(row.get("time") or row.get("starttime") or ""),
        "timelength": str(timelength),          # ✅ 使用修复后的值
        "timelengthtype": str(timelengthtype),  # ✅ 使用修复后的值
        "israndomplay": 0,
        "medianame": str(medianame or ""),
        "sechename": "",
        "cmd": 0,
        "cmdargs": "",
        "bandrate": 0,
        "liveterminalid": terminal_id,
        "liveterminalname": terminal_name,
        "samplerate": 0,
        "caiboprepower": 0,
        "taskstate": state_value,
        "state": state_value,
        "enablestate": state_value if state_value is not None else 1,
    }
    if terminal_ids:
        payload["terminalids"] = terminal_ids
    if terminal_names:
        payload["terminalnames"] = terminal_names
    if isinstance(row.get("location"), list):
        payload["location"] = row.get("location")
    return payload
def _build_all_task_payload(payload: dict) -> dict:
    rows: List[dict] = []
    broadcasts = payload.get("broadcasts") if isinstance(payload, dict) else []
    if isinstance(broadcasts, list):
        for row in broadcasts:
            mapped = _row_to_all_task_row(row, _coerce_int(REMOTE_BROADCAST_TASK_TYPE, 2))
            if mapped:
                rows.append(mapped)
    livecasts = payload.get("livecasts") if isinstance(payload, dict) else []
    if isinstance(livecasts, list):
        for row in livecasts:
            mapped = _row_to_all_task_row(row, _coerce_int(REMOTE_LIVECAST_TASK_TYPE, 3))
            if mapped:
                rows.append(mapped)
    return {"data": rows}


def _engine_all_task_path() -> Optional[Path]:
    cfg = getattr(ENGINE, "cfg", None)
    path = getattr(cfg, "all_task_path", None)
    if not isinstance(path, Path):
        return None
    if path.suffix:
        return path
    return path.with_suffix(".json")


def _engine_asset_path(path: Optional[Path]) -> Optional[Path]:
    if not isinstance(path, Path):
        return None
    if path.suffix:
        return path
    return path.with_suffix(".json")


def _write_engine_asset(path: Optional[Path], payload: object) -> None:
    resolved = _engine_asset_path(path)
    if not resolved:
        return
    if resolved in {ALL_AUDIO_PATH, ALL_LOC_PATH, ALL_TASK_PATH, SCHEDULES_PATH}:
        return
    _write_cache_json(resolved, payload)


def _write_engine_all_audio(payload: object) -> None:
    cfg = getattr(ENGINE, "cfg", None)
    path = getattr(cfg, "all_media_path", None)
    _write_engine_asset(path, payload)


def _write_engine_all_loc(payload: object) -> None:
    cfg = getattr(ENGINE, "cfg", None)
    path = getattr(cfg, "all_zone_path", None)
    _write_engine_asset(path, payload)


def _write_engine_all_task(payload: object) -> None:
    path = _engine_all_task_path()
    if not path or path == ALL_TASK_PATH:
        return
    _write_cache_json(path, payload)


def _write_engine_schedules(payload: object) -> None:
    cfg = getattr(ENGINE, "cfg", None)
    path = getattr(cfg, "schedule_path", None)
    _write_engine_asset(path, payload)


def _ensure_all_task_payload() -> None:
    payload = _store_get("all_task")
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return
    schedules_payload = _store_get("broadcast_schedules")
    if not isinstance(schedules_payload, dict):
        return
    all_task_payload = _build_all_task_payload(schedules_payload)
    _store_set("all_task", all_task_payload)
    _write_cache_json(ALL_TASK_PATH, all_task_payload)
    _write_engine_all_task(all_task_payload)


def _normalize_overrides_payload(payload: object) -> dict:
    if not isinstance(payload, dict):
        return {"overrides": []}
    if not isinstance(payload.get("overrides"), list):
        payload["overrides"] = []
    return payload


def _build_schedules_summary_payload(payload: dict) -> dict:
    schedules = payload.get("schedules")
    if not isinstance(schedules, list):
        schedules = []
    summary = []
    for index, schedule in enumerate(schedules):
        if not isinstance(schedule, dict):
            continue
        name = schedule.get("schedule_name") or schedule.get("name") or f"方案{index + 1}"
        tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []
        summary.append({
            "schedule_name": name,
            "status": schedule.get("status") or "启用",
            "tasks": [],
            "tasks_loaded": False,
            "task_count": len(tasks),
        })
    return {
        "version": payload.get("version") or "1.0",
        "generated_at": payload.get("generated_at") or _now_str(),
        "schedules": summary,
        "broadcasts": [],
        "livecasts": [],
    }


def _sync_remote_data(force: bool = False, keys: Optional[List[str]] = None) -> Dict[str, bool]:
    if not _remote_enabled():
        return {}
    targets = {
        "all_audio": {
            "fetcher": _fetch_remote_all_audio,
            "path": ALL_AUDIO_PATH,
            "normalize": None,
            "force": True,
        },
        "all_loc": {
            "fetcher": _fetch_remote_all_loc,
            "path": ALL_LOC_PATH,
            "normalize": None,
            "force": True,
        },
        "broadcast_schedules": {
            "fetcher": _fetch_remote_schedule_payload,
            "path": SCHEDULES_PATH,
            "normalize": _normalize_schedules_payload,
            "force": False,
        },
    }
    if keys is None:
        keys = list(targets.keys())
    results: Dict[str, bool] = {}
    for key in keys:
        target = targets.get(key)
        if not target:
            continue
        fetcher = target["fetcher"]
        try:
            if force and target["force"]:
                payload = fetcher(force=True)
            else:
                payload = fetcher()
        except HTTPException as exc:
            LOGGER.warning("Remote sync failed for %s: %s", key, exc)
            results[key] = False
            continue
        if not isinstance(payload, (dict, list)):
            LOGGER.warning("Remote sync returned invalid payload for %s", key)
            results[key] = False
            continue
        normalize = target.get("normalize")
        if normalize:
            payload = normalize(payload)
        _store_set(key, payload)
        path = target.get("path")
        if isinstance(path, Path):
            _write_cache_json(path, payload)
        if key == "broadcast_schedules":
            if isinstance(payload, dict):
                all_task_payload = _build_all_task_payload(payload)
                _store_set("all_task", all_task_payload)
                _write_cache_json(ALL_TASK_PATH, all_task_payload)
                _write_engine_all_task(all_task_payload)
                _write_engine_schedules(payload)
            _reload_engine_schedules()
        if key == "all_audio":
            _write_engine_all_audio(payload)
        if key == "all_loc":
            _write_engine_all_loc(payload)
            REMOTE_CACHE.pop("terminal_map", None)
            REMOTE_CACHE.pop("terminal_lookup", None)
            TTL_CACHE.pop("terminalinfo_payload", None)
        results[key] = True
    return results


def _init_data_store() -> None:
    _store_load_from_file("all_audio")
    _store_load_from_file("all_loc")
    _store_load_from_file("all_task")
    _store_load_from_file("broadcast_schedules", normalize=_normalize_schedules_payload)
    _store_load_from_file("task_overrides", normalize=_normalize_overrides_payload, default={"overrides": []})
    _ensure_all_task_payload()
    if not _remote_enabled():
        return
    missing = [
        key for key in ("all_audio", "all_loc", "broadcast_schedules") if _store_get(key) is None
    ]
    if missing:
        _sync_remote_data(force=True, keys=missing)

    def _background_sync() -> None:
        interval = REMOTE_AUTO_SYNC_SECONDS
        if interval <= 0:
            return
        while True:
            try:
                _sync_remote_data(force=True)
            except Exception as exc:
                LOGGER.warning("Auto sync failed: %s", exc)
            time.sleep(interval)

    threading.Thread(target=_background_sync, daemon=True).start()



@app.on_event("startup")
def _startup_load_data() -> None:
    _init_data_store()


def _remote_media_map() -> dict:
    cached = _cache_get("media_map")
    if isinstance(cached, dict):
        return cached
    items = _remote_mediainfo_items()
    mapping = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("medianame") or item.get("media_name")
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        if name and media_id is not None:
            mapping[str(name)] = str(media_id)
    _cache_set("media_map", mapping)
    return mapping


def _remote_media_lookup() -> dict:
    cached = _cache_get("media_lookup")
    if isinstance(cached, dict):
        return cached
    items = _remote_mediainfo_items()
    lookup = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        name = item.get("name") or item.get("medianame") or item.get("media_name")
        if media_id is not None and name:
            lookup[str(media_id)] = str(name)
    _cache_set("media_lookup", lookup)
    return lookup


def _store_media_lookup() -> dict:
    payload = _store_get("all_audio")
    items = _remote_data_list(payload)
    lookup = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        name = item.get("name") or item.get("medianame") or item.get("media_name")
        if media_id is not None and name:
            lookup[str(media_id)] = str(name)
    return lookup


def _store_terminalinfo_items() -> list:
    payload = _store_get("all_loc")
    if payload is None:
        payload = _read_json_optional(ALL_LOC_PATH)
    return _remote_data_list(payload)


def _remote_terminal_map() -> dict:
    cached = _cache_get("terminal_map")
    if isinstance(cached, dict):
        return cached
    items = _remote_terminalinfo_items()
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
            compact = _compact_text(name_str)
            if compact:
                mapping[compact] = str(terminal_id)
        if ip:
            ip_str = str(ip)
            mapping[ip_str] = str(terminal_id)
            compact = _compact_text(ip_str)
            if compact:
                mapping[compact] = str(terminal_id)
    _cache_set("terminal_map", mapping)
    return mapping
def _check_terminal_online_status(terminal_ids: List[str]) -> Tuple[List[str], List[str]]:
    """
    检查终端的网络连接状态
    返回: (在线终端ID列表, 离线终端名称列表)
    """
    if not terminal_ids:
        return [], []
    
    # 获取终端信息
    try:
        items = _remote_terminalinfo_items()
    except HTTPException:
        # 如果获取失败，假设全部在线，不阻断播放
        return terminal_ids, []
    
    # 建立 ID -> 终端信息 的映射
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
            # 【修复问题#4】找不到终端信息时的保守策略：记为离线而非假设在线
            # 这样可以更早地发现问题并告知用户
            offline_names.append(f"终端{term_id_str}(未找到)")
            continue
        
        # 检查 netstate: 1=连接, 0=未连接
        netstate = info.get("netstate")
        name = info.get("name") or info.get("ip") or f"终端{term_id_str}"
        
        if str(netstate) == "0":
            # 终端离线
            offline_names.append(str(name))
        else:
            # 终端在线
            online_ids.append(term_id_str)
    
    return online_ids, offline_names


def _get_task_terminal_ids(task: dict) -> List[str]:
    """
    从任务中提取所有终端ID
    """
    terminal_ids: List[str] = []
    
    # 1. 从 terminalids 列表获取
    value_list = task.get("terminalids") or task.get("terminal_ids") or task.get("liveterminalids")
    if isinstance(value_list, list):
        terminal_ids.extend([str(v) for v in value_list if v not in (None, "", "0")])
    
    # 2. 从单个终端ID字段获取
    for key in ("liveterminalid", "terminalid", "terminal_id"):
        value = task.get(key)
        if value not in (None, "", 0, "0"):
            terminal_ids.append(str(value))
    
    # 3. 从 location 中提取（如果是数字ID）
    location = task.get("location")
    if isinstance(location, list):
        for entry in location:
            if isinstance(entry, list) and entry:
                candidate = entry[-1]  # 取最后一个元素（通常是终端名或ID）
            else:
                candidate = entry
            if candidate and str(candidate).isdigit():
                terminal_ids.append(str(candidate))
    
    return _unique_list([v for v in terminal_ids if v])

def _remote_terminal_lookup() -> dict:
    cached = _cache_get("terminal_lookup")
    if isinstance(cached, dict):
        return cached
    items = _remote_terminalinfo_items()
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
    _cache_set("terminal_lookup", lookup)
    return lookup


def _format_hhmm(value: str) -> str:
    if not value:
        return ""
    text = str(value)
    if len(text) >= 5:
        return text[:5]
    return text


def _duration_minutes(value: object) -> int:
    try:
        number = float(value)
    except Exception:
        return 0
    if number >= 60:
        return max(1, round(number / 60))
    return max(1, round(number))


def _location_paths_from_terminals(terminal_ids: list, terminal_lookup: dict) -> list:
    locations = []
    for term_id in terminal_ids:
        lookup = terminal_lookup.get(str(term_id)) if terminal_lookup else None
        if not lookup:
            continue
        name = lookup.get("name")
        zone = lookup.get("zone")
        if name is None:
            continue
        if zone is not None and zone != "":
            locations.append([_zone_label(zone), str(name)])
        else:
            locations.append([str(name)])
    return locations


def _zone_label(zone: object) -> str:
    text = str(zone)
    mapping = {
        "0": "区域零",
        "1": "区域一",
        "2": "区域二",
        "3": "区域三",
        "4": "区域四",
        "5": "区域五",
        "6": "区域六",
        "7": "区域七",
        "8": "区域八",
        "9": "区域九",
    }
    if text in mapping:
        return mapping[text]
    return f"区域{text}"
def _terminal_ids_from_taskterminal(task_terminal: object) -> List[str]:
    """从 taskterminal 列表中提取所有终端ID"""
    if not isinstance(task_terminal, list):
        return []
    ids: List[str] = []
    for terminal_item in task_terminal:
        if not isinstance(terminal_item, dict):
            continue
        terminal_id = (
            terminal_item.get("terminalid")
            or terminal_item.get("terminal_id")
            or terminal_item.get("id")
        )
        if terminal_id is not None:
            ids.append(str(terminal_id))
    return _unique_list([value for value in ids if value not in (None, "")])


def _terminal_names_from_taskterminal(task_terminal: object) -> List[str]:
    """从 taskterminal 列表中提取所有终端名称"""
    if not isinstance(task_terminal, list):
        return []
    names: List[str] = []
    for terminal_item in task_terminal:
        if not isinstance(terminal_item, dict):
            continue
        name = terminal_item.get("terminalname") or terminal_item.get("name")
        if name:
            names.append(str(name))
    return _unique_list([value for value in names if value])

def _remote_task_terminal_ids(task_id: str) -> list:
    if not task_id:
        return []
    try:
        resp = _remote_request("GET", f"/task/taskterminal/{task_id}")
        LOGGER.debug("查任务 %s 的终端，结果: %s", task_id, resp)
    except HTTPException:
        return []
    items = _remote_data_list(resp)
    ids = []
    for item in items:
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("terminalid") or item.get("id") or item.get("terminal_id")
        if terminal_id is not None:
            ids.append(terminal_id)
    return ids


def _remote_task_media_ids(task_id: str) -> list:
    if not task_id:
        return []
    try:
        resp = _remote_request("GET", f"/task/taskmusic/{task_id}")
    except HTTPException:
        return []
    items = _remote_data_list(resp)
    ids = []
    for item in items:
        if not isinstance(item, dict):
            continue
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        if media_id is not None:
            ids.append(media_id)
    return ids


def _remote_taskinfo_items_with_links(
    task_type: int,
    fill_media: bool = True,
    fill_terminal: bool = True,
) -> list:
    items = _remote_taskinfo_items(task_type)
    if not items:
        return []
    media_missing: List[str] = []
    terminal_missing: List[str] = []
    item_map: Dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        task_id = item.get("taskid") or item.get("id")
        if not task_id:
            continue
        if item.get("mediaid") is None:
            task_media = item.get("taskmedia") or item.get("taskMedia")
            if isinstance(task_media, list) and task_media:
                media_item = task_media[0]
                if isinstance(media_item, dict):
                    media_id = media_item.get("mediaid") or media_item.get("media_id") or media_item.get("id")
                    if media_id is not None:
                        item["mediaid"] = media_id
        task_id_str = str(task_id)
        item_map[task_id_str] = item
        if fill_media and item.get("mediaid") is None:
            media_missing.append(task_id_str)
        direct_terminal = (
            item.get("terminalid")
            or item.get("liveterminalid")
            or item.get("terminal_id")
            or item.get("ttsterminal")
        )
        if direct_terminal is None:
            task_terminal = item.get("taskterminal") or item.get("taskTerminal")
            if isinstance(task_terminal, list) and task_terminal:
                terminal_item = task_terminal[0]
                if isinstance(terminal_item, dict):
                    terminal_id = (
                        terminal_item.get("terminalid")
                        or terminal_item.get("terminal_id")
                        or terminal_item.get("id")
                    )
                    if terminal_id is not None:
                        item["liveterminalid"] = terminal_id
                        direct_terminal = terminal_id
        if fill_terminal and direct_terminal is None:
            terminal_missing.append(task_id_str)
    unique_media = _unique_list(media_missing)
    if unique_media and fill_media:
        fetched_media = _parallel_map(unique_media, _remote_task_media_ids)
        for task_id, media_ids in zip(unique_media, fetched_media):
            if not media_ids:
                continue
            item = item_map.get(task_id)
            if item is not None and item.get("mediaid") is None:
                item["mediaid"] = media_ids[0]
    unique_terminal = _unique_list(terminal_missing)
    if unique_terminal and fill_terminal:
        fetched_terminal = _parallel_map(unique_terminal, _remote_task_terminal_ids)
        for task_id, terminal_ids in zip(unique_terminal, fetched_terminal):
            if not terminal_ids:
                continue
            item = item_map.get(task_id)
            if not item:
                continue
            if (
                item.get("liveterminalid") is None
                and item.get("terminalid") is None
                and item.get("terminal_id") is None
            ):
                item["liveterminalid"] = terminal_ids[0]
    return items


def _apply_media_lookup_to_schedules(schedules: list, media_lookup: dict) -> None:
    if not isinstance(schedules, list) or not media_lookup:
        return
    for sched in schedules:
        tasks = sched.get("tasks") if isinstance(sched, dict) else None
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if not isinstance(task, dict):
                continue
            audio = task.get("audio")
            if audio and audio not in {task.get("taskname"), task.get("customName")}:
                continue
            media_name = task.get("medianame") or media_lookup.get(str(task.get("mediaid")), "")
            if media_name:
                task["audio"] = media_name
def _apply_terminal_lookup_to_schedules(schedules: list, terminal_lookup: dict) -> None:
    """为调度任务填充多终端信息（terminalids + location）"""
    if not isinstance(schedules, list) or not terminal_lookup:
        return
    for sched in schedules:
        tasks = sched.get("tasks") if isinstance(sched, dict) else None
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if not isinstance(task, dict):
                continue
            terminal_ids: List[str] = []
            value_list = task.get("terminalids") or task.get("terminal_ids") or task.get("liveterminalids")
            if isinstance(value_list, list):
                terminal_ids.extend(value_list)
            task_terminal = task.get("taskterminal") or task.get("taskTerminal")
            terminal_ids.extend(_terminal_ids_from_taskterminal(task_terminal))
            for key in ("liveterminalid", "terminalid", "terminal_id"):
                value = task.get(key)
                if value not in (None, ""):
                    terminal_ids.append(value)
            terminal_ids = _unique_list([
                str(value)
                for value in terminal_ids
                if value not in (None, "") and str(value) != "0"
            ])
            if not terminal_ids:
                continue
            task["terminalids"] = terminal_ids
            if not task.get("liveterminalid"):
                task["liveterminalid"] = terminal_ids[0]
            location = _location_paths_from_terminals(terminal_ids, terminal_lookup)
            if location:
                task["location"] = location
            terminal_names: List[str] = []
            for terminal_id_value in terminal_ids:
                lookup = terminal_lookup.get(str(terminal_id_value)) if terminal_lookup else None
                if isinstance(lookup, dict) and lookup.get("name"):
                    terminal_names.append(str(lookup.get("name")))
            terminal_names = _unique_list([value for value in terminal_names if value])
            if terminal_names:
                task["terminalnames"] = terminal_names
                if not task.get("liveterminalname"):
                    task["liveterminalname"] = terminal_names[0]

def _normalize_view_task(task: dict) -> dict:
    """
    前端视图数据清洗器：把数据库的 Raw 字段翻译成前端 Vue 需要的 View 字段
    """
    if not isinstance(task, dict):
        return {}
    
    # 1. 翻译名字 (taskname -> name)
    if not task.get("name") and task.get("taskname"):
        task["name"] = str(task.get("taskname"))
    
    # 2. 翻译音频 (medianame -> audio)
    if not task.get("audio"):
        task["audio"] = str(task.get("medianame") or task.get("taskname") or "")

    # 3. 翻译时间 (starttime -> time)
    if not task.get("time") and task.get("starttime"):
        task["time"] = _format_hhmm(task.get("starttime"))

    # 4. 翻译时长模式 (timelengthtype -> durationMode)
    if not task.get("durationMode"):
        # 默认值处理
        tl_type = str(task.get("timelengthtype", "1"))
        tl_val = _coerce_int(task.get("timelength"), 1)
        
        if tl_type == "2": # 类型2代表循环次数
            task["durationMode"] = "loop"
            task["loop"] = tl_val
            task["duration"] = "1"
        else: # 其他代表时长
            task["durationMode"] = "duration"
            task["duration"] = str(_duration_minutes(tl_val))
            task["loop"] = 1
            
    # 5. 确保 id 存在
    if not task.get("id") and task.get("taskid"):
        task["id"] = task.get("taskid")

    return task
def _map_remote_taskinfo_items(items: list, media_lookup: dict, terminal_lookup: dict, kind: str) -> list:
    LOGGER.debug("终端字典内容: %s", terminal_lookup)
    rows = []
    media_cache: Dict[str, list] = {}
    media_name_cache: Dict[str, list] = {}
    terminal_cache: Dict[str, list] = {}
    media_fetch_ids: List[str] = []
    terminal_missing: List[str] = []
    store_media_lookup = _store_media_lookup()

    # === 【新增步骤 1】建立本地数据备份索引 ===
    # 目的：如果远端返回的 ID 是 0，我们就去本地找找看有没有旧数据，用来填补空白
    local_backup = {}
    try:
        local_payload = _store_get("all_task")
        if isinstance(local_payload, dict):
            for t in local_payload.get("data", []):
                if isinstance(t, dict) and t.get("taskid"):
                    local_backup[str(t["taskid"])] = t
    except Exception:
        pass

    # === 第一轮遍历：检查缺失数据并尝试从本地回填 ===
    for item in items or []:
        if not isinstance(item, dict) or not _has_task_details(item):
            continue
        
        task_id = str(item.get("taskid") or item.get("id") or "")
        if not task_id:
            continue

        # 1. 尝试回填 Media ID (如果远端是 0 或 None)
        remote_mid = item.get("mediaid")
        if remote_mid is None or str(remote_mid) == "0":
            # 远端没数据，查查本地备份
            if task_id in local_backup:
                local_mid = local_backup[task_id].get("mediaid")
                if local_mid and str(local_mid) != "0":
                    item["mediaid"] = local_mid # 回填成功！
                # 【修复问题#2】级联回填其他媒体信息字段
                if not item.get("medianame"):
                    local_name = local_backup[task_id].get("medianame")
                    if local_name:
                        item["medianame"] = local_name
        
        # 2. 尝试回填 Terminal ID
        remote_tid = item.get("terminalid") or item.get("liveterminalid") or item.get("terminal_id")
        if remote_tid is None or str(remote_tid) == "0":
            # 远端没数据，查查本地备份
            if task_id in local_backup:
                local_tid = local_backup[task_id].get("liveterminalid")
                if local_tid and str(local_tid) != "0":
                    item["liveterminalid"] = local_tid # 回填成功！
                # 【修复问题#2】级联回填其他终端信息字段
                if not item.get("liveterminalname"):
                    local_term_name = local_backup[task_id].get("liveterminalname")
                    if local_term_name:
                        item["liveterminalname"] = local_term_name
                # 回填终端列表
                if not item.get("terminalids"):
                    local_term_ids = local_backup[task_id].get("terminalids")
                    if local_term_ids:
                        item["terminalids"] = local_term_ids

        # 3. 处理 taskmedia 列表 (你原本的逻辑)
        task_media = item.get("taskmedia") or item.get("taskMedia")
        task_media_ids = []
        task_media_names = []
        if isinstance(task_media, list) and task_media:
            for media_item in task_media:
                if not isinstance(media_item, dict):
                    continue
                m_id = media_item.get("mediaid") or media_item.get("media_id") or media_item.get("id")
                if m_id is not None:
                    task_media_ids.append(m_id)
                m_name = media_item.get("medianame") or media_item.get("name") or media_item.get("media_name")
                if m_name:
                    task_media_names.append(str(m_name))
                if not item.get("medianame") and media_item.get("medianame"):
                    item["medianame"] = media_item.get("medianame")
        
        if task_media_ids:
            media_cache[task_id] = task_media_ids
            if item.get("mediaid") is None:
                item["mediaid"] = task_media_ids[0]
        
        if task_media_names:
            media_name_cache[task_id] = task_media_names

        # 4. 如果还是没有 Media ID，加入待抓取列表 (Deep Fetch)
        if not task_media_ids:
            if item.get("mediaid") is not None and str(item.get("mediaid")) != "0":
                media_cache[task_id] = [item.get("mediaid")]
            
            # 检查是否需要远程抓取
            check_mid = item.get("mediaid")
            if (check_mid is None or str(check_mid) == "0") or REMOTE_TASKINFO_FILL_MEDIA:
                media_fetch_ids.append(task_id)

        # 5. If terminal list missing, fetch from remote
        value_list = item.get("terminalids") or item.get("terminal_ids") or item.get("liveterminalids")
        list_ids: List[str] = []
        if isinstance(value_list, list):
            list_ids.extend([str(value) for value in value_list if value not in (None, "")])
        task_terminal = item.get("taskterminal") or item.get("taskTerminal")
        list_ids.extend(_terminal_ids_from_taskterminal(task_terminal))
        list_ids = _unique_list([str(value) for value in list_ids if value not in (None, "")])
        if REMOTE_TASKINFO_FILL_TERMINAL and not list_ids:
            terminal_missing.append(task_id)

    # === 批量抓取逻辑 (保持不变) ===
    unique_media = _unique_list(media_fetch_ids)
    if unique_media:
        fetched_media = _parallel_map(unique_media, _remote_task_media_ids)
        for task_id, m_ids in zip(unique_media, fetched_media):
            normalized = _normalize_str_list(m_ids)
            if not normalized: continue
            if task_id in media_cache:
                media_cache[task_id] = _normalize_str_list(media_cache[task_id] + normalized)
            else:
                media_cache[task_id] = normalized

    unique_terminal = _unique_list(terminal_missing)
    if unique_terminal:
        fetched_terminal = _parallel_map(unique_terminal, _remote_task_terminal_ids)
        for task_id, t_ids in zip(unique_terminal, fetched_terminal):
            terminal_cache[task_id] = t_ids or []

    # === 第二轮遍历：构建最终结果 ===
    for idx, item in enumerate(items or []):
        if not isinstance(item, dict) or not _has_task_details(item):
            continue
        
        task_id = item.get("taskid") or item.get("id") or f"{kind}-{idx}"
        task_id_str = str(task_id)
        
        # 1. 确定最终的 Media ID
        media_ids = _normalize_str_list(media_cache.get(task_id_str))
        if not media_ids:
            direct_media_id = item.get("mediaid")
            if direct_media_id is not None and str(direct_media_id) != "0":
                media_ids = _normalize_str_list([direct_media_id])
        
        # 2. 确定 Media Names (用于前端 audio 字段)
        media_names = []
        for media_id_value in media_ids:
            resolved = store_media_lookup.get(str(media_id_value)) or media_lookup.get(str(media_id_value))
            if resolved:
                media_names.append(str(resolved))
        
        cached_names = media_name_cache.get(task_id_str, [])
        if cached_names:
            media_names.extend(cached_names)
        
        item_medianame = item.get("medianame")
        if item_medianame:
            media_names.append(str(item_medianame))
            
        media_names = _normalize_str_list(media_names)
        
        # 如果还没找到名字，尝试从本地备份里找
        if not media_names and task_id_str in local_backup:
            bak_name = local_backup[task_id_str].get("medianame")
            if bak_name:
                media_names.append(str(bak_name))

        audio = _join_media_names(media_names)
        media_id = media_ids[0] if media_ids else None

        # 3. 确定最终的 Terminal IDs
        terminal_ids: List[str] = []
        value_list = item.get("terminalids") or item.get("terminal_ids") or item.get("liveterminalids")
        if isinstance(value_list, list):
            terminal_ids.extend([str(value) for value in value_list if value not in (None, "")])
        task_terminal = item.get("taskterminal") or item.get("taskTerminal")
        terminal_ids.extend(_terminal_ids_from_taskterminal(task_terminal))
        cache_ids = terminal_cache.get(task_id_str, [])
        if cache_ids:
            terminal_ids.extend([str(value) for value in cache_ids if value not in (None, "")])
        direct_terminal = (
            item.get("terminalid") or item.get("liveterminalid") 
            or item.get("terminal_id") or item.get("ttsterminal")
        )
        if direct_terminal is not None and str(direct_terminal) != "0":
            terminal_ids.append(str(direct_terminal))
        terminal_ids = _unique_list([str(value) for value in terminal_ids if value not in (None, "")])
        if not terminal_ids:
            terminal_ids = [str(value) for value in _remote_task_terminal_ids(task_id_str) if value not in (None, "")]
        terminal_ids = _unique_list([str(value) for value in terminal_ids if value not in (None, "")])
        
        # 4. 构建基础字段
        name = item.get("taskname") or item.get("name") or item.get("medianame") or f"任务{idx + 1}"
        starttime = item.get("starttime") or "00:00:00"
        time_str = _format_hhmm(starttime)
        timelength = item.get("timelength") or item.get("length") or 1
        timelengthtype = item.get("timelengthtype") or item.get("lengthtype")
        
        duration_mode = "loop" if str(timelengthtype) == "2" else "duration"
        loop = int(timelength) if duration_mode == "loop" else 1
        duration = str(_duration_minutes(timelength)) if duration_mode != "loop" else "1"
        volume = _coerce_int(item.get("volume"), 50)
        status = _task_status_from_remote(item)
        
        task_state_int = _coerce_int(item.get("taskstate"), 0) 
        enable_state_int = _coerce_int(item.get("enablestate"), 1)

        location = _location_paths_from_terminals(terminal_ids, terminal_lookup)
        # =======================================================
        # 【核心修复】终极兜底：如果算不出地点，直接用本地备份的地点
        # =======================================================
        if not location and task_id_str in local_backup:
            # 直接读取本地 json 里存好的 location 数组
            bak_loc = local_backup[task_id_str].get("location")
            if bak_loc:
                location = bak_loc
        # =======================================================
        row = {
            "id": task_id,
            "name": str(name),
            "status": status,
            "volume": volume,
            "audio": str(audio),
            "time": time_str,
            "duration": duration,
            "loop": loop,
            "durationMode": duration_mode,
            "location": location,
            "taskstate": task_state_int,
            "enablestate": enable_state_int,
        }
        
        if media_id is not None:
            row["mediaid"] = media_id
        if media_ids and len(media_ids) > 1:
            row["mediaids"] = media_ids
        if media_names:
            row["medianame"] = audio
            if len(media_names) > 1:
                row["medianames"] = media_names
        if terminal_ids:
            row["liveterminalid"] = terminal_ids[0]
            row["terminalids"] = terminal_ids
            terminal_names: List[str] = []
            for terminal_id_value in terminal_ids:
                lookup = terminal_lookup.get(str(terminal_id_value)) if terminal_lookup else None
                if isinstance(lookup, dict) and lookup.get("name"):
                    terminal_names.append(str(lookup.get("name")))
            item_terminal_name = item.get("terminalname") or item.get("liveterminalname")
            if item_terminal_name:
                terminal_names.append(str(item_terminal_name))
            terminal_names = _unique_list([value for value in terminal_names if value])
            if terminal_names:
                row["terminalnames"] = terminal_names
        
        if kind == "broadcast":
            row["emergency"] = False
            
        rows.append(row)
        
    return rows

def _resolve_media_id(task: dict, media_map: dict) -> Optional[str]:
    media_id = task.get("mediaid") or task.get("media_id")
    if media_id is not None:
        return str(media_id)
    audio_name = (
        task.get("audio")
        or task.get("medianame")
        or task.get("taskname")
        or task.get("customName")
        or task.get("name")
    )
    match = _match_media_from_map(audio_name, media_map)
    if match:
        return str(match[0])
    return None


def _resolve_terminal_id(task: dict, terminal_map: dict) -> Optional[str]:
    terminal_id = task.get("liveterminalid") or task.get("terminalid") or task.get("terminal_id")
    if terminal_id is not None:
        return str(terminal_id)
    location = task.get("location")
    if isinstance(location, list) and location:
        entry = location[0]
        if isinstance(entry, list) and entry:
            candidate = entry[-1]
        else:
            candidate = entry
        if candidate:
            candidate_str = str(candidate)
            if candidate_str in terminal_map:
                return str(terminal_map[candidate_str])
            compact = _compact_text(candidate_str)
            if compact and compact in terminal_map:
                return str(terminal_map[compact])
    if terminal_map:
        return next(iter(terminal_map.values()))
    return None


def _compact_text(value: str) -> str:
    if not value:
        return ""
    return re.sub(r"[\s\-_.·•—~]+", "", value).lower()

def _best_text_match(text: str, candidates: List[str]) -> str:
    if not text:
        return ""
    text_lower = text.lower()
    compact_text = _compact_text(text)
    best = ""
    for candidate in candidates:
        cand = str(candidate or "").strip()
        if len(cand) < 2:
            continue
        if cand in text or cand.lower() in text_lower:
            if len(cand) > len(best):
                best = cand
            continue
        cand_compact = _compact_text(cand)
        if cand_compact and cand_compact in compact_text:
            if len(cand) > len(best):
                best = cand
    return best

def _match_media_from_map(audio_name: Optional[str], media_map: dict) -> Optional[Tuple[str, str]]:
    """
    【升级版】使用 difflib 进行高精度模糊匹配，解决“任务一”变“任务二”的问题。
    """
    LOGGER.debug("匹配侦探 - 正在寻找: '%s'", audio_name)
    if not audio_name or not media_map:
        return None
        
    target = str(audio_name).strip()
    target_lower = target.lower()
    
    # === 1. 第一轮：绝对精确匹配 (优先级最高) ===
    # 如果名字一模一样，直接返回，不要犹豫
    for name, media_id in media_map.items():
        if str(name) == target:
            return str(media_id), str(name)

    # === 2. 第二轮：相似度打分 (解决“一”和“二”混淆的问题) ===
    best_score = 0.0
    best_match = None
    
    for name, media_id in media_map.items():
        candidate = str(name)
        
        # 使用 Python 标准库 difflib 计算两个字符串的相似度 (0.0 ~ 1.0)
        # 例如："测试任务一" vs "测试任务一" -> 1.0
        #       "测试任务一" vs "测试任务二" -> 0.8
        score = difflib.SequenceMatcher(None, target, candidate).ratio()
        
        # 只有相似度超过 0.4 (40%) 才算候选，避免匹配到完全不相干的东西
        if score > 0.4 and score > best_score:
            best_score = score
            best_match = (str(media_id), candidate)
            
    # === 3. 第三轮：包含匹配 (兜底) ===
    # 如果相似度都很低（比如用户只说了简称“任务一”），再试一次包含匹配
    if best_match is None:
        best_len_diff = 1000
        for name, media_id in media_map.items():
            candidate = str(name)
            candidate_lower = candidate.lower()
            
            # 双向包含检测
            if target_lower in candidate_lower or candidate_lower in target_lower:
                # 越短的长度差越好
                diff = abs(len(candidate) - len(target))
                if diff < best_len_diff:
                    best_len_diff = diff
                    best_match = (str(media_id), candidate)

    return best_match

def _resolve_media_id_with_fallback(
    task: dict,
    media_map: dict,
    remote_fallback: Optional[dict] = None,
) -> Optional[str]:
    media_id = _resolve_media_id(task, media_map)
    if media_id:
        return str(media_id)
    if not remote_fallback:
        return None
    media_id = remote_fallback.get("mediaid") or remote_fallback.get("media_id")
    if media_id is not None:
        return str(media_id)
    candidate = (
        remote_fallback.get("medianame")
        or remote_fallback.get("taskname")
        or remote_fallback.get("name")
    )
    match = _match_media_from_map(candidate, media_map)
    if match:
        return str(match[0])
    return None

def _weekdays_from_execmode(value: object) -> List[str]:
    """
    从远端的 execmode 位掩码中提取星期列表
    远端实际编码规则：
    - bit0（1）  = 周一
    - bit1（2）  = 周二
    - bit2（4）  = 周三
    - bit3（8）  = 周四
    - bit4（16） = 周五
    - bit5（32） = 周六
    - bit6（64） = 周日
    例: 周一~周五 = 1+2+4+8+16 = 31, 全周 = 127
    """
    try:
        num = int(value)
    except Exception:
        return []
    if num <= 0:
        return []

    mapping = [
        (1,  "周一"),   # bit0
        (2,  "周二"),   # bit1
        (4,  "周三"),   # bit2
        (8,  "周四"),   # bit3
        (16, "周五"),   # bit4
        (32, "周六"),   # bit5
        (64, "周日"),   # bit6
    ]

    days = [label for bit, label in mapping if num & bit]
    return days


def _execmode_from_weekdays(weekdays: object) -> int:
    """
    将星期列表转换为远端的 execmode 位掩码
    远端实际编码规则：
    - bit0（1）  = 周一
    - bit1（2）  = 周二
    - bit2（4）  = 周三
    - bit3（8）  = 周四
    - bit4（16） = 周五
    - bit5（32） = 周六
    - bit6（64） = 周日
    """
    if not isinstance(weekdays, list):
        return 0

    mapping = {
        "周一": 1,    # bit0
        "周二": 2,    # bit1
        "周三": 4,    # bit2
        "周四": 8,    # bit3
        "周五": 16,   # bit4
        "周六": 32,   # bit5
        "周日": 64,   # bit6
        "周天": 64,   # 周日别名
    }
    
    value = 0
    for day in weekdays:
        bit = mapping.get(str(day))
        if bit:
            value |= bit
    return value
def _resolve_terminal_ids(
    task: dict,
    terminal_map: dict,
    remote_fallback: Optional[dict] = None,
) -> list:
    ids: List[str] = []
    # 👇 先处理 terminalids 列表
    value_list = task.get("terminalids") or task.get("terminal_ids") or task.get("liveterminalids")
    if isinstance(value_list, list):
        ids.extend([str(value) for value in value_list if value not in (None, "")])
    # 👇 再处理单个终端ID
    for key in ("liveterminalid", "terminalid", "terminal_id"):
        value = task.get(key)
        if value is not None:
            ids.append(str(value))
    if remote_fallback:
        # 👇 fallback 也要处理列表
        fallback_list = (
            remote_fallback.get("terminalids")
            or remote_fallback.get("terminal_ids")
            or remote_fallback.get("liveterminalids")
        )
        if isinstance(fallback_list, list):
            ids.extend([str(value) for value in fallback_list if value not in (None, "")])
        for key in ("liveterminalid", "terminalid", "terminal_id"):
            value = remote_fallback.get(key)
            if value is not None:
                ids.append(str(value))
    location = task.get("location")
    if isinstance(location, list):
        for entry in location:
            candidate = None
            if isinstance(entry, list) and entry:
                candidate = entry[-1]
            elif isinstance(entry, str):
                candidate = entry
            if not candidate:
                continue
            candidate_str = str(candidate)
            if terminal_map and candidate_str in terminal_map:
                ids.append(str(terminal_map[candidate_str]))
                continue
            if terminal_map:
                compact = _compact_text(candidate_str)
                if compact and compact in terminal_map:
                    ids.append(str(terminal_map[compact]))
                    continue
            if _is_numeric_id(candidate_str):
                ids.append(str(candidate))
    seen = set()
    ordered: List[str] = []
    for value in ids:
        if not value or value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    if not ordered and terminal_map and remote_fallback:
        for key in ("liveterminalname", "terminalname", "terminal_name"):
            name_value = remote_fallback.get(key)
            if name_value is None:
                continue
            name_str = str(name_value)
            mapped = terminal_map.get(name_str)
            if mapped is None:
                compact = _compact_text(name_str)
                if compact:
                    mapped = terminal_map.get(compact)
            if mapped is not None:
                ordered.append(str(mapped))
                break
    if not ordered and terminal_map:
        ordered.append(str(next(iter(terminal_map.values()))))
    return ordered


def _coerce_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _format_hhmmss(value: str) -> str:
    if not value:
        return ""
    parts = [part.zfill(2) for part in str(value).strip().split(":") if part != ""]
    if len(parts) == 2:
        return f"{parts[0]}:{parts[1]}:00"
    if len(parts) >= 3:
        return f"{parts[0]}:{parts[1]}:{parts[2]}"
    return str(value)


def _encode_date_value(value: str) -> int:
    text = str(value or "").strip()
    if not text or text in {"0-00-00", "0000-00-00"}:
        return 0
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return _coerce_int(text.replace("-", ""), 0)
    return _coerce_int(text, 0)


def _encode_time_value(value: str) -> int:
    text = str(value or "").strip()
    if not text:
        return 0
    parts = [part for part in text.split(":") if part != ""]
    if len(parts) >= 2:
        hh = parts[0].zfill(2)
        mm = parts[1].zfill(2)
        ss = parts[2].zfill(2) if len(parts) >= 3 else "00"
        return _coerce_int(f"{hh}{mm}{ss}", 0)
    return _coerce_int(text, 0)


def _extract_date_range(task: dict) -> tuple[str, str]:
    startdate = task.get("startdate") or task.get("start_date") or ""
    enddate = task.get("enddate") or task.get("end_date") or ""
    if str(startdate) in {"0-00-00", "0000-00-00"}:
        startdate = ""
    if str(enddate) in {"0-00-00", "0000-00-00"}:
        enddate = ""
    date_range = task.get("dateRange")
    if isinstance(date_range, list) and date_range:
        if not startdate:
            startdate = date_range[0]
        if not enddate:
            enddate = date_range[1] if len(date_range) > 1 else date_range[0]
    if startdate and not enddate:
        enddate = startdate
    return str(startdate or ""), str(enddate or "")


def _resolve_terminal_name(task: dict, remote_fallback: Optional[dict] = None) -> str:
    location = task.get("location")
    if isinstance(location, list) and location:
        entry = location[0]
        if isinstance(entry, list) and entry:
            return str(entry[-1])
        if isinstance(entry, str):
            return entry
    if remote_fallback:
        for key in ("liveterminalname", "terminalname", "terminal_name"):
            if remote_fallback.get(key):
                return str(remote_fallback.get(key))
    return ""


def _lookup_name_by_id(mapping: dict, target_id: object) -> str:
    if target_id is None:
        return ""
    target = str(target_id)
    for name, value in mapping.items():
        if str(value) == target:
            return str(name)
    return ""


def _normalize_timelength(task: dict) -> tuple[str, str]:
    timelength = task.get("timelength")
    if timelength is None:
        timelength = task.get("duration")
    timelengthtype = task.get("timelengthtype")
    duration_mode = task.get("durationMode")
    if timelengthtype is None and duration_mode:
        if str(duration_mode) == "loop":
            timelengthtype = 2
        else:
            timelengthtype = 1
    if timelength is None:
        if timelengthtype in (2, "2"):
            timelength = task.get("loop") or 1
        else:
            timelength = task.get("duration") or 1
    return str(timelength), str(timelengthtype if timelengthtype is not None else "")


def _taskinfo_timelength(task: dict) -> tuple[int, int]:
    timelength = task.get("timelength")
    timelengthtype = task.get("timelengthtype")
    if timelength is not None:
        return _coerce_int(timelength, 1), _coerce_int(timelengthtype, 1)
    duration_mode = task.get("durationMode")
    if str(duration_mode) == "loop":
        return _coerce_int(task.get("loop"), 1), 2
    value = _coerce_int(task.get("duration"), 1)
    if REMOTE_TASKINFO_DURATION_AS_SECONDS:
        value = max(1, value * 60)
    return value, 1


def _build_remote_task_payload(
    schedule_name: str,
    task: dict,
    media_map: dict,
    terminal_map: dict,
    remote_fallback: Optional[dict] = None,
) -> dict:
    task_name = (task.get("customName") or task.get("taskname") or task.get("audio") or "").strip()
    if not task_name:
        task_name = f"{schedule_name} task"

    # 👇👇👇 【修改开始】给时间加个默认值，不再报错 👇👇👇
    raw_time = task.get("starttime") or task.get("time") or ""
    starttime = _format_hhmmss(raw_time)
    
    # 如果时间是空的，就默认给一个 "00:00:00"，而不是抛出异常
    if not starttime:
        starttime = "00:00:00"

    # 🛑 删掉（或注释掉）下面这两行原来的报错代码：
    # if not starttime:
    #     raise HTTPException(status_code=400, detail="Missing starttime for remote task sync.")
    # 👆👆👆 【修改结束】 👆👆👆

    startdate, enddate = _extract_date_range(task)
    media_id = _resolve_media_id_with_fallback(task, media_map, remote_fallback)
    terminal_id = _resolve_terminal_id(task, terminal_map)
    if remote_fallback and not terminal_id:
        terminal_id = remote_fallback.get("liveterminalid") or remote_fallback.get("terminalid")

    # ... (后面的代码保持不变，直接照抄原来的即可) ...
    if not startdate and not enddate:
        startdate = "0-00-00"
        enddate = "0-00-00"
    elif startdate and not enddate:
        enddate = startdate
    elif enddate and not startdate:
        startdate = enddate
    if not media_id or not terminal_id:
        raise HTTPException(
            status_code=400,
            detail=f"Missing mediaid or liveterminalid for schedule '{schedule_name}' task '{task_name}'.",
        )
    media_id_value = _coerce_int(media_id, -1)
    terminal_id_value = _coerce_int(terminal_id, -1)
    if media_id_value < 0 or terminal_id_value < 0:
        raise HTTPException(status_code=400, detail="Invalid mediaid or liveterminalid for remote task sync.")
    timelength, timelengthtype = _normalize_timelength(task)
    media_name = task.get("audio") or task.get("medianame") or task.get("taskname") or task_name
    if remote_fallback and not media_name:
        media_name = remote_fallback.get("medianame") or remote_fallback.get("taskname") or ""
    media_name = media_name or _lookup_name_by_id(media_map, media_id_value)
    terminal_name = _resolve_terminal_name(task, remote_fallback=remote_fallback)
    if not terminal_name:
        terminal_name = _lookup_name_by_id(terminal_map, terminal_id_value)
    cmdargs = task.get("cmdargs") or 0
    execmode_value = task.get("execmode")
    if execmode_value in (None, "", 0, "0"):
        weekdays_value = task.get("weekdays")
        if isinstance(weekdays_value, list) and weekdays_value:
            execmode_value = _execmode_from_weekdays(weekdays_value)
    payload = {
        "taskname": task_name,
        "sechename": schedule_name,
        "starttime": starttime,
        "startdate": startdate,
        "enddate": enddate,
        "mediaid": media_id_value,
        "liveterminalid": terminal_id_value,
        "execmode": _coerce_int(execmode_value, 0),
        "tasktype": _coerce_int(task.get("tasktype"), 1),
        "volume": _coerce_int(task.get("volume"), 50),
        "priority": _coerce_int(task.get("priority"), 0),
        "datasendmodel": _coerce_int(task.get("datasendmodel"), 0),
        "prepower": _coerce_int(task.get("prepower"), 0),
        "level": _coerce_int(task.get("level"), 0),
        "israndomplay": _coerce_int(task.get("israndomplay"), 0),
        "medianame": str(media_name or "0"),
        "liveterminalname": str(terminal_name or "0"),
        "timelength": _coerce_int(timelength, 0),
        "timelengthtype": _coerce_int(timelengthtype, 0),
        "cmd": _coerce_int(task.get("cmd"), 0),
        "cmdargs": _coerce_int(cmdargs, 0),
        "bandrate": _coerce_int(task.get("bandrate"), 0),
        "samplerate": _coerce_int(task.get("samplerate"), 0),
        "caiboprepower": _coerce_int(task.get("caiboprepower"), 0),
    }
    return payload

def _remote_extract_taskid(payload: object) -> Optional[str]:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list) and data:
            item = data[0]
            if isinstance(item, dict):
                value = item.get("taskid") or item.get("id")
                if value is not None:
                    return str(value)
        for key in ("taskid", "id"):
            value = payload.get(key)
            if value is not None:
                return str(value)
    return None

def _build_remote_taskinfo_payload(
    kind: str,
    task: dict,
    media_map: dict,
    terminal_map: dict,
    remote_fallback: Optional[dict] = None,
) -> tuple[dict, list, str]:
    # 1. Basic Name & Time Extraction
    task_name = (task.get("name") or task.get("taskname") or task.get("customName") or task.get("audio") or "").strip()
    if not task_name:
        task_name = f"{kind} task"
    
    # 👇👇👇 【修改开始】给时间加个默认值，不再报错 👇👇👇
    raw_time = task.get("time") or task.get("starttime") or ""
    starttime = _format_hhmmss(raw_time)
    
    # 如果时间为空，自动填补为 00:00:00，防止报错
    if not starttime:
        starttime = "00:00:00"

    # 🛑 删掉原来这行报错代码：
    # if not starttime:
    #    raise HTTPException(status_code=400, detail="Missing starttime for remote task sync.")
    # 👆👆👆 【修改结束】 👆👆👆

    # 3. Handle IDs
    media_id = _resolve_media_id_with_fallback(task, media_map, remote_fallback)
    if not media_id:
        raise HTTPException(status_code=400, detail=f"Missing mediaid for {kind} task '{task_name}'.")
    
    terminal_ids = _resolve_terminal_ids(task, terminal_map, remote_fallback=remote_fallback)
    if not terminal_ids:
        raise HTTPException(status_code=400, detail="Missing terminalid for remote task sync.")
    
    media_id_value = _coerce_int(media_id, -1)
    terminal_id_value = _coerce_int(terminal_ids[0], -1)

    if media_id_value < 0 or terminal_id_value < 0:
        raise HTTPException(status_code=400, detail="Invalid mediaid or terminalid for remote task sync.")

    # 4. Handle Dates (Keep as String "YYYY-MM-DD", do not convert to Int)
    startdate, enddate = _extract_date_range(task)
    if not startdate or startdate == "0-00-00":
        startdate = datetime.now().strftime("%Y-%m-%d") # Default to today if missing
    if not enddate or enddate == "0-00-00":
        enddate = startdate

    # 5. Resolve Names
    media_name = task.get("audio") or task.get("medianame") or task.get("taskname") or task_name
    if remote_fallback and not media_name:
        media_name = remote_fallback.get("medianame") or remote_fallback.get("taskname") or ""
    media_name = media_name or _lookup_name_by_id(media_map, media_id_value)

    terminal_name = _resolve_terminal_name(task, remote_fallback=remote_fallback)
    if not terminal_name:
        terminal_name = _lookup_name_by_id(terminal_map, terminal_id_value)

    # 6. Helper for safe integer picking
    def pick_int(key: str, default: int) -> int:
        value = task.get(key)
        if value is None and remote_fallback:
            value = remote_fallback.get(key)
        return _coerce_int(value, default)

    # 7. Task Type Logic
    if kind == "broadcast":
        task_type_default = _coerce_int(REMOTE_BROADCAST_TASK_TYPE, 2)
    elif kind == "livecast":
        task_type_default = _coerce_int(REMOTE_LIVECAST_TASK_TYPE, 3)
    else:
        task_type_default = 2
    
    task_type_value = task.get("tasktype")
    if task_type_value is None and remote_fallback:
        task_type_value = remote_fallback.get("tasktype")
    task_type = _coerce_int(task_type_value, task_type_default)

    timelength, timelengthtype = _taskinfo_timelength(task)

    cmdargs_value = task.get("cmdargs")
    if cmdargs_value is None and remote_fallback:
        cmdargs_value = remote_fallback.get("cmdargs")
    cmdargs = _coerce_int(cmdargs_value, 0)

    # 8. Construct Payload (Using Strings for Dates/Times, Removing State fields)
    payload = {
        "taskname": task_name,
        "tasktype": task_type,
        "starttime": starttime,   # Fixed: String
        "startdate": startdate,   # Fixed: String
        "enddate": enddate,       # Fixed: String
        "timelength": str(timelength), # Ensure string if remote expects string
        "timelengthtype": str(timelengthtype),
        "mediaid": media_id_value,
        "medianame": str(media_name or "0"),
        "liveterminalid": terminal_id_value,
        "liveterminalname": str(terminal_name or "0"),
        "volume": pick_int("volume", 50),
        "priority": pick_int("priority", 0),
        "execmode": pick_int("execmode", 0),
        "datasendmodel": pick_int("datasendmodel", 0),
        "prepower": pick_int("prepower", 0),
        "level": pick_int("level", 0),
        "israndomplay": pick_int("israndomplay", 0),
        "isinstancy": pick_int("isinstancy", 2),
        "cmd": pick_int("cmd", 0),
        "cmdargs": cmdargs,
        "bandrate": pick_int("bandrate", 0),
        "samplerate": pick_int("samplerate", 0),
        "caiboprepower": pick_int("caiboprepower", 0),
        # REMOVED: "state", "taskstate", "enablestate" -> These confuse the remote server on POST/PUT
    }

    schedule_name = task.get("sechename") or task.get("schedule_name") or task.get("scheduleName")
    if schedule_name:
        payload["sechename"] = str(schedule_name)

    return payload, terminal_ids, str(media_id_value)
def _fetch_remote_task_state(task_id: int, task_type: int) -> dict:
    """
    Calls the remote endpoint to get the real-time running status of a task.
    """
    payload = {
        "taskid": task_id,
        "tasktype": task_type
    }
    try:
        # Note: Confirm if the URL is 'gettasktatus' (typo) or 'gettaskstatus'
        # I will assume 'gettaskstatus', but check your API docs.
        resp = _remote_request(
            "POST",
            "/task/gettaskstatus",  
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
            allow_retry=False
        )
        # Assuming response is like {"data": {"state": 1, ...}} or direct dict
        if isinstance(resp, dict):
            data = resp.get("data", resp)
            return data if isinstance(data, dict) else {}
        return {}
    except HTTPException:
        return {}

def _remote_delete_task(task_id: str) -> None:
    task_id_value = _coerce_int(task_id, 0)
    payload = {"id": task_id_value, "taskid": task_id_value}
    try:
        _remote_request(
            "DELETE",
            "/task/sechetask",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
            allow_form_retry=False,
        )
    except HTTPException:
        _remote_request("DELETE", "/task/sechetask", params={"id": task_id})


def _remote_add_task(schedule_name: str, task: dict, media_map: dict, terminal_map: dict) -> Optional[str]:
    payload = _build_remote_task_payload(schedule_name, task, media_map, terminal_map)
    task_id_value = _numeric_task_id(task.get("taskid") or task.get("id"))
    if task_id_value > 0:
        payload["taskid"] = task_id_value
    resp = _remote_request(
        "POST",
        "/task/sechetask",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_form_retry=False,
    )
    task_id = _remote_extract_taskid(resp)
    if task_id:
        task["taskid"] = task_id
        task["id"] = task_id
    return task_id


def _remote_update_task(
    task_id: str,
    schedule_name: str,
    task: dict,
    media_map: dict,
    terminal_map: dict,
    remote_fallback: dict,
) -> None:
    payload = _build_remote_task_payload(schedule_name, task, media_map, terminal_map, remote_fallback=remote_fallback)
    task_id_value = _coerce_int(task_id, 0)
    payload["id"] = task_id_value
    payload["taskid"] = task_id_value
    _remote_request(
        "PUT",
        "/task/sechetask",
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
        allow_form_retry=False,
    )


def _remote_taskinfo_items(task_type: int) -> list:
    resp = _remote_request("GET", f"/task/taskinfo/{task_type}")
    return _remote_data_list(resp)



def _remote_delete_taskinfo(task_id: str) -> None:
    task_id_value = _coerce_int(task_id, 0)
    payload = {"id": task_id_value, "taskid": task_id_value}
    try:
        _remote_request(
            "DELETE",
            "/task/taskinfo",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException:
        _remote_request("DELETE", "/task/taskinfo", params={"id": task_id})


def _remote_replace_taskmusic(task_id: str, media_ids: list) -> None:
    task_id_value = _coerce_int(task_id, 0)
    payload = {"id": task_id_value, "taskid": task_id_value}
    try:
        _remote_request(
            "DELETE",
            "/task/taskmusic",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException:
        _remote_request("DELETE", "/task/taskmusic", params={"id": task_id})
    for media_id in media_ids:
        if media_id is None:
            continue
        body = {"id": task_id_value, "taskid": task_id_value, "mediaid": _coerce_int(media_id, 0)}
        _remote_request(
            "POST",
            "/task/taskmusic",
            json_body=None if REMOTE_POST_AS_FORM else body,
            form_body=body if REMOTE_POST_AS_FORM else None,
        )


def _remote_replace_taskterminals(task_id: str, terminal_ids: list) -> None:
    task_id_value = _coerce_int(task_id, 0)
    payload = {"id": task_id_value, "taskid": task_id_value}
    try:
        _remote_request(
            "DELETE",
            "/task/taskterminal",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException:
        _remote_request("DELETE", "/task/taskterminal", params={"id": task_id})
    for terminal_id in terminal_ids:
        if terminal_id is None:
            continue
        body = {
            "id": task_id_value,
            "taskid": task_id_value,
            "terminalid": _coerce_int(terminal_id, 0),
            "area": 0,
            "groupid": 0,
        }
        _remote_request(
            "POST",
            "/task/taskterminal",
            json_body=None if REMOTE_POST_AS_FORM else body,
            form_body=body if REMOTE_POST_AS_FORM else None,
        )


def _remote_add_taskinfo(
    kind: str,
    task: dict,
    media_map: dict,
    terminal_map: dict,
) -> Optional[str]:
    payload, terminal_ids, media_id = _build_remote_taskinfo_payload(kind, task, media_map, terminal_map)
    task_id_value = _numeric_task_id(task.get("taskid") or task.get("id"))
    if task_id_value > 0:
        payload["taskid"] = task_id_value
    resp = _remote_request(
        "POST",
        "/task/taskinfo",
        json_body=None if REMOTE_POST_AS_FORM else payload,  # ← 改这里
        form_body=payload if REMOTE_POST_AS_FORM else None,  # ← 改这里
        allow_form_retry=False,
    )
    task_id = _remote_extract_taskid(resp)
    if task_id:
        task["id"] = task_id
        task["taskid"] = task_id
        _remote_replace_taskmusic(task_id, [media_id])
        _remote_replace_taskterminals(task_id, terminal_ids)
    return task_id


def _remote_update_taskinfo(
    task_id: str,
    kind: str,
    task: dict,
    media_map: dict,
    terminal_map: dict,
    remote_fallback: dict,
) -> None:
    payload, terminal_ids, media_id = _build_remote_taskinfo_payload(
        kind,
        task,
        media_map,
        terminal_map,
        remote_fallback=remote_fallback,
    )
    task_id_value = _coerce_int(task_id, 0)
    payload["id"] = task_id_value
    payload["taskid"] = task_id_value
    _remote_request(
        "PUT",
        "/task/taskinfo",
        json_body=None if REMOTE_POST_AS_FORM else payload,  # ← 改这里
        form_body=payload if REMOTE_POST_AS_FORM else None,  # ← 改这里
        allow_form_retry=False,
    )
    _remote_replace_taskmusic(task_id, [media_id])
    _remote_replace_taskterminals(task_id, terminal_ids)


def _is_numeric_id(value: str) -> bool:
    return str(value).isdigit()


def _numeric_task_id(value: object) -> int:
    if value is None:
        return 0
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits:
        try:
            return int(digits)
        except Exception:
            return 0
    return 0


def _task_id(task: dict) -> str:
    for key in ("taskid", "id", "task_id", "taskId", "sechetaskid"):
        if task.get(key) is not None:
            return str(task.get(key))
    return ""


def _remote_task_changed(desired: dict, remote: dict, payload: dict) -> bool:
    desired_time = str(payload.get("starttime") or "")
    remote_time = str(remote.get("starttime") or "")
    if desired_time and remote_time and desired_time != remote_time:
        return True
    desired_start = str(payload.get("startdate") or "")
    desired_end = str(payload.get("enddate") or "")
    remote_start = str(remote.get("startdate") or "")
    remote_end = str(remote.get("enddate") or "")
    if desired_start and remote_start and desired_start != remote_start:
        return True
    if desired_end and remote_end and desired_end != remote_end:
        return True
    desired_media = str(payload.get("mediaid") or "")
    remote_media = str(remote.get("mediaid") or remote.get("media_id") or "")
    if desired_media and remote_media and desired_media != remote_media:
        return True
    desired_terminal = str(payload.get("liveterminalid") or "")
    remote_terminal = str(remote.get("liveterminalid") or remote.get("terminalid") or "")
    if desired_terminal and remote_terminal and desired_terminal != remote_terminal:
        return True
    return False


def _remote_taskinfo_changed(payload: dict, remote: dict) -> bool:
    def _pick_remote(keys: Tuple[str, ...]) -> Optional[object]:
        for key in keys:
            value = remote.get(key)
            if value not in (None, ""):
                return value
        return None

    checks = [
        ("taskname", ("taskname", "name", "medianame")),
        ("starttime", ("starttime", "start_time", "time", "stime")),
        ("startdate", ("startdate", "start_date", "startDate")),
        ("enddate", ("enddate", "end_date", "endDate")),
        ("mediaid", ("mediaid", "media_id")),
        ("liveterminalid", ("liveterminalid", "terminalid", "terminal_id", "ttsterminal")),
        ("timelength", ("timelength", "length")),
        ("timelengthtype", ("timelengthtype", "lengthtype")),
        ("volume", ("volume",)),
        ("tasktype", ("tasktype",)),
    ]
    for payload_key, remote_keys in checks:
        desired = payload.get(payload_key)
        if desired is None:
            continue
        remote_value = _pick_remote(remote_keys)
        if remote_value is None:
            continue
        if str(desired) != str(remote_value):
            return True
    desired_state = payload.get("state")
    if desired_state is not None:
        remote_state = _pick_remote(("taskstate", "state", "enablestate"))
        if remote_state is not None and str(desired_state) != str(remote_state):
            return True
    return False

def _extract_media_ids_from_task(task: dict) -> list:
    """
    【极简版】只提取单个 mediaid，兼容旧代码的列表接口。
    """
    if not isinstance(task, dict):
        return []
    
    # 只找最显眼的 mediaid
    media_id = task.get("mediaid") or task.get("media_id") or task.get("id")
    
    # 如果找到了，返回一个单元素列表（为了兼容其他函数）
    if media_id is not None and str(media_id) != "0":
        return [str(media_id)]
        
    return []

def _taskinfo_match_key(task: dict) -> Optional[str]:
    if not isinstance(task, dict):
        return None
    name = task.get("taskname") or task.get("name") or task.get("audio") or task.get("medianame") or ""
    name = str(name).strip()
    if not name:
        return None
    raw_time = task.get("starttime") or task.get("start_time") or task.get("time") or task.get("stime") or ""
    time_value = _format_hhmmss(str(raw_time)) if raw_time else ""
    media_id = task.get("mediaid") or task.get("media_id")
    media_name = _clean_media_name(task.get("medianame") or task.get("audio") or "")
    terminal_id = (
        task.get("liveterminalid")
        or task.get("terminalid")
        or task.get("terminal_id")
        or task.get("ttsterminal")
    )
    media_part = ""
    if media_id not in (None, "", 0, "0"):
        media_part = str(_coerce_int(media_id, 0))
    elif media_name:
        media_part = str(media_name)
    terminal_part = ""
    if terminal_id not in (None, "", 0, "0"):
        terminal_part = str(_coerce_int(terminal_id, 0))
    return "|".join([name, time_value, media_part, terminal_part])
def _sync_remote_taskinfo(kind: str, task_type: object, desired_tasks: list) -> None:
    if not isinstance(desired_tasks, list):
        return
    start = time.perf_counter()
    
    # 1. 确定任务类型 ID
    if kind == "livecast":
        task_type_default = _coerce_int(REMOTE_LIVECAST_TASK_TYPE, 3)
    elif kind == "broadcast":
        task_type_default = _coerce_int(REMOTE_BROADCAST_TASK_TYPE, 2)
    else:
        task_type_default = 2
    task_type_value = _coerce_int(task_type, task_type_default)

    # 2. 获取远端现有任务 (带链接信息)
    try:
        remote_items = _remote_taskinfo_items_with_links(
            task_type_value,
            fill_media=True,     # 依然需要，为了对比媒体ID
            fill_terminal=True,  # 依然需要，为了对比终端ID
        )
    except HTTPException:
        remote_items = []

    # 3. 建立索引映射
    remote_map = {str(_task_id(task)): task for task in remote_items if _task_id(task)}
    desired_map = {str(_task_id(task)): task for task in desired_tasks if _task_id(task)}
    
    desired_ids = {task_id for task_id in desired_map if _is_numeric_id(task_id)}
    remote_ids = {task_id for task_id in remote_map if _is_numeric_id(task_id)}

    desired_keys: set[str] = set()
    for task in desired_tasks:
        key = _taskinfo_match_key(task)
        if key:
            desired_keys.add(key)

    remote_keys: Dict[str, List[str]] = {}
    for task_id, task in remote_map.items():
        if not _is_numeric_id(task_id):
            continue
        key = _taskinfo_match_key(task)
        if not key:
            continue
        remote_keys.setdefault(key, []).append(task_id)

    media_map = _remote_media_map()
    terminal_map = _remote_terminal_map()

    # 音量提取小助手
    def _volume_value(task: dict) -> Optional[int]:
        if not isinstance(task, dict): return None
        value = task.get("volume")
        if value in (None, ""): return None
        try: return int(value)
        except: return None

    # 4. 核心同步循环
    for task in desired_tasks:
        task_id = _task_id(task)
        
        # A. 新增任务
        if not task_id or not _is_numeric_id(task_id) or task_id not in remote_map:
            _remote_add_taskinfo(kind, task, media_map, terminal_map)
            continue
            
        # B. 更新任务
        remote_task = remote_map.get(task_id) or {}
        
        # 构建期望的 Payload (这里面只包含单个 mediaid)
        payload, _, _ = _build_remote_taskinfo_payload(
            kind, task, media_map, terminal_map, remote_fallback=remote_task
        )
        
        # 检查1: 基础属性是否变更 (包含 mediaid, time, terminal 等)
        # 注意：这里不需要额外写 media_list_changed 了，因为 payload 里只有单个 mediaid
        # _remote_taskinfo_changed 会自动对比 payload['mediaid'] 和 remote_task['mediaid']
        basic_changed = _remote_taskinfo_changed(payload, remote_task)
        
        # 检查2: 音量是否变更
        desired_volume = _volume_value(task)
        remote_volume = _volume_value(remote_task)
        volume_changed = (desired_volume is not None) and (desired_volume != remote_volume)
        
        # 执行更新
        if basic_changed:
            try:
                _remote_update_taskinfo(task_id, kind, task, media_map, terminal_map, remote_task)
            except HTTPException:
                # 如果更新失败(比如远端被删了)，尝试重建
                _remote_delete_taskinfo(task_id)
                _remote_add_taskinfo(kind, task, media_map, terminal_map)
        
        # 单独处理音量 (如果在更新基础信息时没能同步音量，或者只是音量变了)
        # 这里的逻辑是：如果需要改音量，就发一个专门的音量包，确保万无一失
        if volume_changed and desired_volume is not None:
            try:
                _remote_set_task_volume(task_id, desired_volume)
            except HTTPException:
                pass

    # 5. 删除多余任务
    keep_ids = set(desired_ids)
    if desired_keys:
        for key in desired_keys:
            ids = remote_keys.get(key)
            if ids:
                keep_ids.update(ids)
    # 【修复问题#1】修正删除逻辑：直接计算差集，只要有多余的任务就删除
    tasks_to_delete = remote_ids - keep_ids
    if tasks_to_delete:
        for task_id in tasks_to_delete:
            _remote_delete_taskinfo(task_id)

    _debug_timing("sync remote taskinfo", (time.perf_counter() - start) * 1000, kind=kind)
    
# def _sync_remote_taskinfo(kind: str, task_type: object, desired_tasks: list) -> None:
#     if not isinstance(desired_tasks, list):
#         return
#     start = time.perf_counter()
#     if kind == "livecast":
#         task_type_default = _coerce_int(REMOTE_LIVECAST_TASK_TYPE, 3)
#     elif kind == "broadcast":
#         task_type_default = _coerce_int(REMOTE_BROADCAST_TASK_TYPE, 2)
#     else:
#         task_type_default = 2
#     task_type_value = _coerce_int(task_type, task_type_default)
#     try:
#         remote_items = _remote_taskinfo_items_with_links(
#             task_type_value,
#             fill_media=True,
#             fill_terminal=True,
#         )
#     except HTTPException:
#         remote_items = []
#     remote_map = {str(_task_id(task)): task for task in remote_items if _task_id(task)}
#     desired_map = {str(_task_id(task)): task for task in desired_tasks if _task_id(task)}
#     desired_ids = {task_id for task_id in desired_map if _is_numeric_id(task_id)}
#     remote_ids = {task_id for task_id in remote_map if _is_numeric_id(task_id)}
#     media_map = _remote_media_map()
#     terminal_map = _remote_terminal_map()
#     def _volume_value(task: dict) -> Optional[int]:
#         if not isinstance(task, dict):
#             return None
#         value = task.get("volume")
#         if value in (None, ""):
#             return None
#         try:
#             return int(value)
#         except Exception:
#             return None
#     for task in desired_tasks:
#         task_id = _task_id(task)
#         if not task_id or not _is_numeric_id(task_id) or task_id not in remote_map:
#             _remote_add_taskinfo(kind, task, media_map, terminal_map)
#             continue
#         remote_task = remote_map.get(task_id) or {}
#         payload, _, _ = _build_remote_taskinfo_payload(
#             kind, task, media_map, terminal_map, remote_fallback=remote_task
#         )
#         if _remote_taskinfo_changed(payload, remote_task):
#             try:
#                 _remote_update_taskinfo(task_id, kind, task, media_map, terminal_map, remote_task)
#             except HTTPException:
#                 _remote_delete_taskinfo(task_id)
#                 _remote_add_taskinfo(kind, task, media_map, terminal_map)
#     if desired_ids:
#         for task_id in remote_ids - desired_ids:
#             _remote_delete_taskinfo(task_id)
#     _debug_timing("sync remote taskinfo", (time.perf_counter() - start) * 1000, kind=kind, task_type=task_type_value)

def _sync_remote_schedules(payload: dict) -> None:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid schedules payload.")
    start = time.perf_counter()
    
    # 1. 获取远端数据
    remote_payload = _adapt_remote_schedules(_remote_fetch_schedule_source())
    remote_schedules = remote_payload.get("schedules", []) if isinstance(remote_payload, dict) else []
    
    remote_by_name: Dict[str, List[dict]] = {}
    remote_status_by_name: Dict[str, str] = {}
    
    for sched in remote_schedules:
        if not isinstance(sched, dict): continue
        name = sched.get("schedule_name") or sched.get("name") or sched.get("sechename")
        if not name: continue
        tasks = sched.get("tasks") or []
        remote_by_name[str(name)] = [_normalize_remote_task(t) for t in tasks if isinstance(t, dict)]
        remote_status_by_name[str(name)] = sched.get("status") or "启用"

    media_map = _remote_media_map()
    terminal_map = _remote_terminal_map()
    schedules = payload.get("schedules") or []
    local_schedule_names = {
        str((sched or {}).get("schedule_name") or (sched or {}).get("name"))
        for sched in schedules
        if isinstance(sched, dict) and ((sched.get("schedule_name") or sched.get("name")))
    }

    # 2. 遍历本地作息方案
    for sched in schedules:
        if not isinstance(sched, dict): continue
        schedule_name = sched.get("schedule_name") or sched.get("name")
        if not schedule_name: continue
        schedule_name = str(schedule_name)

        # 确保远端有这个方案
        if schedule_name not in remote_by_name:
            _remote_ensure_schedule(schedule_name)
            try:
                fetched = _remote_fetch_schedule_tasks(schedule_name)
                remote_by_name[schedule_name] = [
                    _normalize_remote_task(t) for t in fetched if isinstance(t, dict)
                ]
            except HTTPException:
                remote_by_name.setdefault(schedule_name, [])
            remote_status_by_name.setdefault(schedule_name, "启用")

        # 同步方案状态 (启用/停用)
        desired_status = sched.get("status") or "启用"
        if schedule_name in remote_status_by_name:
            if _status_enabled(desired_status) != _status_enabled(remote_status_by_name[schedule_name]):
                _remote_set_schedule_status(schedule_name, _status_enabled(desired_status))

        # 3. 同步具体任务
        remote_tasks = remote_by_name.get(schedule_name, [])
        remote_map = {str(_task_id(t)): t for t in remote_tasks if _task_id(t)}
        
        desired_tasks = sched.get("tasks") or []
        desired_map = {str(_task_id(t)): t for t in desired_tasks if _task_id(t)}

        desired_ids = {task_id for task_id in desired_map if _is_numeric_id(task_id)}
        remote_ids = {task_id for task_id in remote_map if _is_numeric_id(task_id)}

        # A. 新增任务
        for task in desired_tasks:
            task_id = _task_id(task)
            if not task_id or not _is_numeric_id(task_id) or task_id not in remote_map:
                _remote_add_task(schedule_name, task, media_map, terminal_map)

        # B. 更新任务
        for task_id in desired_ids:
            remote_task = remote_map.get(task_id)
            desired_task = desired_map.get(task_id)
            if not remote_task or not desired_task: continue
            
            payload_task = _build_remote_task_payload(
                schedule_name, desired_task, media_map, terminal_map, remote_fallback=remote_task
            )
            if _remote_task_changed(desired_task, remote_task, payload_task):
                try:
                    _remote_update_task(task_id, schedule_name, desired_task, media_map, terminal_map, remote_task)
                except HTTPException:
                    _remote_delete_task(task_id)
                    _remote_add_task(schedule_name, desired_task, media_map, terminal_map)

        # C. 👇👇👇【陛下御准：修改点】👇👇👇
        # 原代码：if desired_ids: ... (这会导致本地为空时不执行删除)
        # 新代码：直接计算差集，只要有“多余”的，直接删！
        tasks_to_delete = remote_ids - desired_ids
        if tasks_to_delete:
            # LOGGER.info(f"正在从作息 {schedule_name} 删除 {len(tasks_to_delete)} 个任务...")
            for task_id in tasks_to_delete:
                _remote_delete_task(task_id)

    # D. 删除远端多余作息（本地已删除方案时，清空远端该方案的任务）
    remote_only_names = [name for name in remote_by_name.keys() if name not in local_schedule_names]
    for schedule_name in remote_only_names:
        tasks = remote_by_name.get(schedule_name) or []
        if not tasks:
            try:
                fetched = _remote_fetch_schedule_tasks(schedule_name)
                tasks = [_normalize_remote_task(t) for t in fetched if isinstance(t, dict)]
            except HTTPException:
                tasks = []
        for task in tasks:
            task_id = _task_id(task)
            if task_id and _is_numeric_id(task_id):
                _remote_delete_task(task_id)

    _debug_timing("sync remote schedules", (time.perf_counter() - start) * 1000)

def _read_data_container(path: Path) -> tuple[dict, list]:
    payload = _read_json(path)
    if isinstance(payload, dict):
        items = payload.get("data")
        if isinstance(items, list):
            return payload, items
    if isinstance(payload, list):
        return {"data": payload}, payload
    raise HTTPException(status_code=500, detail=f"Invalid data format in {path.name}")


def _normalize_all_task_payload(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid all_task payload")
    data = payload.get("data")
    if not isinstance(data, list):
        raise HTTPException(status_code=400, detail="Invalid all_task payload")
    payload["data"] = [item for item in data if isinstance(item, dict)]
    return payload


def _next_id(items: list, id_key: str) -> str:
    ids = []
    for item in items:
        if isinstance(item, dict) and item.get(id_key) is not None:
            try:
                ids.append(int(item[id_key]))
            except Exception:
                continue
    return str(max(ids or [0]) + 1)


def _find_item(items: list, id_key: str, item_id: str) -> tuple[int, dict]:
    for idx, item in enumerate(items):
        if isinstance(item, dict) and str(item.get(id_key)) == str(item_id):
            return idx, item
    raise HTTPException(status_code=404, detail=f"{id_key}={item_id} not found")


def _touch_generated_at(payload: dict) -> dict:
    payload["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return payload


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_schedules_payload() -> dict:
    status_code = 503 if _remote_enabled() else 404
    payload = _store_require("broadcast_schedules", "broadcast_schedules", status_code)
    return _normalize_schedules_payload(payload)


def _load_schedules_summary_payload() -> dict:
    payload = _clone_payload(_load_schedules_payload())
    return _build_schedules_summary_payload(payload)


def _load_overrides_payload() -> dict:
    payload = _store_get("task_overrides")
    if payload is None:
        payload = {"overrides": []}
        _store_set("task_overrides", payload)
    return _normalize_overrides_payload(payload)


def _save_overrides_payload(payload: dict) -> None:
    payload = _normalize_overrides_payload(payload)
    _write_json(OVERRIDES_PATH, payload)
    _store_set("task_overrides", payload)


def _find_schedule(payload: dict, name: str) -> Optional[dict]:
    schedules = payload.get("schedules") or []
    for item in schedules:
        if not isinstance(item, dict):
            continue
        sched_name = item.get("schedule_name") or item.get("name")
        if sched_name and str(sched_name) == str(name):
            return item
    return None


def _next_schedule_task_id(payload: dict) -> str:
    max_id = 0
    for schedule in payload.get("schedules", []):
        if not isinstance(schedule, dict):
            continue
        for task in schedule.get("tasks", []) or []:
            if not isinstance(task, dict):
                continue
            task_id = task.get("taskid")
            try:
                max_id = max(max_id, int(task_id))
            except Exception:
                continue
    return str(max_id + 1)


def _parse_datetime(text: str) -> Optional[datetime]:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("T", " "))
    except Exception:
        try:
            return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except Exception:
            return None


def _parse_time_minutes(value: str) -> Optional[int]:
    if not value:
        return None
    text = str(value)
    parts = text.split(":")
    if not parts:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        return None
    return hour * 60 + minute


def _weekday_label(dt: datetime) -> str:
    labels = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    return labels[dt.weekday()] if dt else ""


def _weekday_from_token(token: str) -> Optional[str]:
    if not token:
        return None
    day = "日" if token == "天" else token
    return f"周{day}"


def _extract_weekday_occurrences(text: str) -> List[Dict[str, Any]]:
    if not text:
        return []
    pattern = r"(周|星期|礼拜)([一二三四五六日天])"
    occurrences: List[Dict[str, Any]] = []
    for match in re.finditer(pattern, text):
        label = _weekday_from_token(match.group(2))
        if label:
            occurrences.append({"label": label, "index": match.start()})
    return occurrences

def _date_for_weekday(text: str, weekday_label: str) -> Optional[datetime]:
    """
    根据文本中的星期描述，计算对应的日期
    
    核心原则：
    - "周X" = 本周的该天（不管过去还是未来）
    - "下周X" = 下一个完整周的该天
    - "下下周X" = 下下个完整周的该天
    """
    if not weekday_label:
        return None
    labels = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    if weekday_label not in labels:
        return None
    
    now = datetime.now()
    today_weekday = now.weekday()  # 0=周一, 6=周日
    target_weekday = labels.index(weekday_label)  # 目标是周几
    
    # 检查是否明确指定了"下下周"或"下周"
    has_next_next_week = any(k in text for k in ["下下周", "下下星期", "下下礼拜"])
    has_next_week = any(k in text for k in ["下周", "下星期", "下礼拜", "下个周", "下个星期", "下个礼拜"])
    
    # 计算本周一的日期（作为基准）
    days_to_this_monday = today_weekday  # 今天距离本周一的天数
    this_monday = now - timedelta(days=days_to_this_monday)
    
    if has_next_next_week:
        # 下下周X = 本周一 + 14天 + 星期偏移
        target_monday = this_monday + timedelta(days=14)
        target_date = target_monday + timedelta(days=target_weekday)
    
    elif has_next_week:
        # 下周X = 本周一 + 7天 + 星期偏移
        target_monday = this_monday + timedelta(days=7)
        target_date = target_monday + timedelta(days=target_weekday)
        
    else:
        # 周X = 本周的该天（不管过去还是未来）
        target_date = this_monday + timedelta(days=target_weekday)
    
    return datetime.combine(target_date.date(), datetime.min.time())

def _full_day_range_for_weekday(text: str, weekday_label: str) -> Tuple[Optional[datetime], Optional[datetime]]:
    target_date = _date_for_weekday(text, weekday_label)
    if not target_date:
        return None, None
    start_dt = datetime.combine(target_date.date(), datetime.min.time())
    end_dt = datetime.combine(target_date.date(), datetime.max.time().replace(microsecond=0))
    return start_dt, end_dt


def _is_all_day(text: str) -> bool:
    if not text:
        return False
    return any(k in text for k in ["全部", "所有", "全天", "整天"])


def _extract_weekdays(text: str) -> List[str]:
    if not text:
        return []
    if any(k in text for k in ["每天", "每日", "天天"]):
        return ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    days: set[str] = set()
    if "工作日" in text:
        days.update(["周一", "周二", "周三", "周四", "周五"])
    if "周末" in text or "双休" in text:
        days.update(["周六", "周日"])
    range_pattern = r"(周|星期|礼拜)([一二三四五六日天])\s*(到|至|~|～|-)\s*(周|星期|礼拜)?([一二三四五六日天])"
    order = ["一", "二", "三", "四", "五", "六", "日"]
    for match in re.finditer(range_pattern, text):
        start = "日" if match.group(2) == "天" else match.group(2)
        end = "日" if match.group(5) == "天" else match.group(5)
        if start in order and end in order:
            start_idx = order.index(start)
            end_idx = order.index(end)
            if start_idx <= end_idx:
                span = order[start_idx : end_idx + 1]
            else:
                span = order[start_idx:] + order[: end_idx + 1]
            days.update([f"周{day}" for day in span])
    single_pattern = r"(周|星期|礼拜)([一二三四五六日天])"
    for match in re.finditer(single_pattern, text):
        day = "日" if match.group(2) == "天" else match.group(2)
        days.add(f"周{day}")
    if not days:
        return []
    return [f"周{day}" for day in order if f"周{day}" in days]


def _contains_explicit_date(text: str) -> bool:
    if not text:
        return False
    pattern = (
        r"(今天|明天|后天|大后天|昨天|前天|"
        r"下下周|下下星期|下下礼拜|下周|下星期|下礼拜|下个周|下个星期|下个礼拜|"
        r"本周|这周|本星期|这星期|本礼拜|这礼拜|"
        r"\d{4}-\d{1,2}-\d{1,2}|"
        r"\d{1,2}月\d{1,2}日|\d{1,2}号|\d{1,2}日)"
    )
    return bool(re.search(pattern, text))


_TIME_TOKEN_PATTERN = (
    r"(?:"
    r"(?:下下周|下周|下星期|下礼拜|本周|这周|本星期|这星期|本礼拜|这礼拜|下个周|下个星期|下个礼拜)?"
    r"(?:周|星期|礼拜)?"
    r"[一二三四五六日天]?"
    r")?"
    r"(?:凌晨|早上|上午|中午|下午|晚上|夜里|夜间)?"
    r"(?:\d{1,2}[:：]\d{1,2}|(?:\d{1,2}|[零〇一二两三四五六七八九十]{1,3})点(?:半|一刻|三刻|\d{1,2}分)?)"
)
_TIME_RANGE_RE = re.compile(rf"({_TIME_TOKEN_PATTERN})\s*(?:到|至|~|～|-)\s*({_TIME_TOKEN_PATTERN})")


def _has_week_scope(text: str) -> bool:
    if not text:
        return False
    return any(
        key in text
        for key in [
            "下下周",
            "下下星期",
            "下下礼拜",
            "下周",
            "下星期",
            "下礼拜",
            "下个周",
            "下个星期",
            "下个礼拜",
            "本周",
            "这周",
            "本星期",
            "这星期",
            "本礼拜",
            "这礼拜",
        ]
    )


def _is_recurring_week_text(text: str, weekdays: Optional[List[str]] = None) -> bool:
    if not text:
        return False
    if any(key in text for key in ["每天", "每日", "天天", "工作日", "周末", "双休"]):
        return True
    if re.search(r"(每周|每星期|每礼拜)", text):
        return True
    if weekdays is None:
        weekdays = _extract_weekdays(text)
    if weekdays and len(weekdays) > 1 and not _has_week_scope(text):
        return True
    return False


def _split_migrate_text(text: str) -> Tuple[str, str]:
    if not text:
        return "", ""
    match = re.search(r"(挪到|移到|迁到|迁至|移至|改到|调整到|改为|改成|变更为)", text)
    if match:
        return text[: match.start()], text[match.end() :]
    return text, ""


def _iter_time_ranges(text: str) -> List[Tuple[datetime, datetime, bool]]:
    ranges: List[Tuple[datetime, datetime, bool]] = []
    if not text:
        return ranges
    for match in _TIME_RANGE_RE.finditer(text):
        start_text = match.group(1)
        end_text = match.group(2)
        start_dt = ENGINE._parse_time_point(start_text, None)
        if not start_dt:
            continue
        end_base = start_dt if not ENGINE._contains_date_word(end_text) else None
        end_dt = ENGINE._parse_time_point(end_text, end_base)
        if not end_dt:
            continue
        if end_dt < start_dt and not ENGINE._contains_date_word(end_text):
            end_dt = end_dt + timedelta(days=1)
        date_specific = ENGINE._contains_date_word(match.group(0)) or _contains_explicit_date(match.group(0))
        ranges.append((start_dt, end_dt, date_specific))
    return ranges


def _single_time_from_text(text: str) -> Tuple[Optional[datetime], bool]:
    """
    从文本中提取单个时间点
    
    【修复】优先使用 _date_for_weekday 处理纯"周X"情况，确保不会自动跳过已过日期
    """
    # 1. 先处理时间区间（如"8点到9点"）
    ranges = _iter_time_ranges(text)
    if ranges:
        start_dt, _, date_specific = ranges[0]
        return start_dt, date_specific
    
    # 2. 【新增】检测纯"周X"的情况（没有具体时间点）
    weekday_occ = _extract_weekday_occurrences(text)
    if weekday_occ:
        target_weekday = weekday_occ[0]["label"]
        # 检查是否只有"周X"而没有具体时间（如"8点"）
        has_time = re.search(r'(\d{1,2}[:：]\d{1,2}|\d{1,2}点)', text)
        
        if not has_time:
            # 纯"周五"的情况，使用我们修正后的逻辑
            target_date = _date_for_weekday(text, target_weekday)
            if target_date:
                date_specific = ENGINE._contains_date_word(text) or _contains_explicit_date(text)
                return target_date, date_specific
        else:
            # 有具体时间的情况（如"周五8点"），先确定日期基准
            base_date = _date_for_weekday(text, target_weekday)
            if base_date:
                # 用这个基准日期去解析完整时间
                dt = ENGINE._parse_time_point(text, base_date)
                if dt:
                    date_specific = ENGINE._contains_date_word(text) or _contains_explicit_date(text)
                    return dt, date_specific
    
    # 3. 其他情况（如"明天"、"1月25日"等）还是用 ENGINE 的逻辑
    dt = ENGINE._parse_time_point(text, None)
    if dt:
        date_specific = ENGINE._contains_date_word(text) or _contains_explicit_date(text)
        return dt, date_specific
    
    return None, False


def _time_range_from_slots(slots: dict, prefix: str) -> Tuple[Optional[datetime], Optional[datetime], bool]:
    raw = slots.get(prefix)
    date_specific = bool(raw) and ENGINE._contains_date_word(str(raw))
    start_str = slots.get(f"{prefix}_START")
    end_str = slots.get(f"{prefix}_END")
    if start_str and end_str:
        start_dt = _parse_datetime(str(start_str))
        end_dt = _parse_datetime(str(end_str))
        return start_dt, end_dt, date_specific
    if isinstance(raw, str):
        pair = ENGINE._split_time_range(raw)
        if pair:
            start_dt = ENGINE._parse_time_point(pair[0], None)
            end_base = start_dt if start_dt and not ENGINE._contains_date_word(pair[1]) else None
            end_dt = ENGINE._parse_time_point(pair[1], end_base)
            if start_dt and end_dt and end_dt < start_dt and not ENGINE._contains_date_word(pair[1]):
                end_dt = end_dt + timedelta(days=1)
            return start_dt, end_dt, date_specific
    return None, None, date_specific


def _single_time_from_slots(slots: dict) -> Tuple[Optional[datetime], bool]:
    raw = slots.get("TIME")
    if isinstance(raw, str) and raw:
        date_specific = ENGINE._contains_date_word(raw)
        dt = ENGINE._parse_time_point(raw, None)
        return dt, date_specific
    return None, False


def _task_template(schedule: dict) -> dict:
    tasks = schedule.get("tasks") or []
    if tasks:
        base = tasks[0]
        if isinstance(base, dict):
            return {**base}
    return {
        "all": 1,
        "count": 1,
        "start": 1,
        "state": 0,
        "prepower": 15,
        "datasendmode": 0,
        "enablestate": 1,
        "taskstate": 0,
        "timelength": 1,
        "timelengthtype": 2,
        "execmode": 0,
        "playmode": 0,
        "volume": 50,
        "priority": 10,
        "isinstancy": 2,
    }


def _build_schedule_task(
    schedule: dict,
    payload: dict,
    task_name: str,
    start_dt: datetime,
    date_specific: bool,
    audio_name: str,
    custom_name: str,
    weekdays: Optional[List[str]] = None,
) -> dict:
    template = _task_template(schedule)
    task_id = _next_schedule_task_id(payload)
    task = {**template}
    task["taskid"] = task_id
    task["taskname"] = task_name
    task["customName"] = custom_name
    task["audio"] = audio_name
    if weekdays:
        task["weekdays"] = weekdays
    task["starttime"] = start_dt.strftime("%H:%M:%S")
    if date_specific:
        date_str = start_dt.strftime("%Y-%m-%d")
        task["startdate"] = date_str
        task["enddate"] = date_str
    else:
        task["startdate"] = "0-00-00"
        task["enddate"] = "0-00-00"
    task["enablestate"] = 1
    return task


def _task_matches_range(task: dict, start_dt: datetime, end_dt: datetime, date_specific: bool) -> bool:
    start_minutes = start_dt.hour * 60 + start_dt.minute
    end_minutes = end_dt.hour * 60 + end_dt.minute
    task_minutes = _parse_time_minutes(task.get("starttime"))
    if task_minutes is None:
        return False
    if start_dt.date() == end_dt.date():
        if not (start_minutes <= task_minutes <= end_minutes):
            return False
    else:
        if not (task_minutes >= start_minutes or task_minutes <= end_minutes):
            return False
    if not date_specific:
        return True
    weekdays = task.get("weekdays") if isinstance(task.get("weekdays"), list) else []
    startdate = task.get("startdate")
    enddate = task.get("enddate")
    if weekdays:
        weekday_label = _weekday_label(start_dt)
        if weekday_label and weekday_label not in weekdays:
            return False
        if startdate and enddate and startdate not in ("", "0-00-00") and enddate not in ("", "0-00-00"):
            if startdate != enddate:
                task_start = _parse_datetime(f"{startdate} 00:00:00")
                task_end = _parse_datetime(f"{enddate} 23:59:59")
                if task_start and task_end:
                    return not (task_end < start_dt or task_start > end_dt)
        return True
    if not startdate or startdate == "0-00-00":
        return True
    task_start = _parse_datetime(f"{startdate} 00:00:00")
    task_end = _parse_datetime(f"{enddate} 23:59:59") if enddate and enddate != "0-00-00" else task_start
    if not task_start or not task_end:
        return True
    return not (task_end < start_dt or task_start > end_dt)


def _detect_apply_mode(text: str) -> Optional[str]:
    raw = str(text or "")
    once_words = [
        "\u4e00\u6b21",
        "\u4e00\u6b21\u6027",
        "\u4ec5\u4e00\u6b21",
        "\u53ea\u8fd9\u4e00\u6b21",
        "\u4e34\u65f6",
        "\u672c\u6b21",
        "\u8fd9\u6b21",
    ]
    permanent_words = [
        "\u6c38\u4e45",
        "\u957f\u671f",
        "\u4e00\u76f4",
        "\u4ee5\u540e\u90fd",
        "\u6301\u7eed",
        "\u56fa\u5b9a\u751f\u6548",
    ]
    if any(k in raw for k in once_words):
        return "once"
    if any(k in raw for k in permanent_words):
        return "permanent"
    lowered = raw.lower()
    if "once" in lowered or "one-time" in lowered or "onetime" in lowered:
        return "once"
    if "permanent" in lowered or "always" in lowered or "forever" in lowered:
        return "permanent"
    return None

def _set_pending_action(action: dict) -> None:
    global PENDING_ACTION
    action["created_at"] = _now_str()
    PENDING_ACTION = action


def _clear_pending_action() -> None:
    global PENDING_ACTION
    PENDING_ACTION = None


def _pending_expired(pending: dict) -> bool:
    created = pending.get("created_at")
    dt = _parse_datetime(str(created)) if created else None
    if not dt:
        return True
    return (datetime.now() - dt).total_seconds() > PENDING_EXPIRE_SECONDS


def _summarize_tasks(tasks: List[dict]) -> str:
    names: List[str] = []
    for task in tasks[:5]:
        name = task.get("taskname") or task.get("customName") or task.get("audio") or ""
        time_text = task.get("starttime") or ""
        if name or time_text:
            names.append(f"{time_text} {name}".strip())
    if not names:
        return "未找到任务"
    more = f" 等{len(tasks)}个任务" if len(tasks) > 5 else ""
    return "、".join(names) + more

def _format_action_time(value: object) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if value is None:
        return ""
    return str(value)


def _build_action_range(start: object, end: object, date_specific: Optional[bool]) -> Optional[dict]:
    start_text = _format_action_time(start)
    end_text = _format_action_time(end)
    if not start_text and not end_text:
        return None
    return {
        "start": start_text,
        "end": end_text,
        "date_specific": bool(date_specific) if date_specific is not None else None,
    }


def _build_action_log(
    action: str,
    schedule_name: Optional[str],
    task_ids: List[str],
    time_start: object = None,
    time_end: object = None,
    date_specific: Optional[bool] = None,
    new_time_start: object = None,
    new_time_end: object = None,
    mode: Optional[str] = None,
    details: Optional[dict] = None,
) -> dict:
    return {
        "action": action,
        "schedule_name": str(schedule_name or ""),
        "task_ids": [str(task_id) for task_id in task_ids if task_id not in (None, "")],
        "time_range": _build_action_range(time_start, time_end, date_specific),
        "new_time_range": _build_action_range(new_time_start, new_time_end, date_specific)
        if new_time_start or new_time_end
        else None,
        "mode": mode or "",
        "details": details or {},
    }


def _parse_action_datetime(value: object) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if value in (None, ""):
        return None
    parsed = _parse_datetime(str(value))
    if parsed:
        return parsed
    parsed_date = _parse_iso_date(value)
    if parsed_date:
        return datetime.combine(parsed_date.date(), datetime.min.time())
    return None


def _task_kind_for_once(task: dict) -> str:
    task_type = _coerce_int(task.get("tasktype"), _coerce_int(REMOTE_BROADCAST_TASK_TYPE, 2))
    livecast_type = _coerce_int(REMOTE_LIVECAST_TASK_TYPE, 3)
    return "livecast" if task_type == livecast_type else "broadcast"


def _task_duration_seconds(task: dict) -> int:
    timelength = _coerce_int(task.get("timelength"), 1)
    timelengthtype = _coerce_int(task.get("timelengthtype"), 1)
    if timelengthtype == 2:
        return max(1, timelength) * 60
    if REMOTE_TASKINFO_DURATION_AS_SECONDS:
        return max(1, timelength)
    return max(1, timelength) * 60


def _task_start_datetime(task: dict, fallback: datetime) -> datetime:
    start_text = _format_hhmmss(str(task.get("starttime") or task.get("time") or "")) or "00:00:00"
    start_date = _parse_iso_date(task.get("startdate")) if task.get("startdate") not in (None, "", "0-00-00") else None
    base_date = start_date.date() if start_date else fallback.date()
    try:
        hh, mm, ss = [int(part) for part in start_text.split(":")]
    except Exception:
        hh, mm, ss = 0, 0, 0
    return datetime.combine(base_date, datetime.min.time()).replace(hour=hh, minute=mm, second=ss)


def _task_end_datetime(task: dict, fallback: datetime) -> datetime:
    return _task_start_datetime(task, fallback) + timedelta(seconds=_task_duration_seconds(task))


def _tasks_window(tasks: List[dict], fallback: datetime) -> Tuple[Optional[datetime], Optional[datetime]]:
    starts: List[datetime] = []
    ends: List[datetime] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        starts.append(_task_start_datetime(task, fallback))
        ends.append(_task_end_datetime(task, fallback))
    if not starts or not ends:
        return None, None
    return min(starts), max(ends)


def _build_once_shadow_task(source_task: dict, shadow_start: datetime) -> dict:
    shadow = _clone_payload(source_task) if isinstance(source_task, dict) else {}
    shadow.pop("id", None)
    shadow.pop("taskid", None)
    date_text = shadow_start.strftime("%Y-%m-%d")
    shadow["starttime"] = shadow_start.strftime("%H:%M:%S")
    shadow["startdate"] = date_text
    shadow["enddate"] = date_text
    shadow["execmode"] = 0
    shadow["weekdays"] = []
    shadow["priority"] = 100
    shadow["isinstancy"] = 2

    media_id = shadow.get("mediaid")
    if media_id in (None, "", 0, "0"):
        source_id = _task_id(source_task)
        media_ids = _remote_task_media_ids(source_id) if source_id else []
        if media_ids:
            shadow["mediaid"] = str(media_ids[0])

    terminal_ids = _get_task_terminal_ids(shadow)
    if not terminal_ids:
        source_id = _task_id(source_task)
        remote_ids = _remote_task_terminal_ids(source_id) if source_id else []
        terminal_ids = _unique_list([str(item) for item in remote_ids if str(item).strip() and str(item).strip() != "0"])
    if terminal_ids:
        shadow["terminalids"] = terminal_ids
        shadow["liveterminalid"] = str(terminal_ids[0])
    return shadow


def _remote_schedule_enabletask(
    task_ids: List[str],
    enstate: int,
    start_dt: datetime,
    dry_run: bool = False,
    source_task_ids: Optional[List[str]] = None,
) -> List[dict]:
    clean_ids = _unique_list([str(item).strip() for item in task_ids if str(item).strip()])
    if not clean_ids:
        return []
    if not isinstance(start_dt, datetime):
        parsed = _parse_action_datetime(start_dt)
        if not parsed:
            raise HTTPException(status_code=400, detail="Invalid schedule enabletask datetime.")
        start_dt = parsed
    state_value = 1 if _coerce_int(enstate, 0) != 0 else 0
    payloads: List[dict] = []
    for start in range(0, len(clean_ids), 90):
        chunk = clean_ids[start : start + 90]
        payload = {
            "id": 0,
            "taskid": ",".join(chunk),
            "enstate": ",".join([str(state_value)] * len(chunk)),
            "startdate": start_dt.strftime("%Y-%m-%d"),
            "starttime": start_dt.strftime("%H:%M:%S"),
        }
        if source_task_ids:
            clean_source = _unique_list([str(item).strip() for item in source_task_ids if str(item).strip()])
            if clean_source:
                payload["yuantaskid"] = ",".join(clean_source)
        if not dry_run:
            _remote_request(
                "POST",
                "/task/enabletask",
                json_body=None if REMOTE_POST_AS_FORM else payload,
                form_body=payload if REMOTE_POST_AS_FORM else None,
                allow_retry=False,
            )
        payloads.append(payload)
    return payloads


def _save_once_override_entry(entry: dict) -> None:
    overrides = _load_overrides_payload()
    overrides.setdefault("overrides", []).append(entry)
    _save_overrides_payload(_touch_generated_at(overrides))


def _execute_once_cancel_action(action: dict, schedule: dict, dry_run: bool = False) -> Tuple[dict, str]:
    start_dt = _parse_action_datetime(action.get("time_start"))
    end_dt = _parse_action_datetime(action.get("time_end"))
    if not start_dt or not end_dt:
        raise HTTPException(status_code=400, detail="Missing cancel time range for once mode.")
    task_ids = _unique_list([str(item).strip() for item in action.get("task_ids", []) if str(item).strip()])
    if not task_ids:
        raise HTTPException(status_code=400, detail="No task ids for once cancel.")

    commands: List[dict] = []
    for payload in _remote_schedule_enabletask(task_ids, 1, start_dt - timedelta(seconds=5), dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "disable", "payload": payload})
    for payload in _remote_schedule_enabletask(task_ids, 0, end_dt, dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "restore", "payload": payload})

    entry = {
        "id": f"cancel-{int(datetime.now().timestamp())}",
        "action": "cancel",
        "mode": "once",
        "schedule_name": action.get("schedule_name"),
        "task_ids": task_ids,
        "time_start": start_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "time_end": end_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "commands": commands,
        "created_at": _now_str(),
    }
    _save_once_override_entry(entry)
    return entry, "已设置一次性取消，任务执行后将自动恢复。"


def _execute_once_migrate_action(action: dict, schedule: dict, dry_run: bool = False) -> Tuple[dict, str]:
    old_start = _parse_action_datetime(action.get("time_start"))
    old_end = _parse_action_datetime(action.get("time_end"))
    new_start = _parse_action_datetime(action.get("new_time_start"))
    new_end = _parse_action_datetime(action.get("new_time_end"))
    if not old_start or not old_end or not new_start or not new_end:
        raise HTTPException(status_code=400, detail="Missing migrate time range for once mode.")

    task_ids = _unique_list([str(item).strip() for item in action.get("task_ids", []) if str(item).strip()])
    task_map = {}
    for task in schedule.get("tasks", []) or []:
        if not isinstance(task, dict):
            continue
        task_id = _task_id(task)
        if task_id:
            task_map[task_id] = task
    source_tasks = [task_map[task_id] for task_id in task_ids if task_id in task_map]
    if not source_tasks:
        raise HTTPException(status_code=404, detail="No source tasks found for once migrate.")

    media_map = _remote_media_map() if (_remote_enabled() and not dry_run) else {}
    terminal_map = _remote_terminal_map() if (_remote_enabled() and not dry_run) else {}

    commands: List[dict] = []
    shadow_task_ids: List[str] = []
    for idx, source_task in enumerate(source_tasks, start=1):
        source_dt = _task_start_datetime(source_task, old_start)
        shadow_start = new_start + (source_dt - old_start)
        shadow_task = _build_once_shadow_task(source_task, shadow_start)
        kind = _task_kind_for_once(source_task)
        shadow_id = f"dryrun-shadow-{idx}"
        if _remote_enabled() and not dry_run:
            created_id = _remote_add_taskinfo(kind, shadow_task, media_map, terminal_map)
            if created_id:
                shadow_id = str(created_id)
        shadow_task_ids.append(str(shadow_id))
        commands.append(
            {
                "type": "taskinfo",
                "phase": "create_shadow",
                "taskid": str(shadow_id),
                "payload": {
                    "startdate": shadow_task.get("startdate"),
                    "starttime": shadow_task.get("starttime"),
                    "taskname": shadow_task.get("taskname"),
                },
            }
        )

    for payload in _remote_schedule_enabletask(task_ids, 1, old_start - timedelta(seconds=5), dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "disable_source", "payload": payload})
    for payload in _remote_schedule_enabletask(task_ids, 0, old_end, dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "restore_source", "payload": payload})

    conflict_ids: List[str] = []
    for task in schedule.get("tasks", []) or []:
        if not isinstance(task, dict):
            continue
        task_id = _task_id(task)
        if not task_id or task_id in task_ids:
            continue
        if _task_matches_range(task, new_start, new_end, True):
            conflict_ids.append(task_id)
    conflict_ids = _unique_list(conflict_ids)
    if conflict_ids:
        for payload in _remote_schedule_enabletask(conflict_ids, 1, new_start - timedelta(seconds=5), dry_run=dry_run):
            commands.append({"type": "enabletask", "phase": "disable_conflict", "payload": payload})
        for payload in _remote_schedule_enabletask(conflict_ids, 0, new_end, dry_run=dry_run):
            commands.append({"type": "enabletask", "phase": "restore_conflict", "payload": payload})

    entry = {
        "id": f"migrate-{int(datetime.now().timestamp())}",
        "action": "migrate",
        "mode": "once",
        "schedule_name": action.get("schedule_name"),
        "task_ids": task_ids,
        "time_start": old_start.strftime("%Y-%m-%d %H:%M:%S"),
        "time_end": old_end.strftime("%Y-%m-%d %H:%M:%S"),
        "new_time_start": new_start.strftime("%Y-%m-%d %H:%M:%S"),
        "new_time_end": new_end.strftime("%Y-%m-%d %H:%M:%S"),
        "shadow_task_ids": shadow_task_ids,
        "conflict_task_ids": conflict_ids,
        "commands": commands,
        "created_at": _now_str(),
    }
    _save_once_override_entry(entry)
    return entry, "已设置一次性挪动，原任务会在原时段静音并在目标时段播放临时任务。"


def _execute_once_swap_action(action: dict, schedule: dict, dry_run: bool = False) -> Tuple[dict, str]:
    a_start = _parse_action_datetime(action.get("source_time_start"))
    a_end = _parse_action_datetime(action.get("source_time_end"))
    b_start = _parse_action_datetime(action.get("target_time_start"))
    b_end = _parse_action_datetime(action.get("target_time_end"))
    if not a_start or not a_end or not b_start or not b_end:
        raise HTTPException(status_code=400, detail="Missing swap time range for once mode.")

    source_ids = _unique_list([str(item).strip() for item in action.get("source_task_ids", []) if str(item).strip()])
    target_ids = _unique_list([str(item).strip() for item in action.get("target_task_ids", []) if str(item).strip()])
    task_map = {}
    for task in schedule.get("tasks", []) or []:
        if not isinstance(task, dict):
            continue
        task_id = _task_id(task)
        if task_id:
            task_map[task_id] = task
    source_tasks = [task_map[task_id] for task_id in source_ids if task_id in task_map]
    target_tasks = [task_map[task_id] for task_id in target_ids if task_id in task_map]
    if not source_tasks or not target_tasks:
        raise HTTPException(status_code=404, detail="No source/target tasks found for once swap.")

    media_map = _remote_media_map() if (_remote_enabled() and not dry_run) else {}
    terminal_map = _remote_terminal_map() if (_remote_enabled() and not dry_run) else {}

    commands: List[dict] = []
    shadow_task_ids: List[str] = []
    index = 1
    for source_task in source_tasks:
        source_dt = _task_start_datetime(source_task, a_start)
        shadow_start = b_start + (source_dt - a_start)
        shadow_task = _build_once_shadow_task(source_task, shadow_start)
        kind = _task_kind_for_once(source_task)
        shadow_id = f"dryrun-shadow-{index}"
        if _remote_enabled() and not dry_run:
            created_id = _remote_add_taskinfo(kind, shadow_task, media_map, terminal_map)
            if created_id:
                shadow_id = str(created_id)
        shadow_task_ids.append(str(shadow_id))
        commands.append({"type": "taskinfo", "phase": "create_shadow_from_source", "taskid": str(shadow_id)})
        index += 1
    for target_task in target_tasks:
        target_dt = _task_start_datetime(target_task, b_start)
        shadow_start = a_start + (target_dt - b_start)
        shadow_task = _build_once_shadow_task(target_task, shadow_start)
        kind = _task_kind_for_once(target_task)
        shadow_id = f"dryrun-shadow-{index}"
        if _remote_enabled() and not dry_run:
            created_id = _remote_add_taskinfo(kind, shadow_task, media_map, terminal_map)
            if created_id:
                shadow_id = str(created_id)
        shadow_task_ids.append(str(shadow_id))
        commands.append({"type": "taskinfo", "phase": "create_shadow_from_target", "taskid": str(shadow_id)})
        index += 1

    for payload in _remote_schedule_enabletask(source_ids, 1, a_start - timedelta(seconds=5), dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "disable_source", "payload": payload})
    for payload in _remote_schedule_enabletask(source_ids, 0, a_end, dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "restore_source", "payload": payload})
    for payload in _remote_schedule_enabletask(target_ids, 1, b_start - timedelta(seconds=5), dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "disable_target", "payload": payload})
    for payload in _remote_schedule_enabletask(target_ids, 0, b_end, dry_run=dry_run):
        commands.append({"type": "enabletask", "phase": "restore_target", "payload": payload})

    entry = {
        "id": f"swap-{int(datetime.now().timestamp())}",
        "action": "swap",
        "mode": "once",
        "schedule_name": action.get("schedule_name"),
        "source_task_ids": source_ids,
        "target_task_ids": target_ids,
        "source_time_start": a_start.strftime("%Y-%m-%d %H:%M:%S"),
        "source_time_end": a_end.strftime("%Y-%m-%d %H:%M:%S"),
        "target_time_start": b_start.strftime("%Y-%m-%d %H:%M:%S"),
        "target_time_end": b_end.strftime("%Y-%m-%d %H:%M:%S"),
        "shadow_task_ids": shadow_task_ids,
        "commands": commands,
        "created_at": _now_str(),
    }
    _save_once_override_entry(entry)
    return entry, "已设置一次性对调，两边任务会在对应时段互换播放。"


def _slot_text(slots: dict, *keys: str) -> str:
    for key in keys:
        value = slots.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, list):
            if not value:
                continue
            text = str(value[0]).strip()
            if text:
                return text
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _normalize_intent_label(intent: object) -> str:
    label = str(intent or "").strip().lower()
    alias_map = {
        "swap_task": "swap_schedule",
        "task_pause": "pause_task",
        "task_resume": "resume_task",
    }
    return alias_map.get(label, label)


def _weekday_label_from_text(text: str) -> Optional[str]:
    if not text:
        return None
    match = re.search(r"(?:周|星期|礼拜)\s*([一二三四五六日天])", text)
    if not match:
        return None
    token = match.group(1)
    if token == "天":
        token = "日"
    return f"周{token}"


def _parse_iso_date(value: object) -> Optional[datetime]:
    if value in (None, "", "0-00-00"):
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt)
        except Exception:
            continue
    parsed = _parse_datetime(f"{text} 00:00:00")
    if parsed:
        return parsed
    return None


def _parse_phase1_date(value: str) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    parsed = _parse_datetime(text)
    if parsed:
        return parsed
    parsed = _parse_iso_date(text)
    if parsed:
        return parsed
    try:
        parsed = ENGINE._parse_time_point(text, None)
    except Exception:
        parsed = None
    if parsed:
        return parsed
    return None


def _parse_phase1_time_anchor(value: str) -> Optional[Dict[str, Any]]:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    weekday = _weekday_label_from_text(text)
    has_date_literal = bool(
        re.search(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|(\d{1,2}月\d{1,2}(?:日|号)?)|(\d{1,2}(?:日|号))", text)
    ) or any(word in text for word in ["今天", "明天", "后天", "大后天", "昨天", "前天"])
    if weekday and not has_date_literal:
        return {"kind": "weekday", "weekday": weekday, "raw": text}
    parsed_date = _parse_phase1_date(text)
    if parsed_date:
        return {"kind": "date", "date": parsed_date.date(), "raw": text}
    if weekday:
        return {"kind": "weekday", "weekday": weekday, "raw": text}
    return None


def _task_weekdays_for_anchor(task: dict) -> List[str]:
    weekdays = task.get("weekdays")
    if isinstance(weekdays, list) and weekdays:
        return [str(day) for day in weekdays if day]
    mapped = _weekdays_from_execmode(task.get("execmode"))
    if mapped:
        return mapped
    return []


def _task_matches_anchor(task: dict, anchor: Dict[str, Any]) -> bool:
    if not isinstance(task, dict) or not anchor:
        return False
    if anchor.get("kind") == "weekday":
        weekday = str(anchor.get("weekday") or "")
        if not weekday:
            return False
        return weekday in _task_weekdays_for_anchor(task)
    if anchor.get("kind") == "date":
        date_value = anchor.get("date")
        if not date_value:
            return False
        start_dt = _parse_iso_date(task.get("startdate"))
        end_dt = _parse_iso_date(task.get("enddate")) or start_dt
        if not start_dt or not end_dt:
            return False
        if start_dt.date() != end_dt.date():
            # 日期维度操作仅匹配“单日任务”，避免误伤长期循环任务。
            return False
        return start_dt.date() == date_value
    return False


def _replace_weekday(weekdays: List[str], source: str, target: str) -> List[str]:
    ordered = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    replaced: List[str] = []
    for day in weekdays:
        if day == source:
            replaced.append(target)
        else:
            replaced.append(day)
    dedup = _unique_list([day for day in replaced if day])
    return [day for day in ordered if day in dedup]


def _shift_task_dates(task: dict, day_delta: int, fallback_date: datetime) -> dict:
    moved = _clone_payload(task)
    start_dt = _parse_iso_date(moved.get("startdate"))
    end_dt = _parse_iso_date(moved.get("enddate")) or start_dt
    if not start_dt:
        start_dt = fallback_date
        end_dt = fallback_date
    moved["startdate"] = (start_dt + timedelta(days=day_delta)).strftime("%Y-%m-%d")
    moved["enddate"] = (end_dt + timedelta(days=day_delta)).strftime("%Y-%m-%d")
    return moved


def _apply_move_anchor_to_task(task: dict, source_anchor: Dict[str, Any], target_anchor: Dict[str, Any]) -> Optional[dict]:
    if source_anchor.get("kind") == "weekday":
        source_day = str(source_anchor.get("weekday") or "")
        target_day = str(target_anchor.get("weekday") or "")
        weekdays = _task_weekdays_for_anchor(task)
        if source_day not in weekdays:
            return None
        moved = _clone_payload(task)
        moved_weekdays = _replace_weekday(weekdays, source_day, target_day)
        moved["weekdays"] = moved_weekdays
        moved["execmode"] = _execmode_from_weekdays(moved_weekdays)
        return moved
    source_date = source_anchor.get("date")
    target_date = target_anchor.get("date")
    if not source_date or not target_date:
        return None
    day_delta = (target_date - source_date).days
    fallback = datetime.combine(source_date, datetime.min.time())
    return _shift_task_dates(task, day_delta, fallback)


def _apply_swap_anchor_to_task(task: dict, anchor_a: Dict[str, Any], anchor_b: Dict[str, Any]) -> Optional[dict]:
    if anchor_a.get("kind") == "weekday":
        day_a = str(anchor_a.get("weekday") or "")
        day_b = str(anchor_b.get("weekday") or "")
        weekdays = _task_weekdays_for_anchor(task)
        has_a = day_a in weekdays
        has_b = day_b in weekdays
        if not has_a and not has_b:
            return None
        if has_a and has_b:
            return None
        swapped = _clone_payload(task)
        swapped_weekdays = _replace_weekday(weekdays, day_a, day_b) if has_a else _replace_weekday(weekdays, day_b, day_a)
        swapped["weekdays"] = swapped_weekdays
        swapped["execmode"] = _execmode_from_weekdays(swapped_weekdays)
        return swapped
    date_a = anchor_a.get("date")
    date_b = anchor_b.get("date")
    if not date_a or not date_b:
        return None
    start_dt = _parse_iso_date(task.get("startdate"))
    end_dt = _parse_iso_date(task.get("enddate")) or start_dt
    if not start_dt or not end_dt:
        return None
    if start_dt.date() != end_dt.date():
        return None
    match_a = start_dt.date() == date_a
    match_b = start_dt.date() == date_b
    if (not match_a and not match_b) or (match_a and match_b):
        return None
    day_delta = (date_b - date_a).days if match_a else (date_a - date_b).days
    fallback = datetime.combine(date_a if match_a else date_b, datetime.min.time())
    return _shift_task_dates(task, day_delta, fallback)


def _phase1_task_name(task: dict) -> str:
    if not isinstance(task, dict):
        return ""
    return str(task.get("taskname") or task.get("name") or task.get("customName") or task.get("audio") or "").strip()


def _load_phase1_template_name() -> str:
    candidate_names: List[str] = []
    if PHASE1_SCHEDULE_TEMPLATE_PATH.exists():
        raw = PHASE1_SCHEDULE_TEMPLATE_PATH.read_text(encoding="utf-8", errors="ignore").strip()
        if raw:
            try:
                data = json.loads(raw)
            except Exception:
                data = None
            if isinstance(data, dict):
                schedules = data.get("schedules")
                if isinstance(schedules, list):
                    for item in schedules:
                        if isinstance(item, dict):
                            name = item.get("schedule_name") or item.get("name")
                            if name:
                                candidate_names.append(str(name))
            elif isinstance(data, list):
                for item in data:
                    if isinstance(item, dict):
                        name = item.get("schedule_name") or item.get("name")
                        if name:
                            candidate_names.append(str(name))
                    elif item:
                        candidate_names.append(str(item))
            if not candidate_names:
                for line in raw.splitlines():
                    text = line.strip().strip("\"'")
                    if text:
                        candidate_names.append(text)
    if PHASE1_TEMPLATE_DEFAULT_NAME in candidate_names:
        return PHASE1_TEMPLATE_DEFAULT_NAME
    if candidate_names:
        return candidate_names[0]
    return PHASE1_TEMPLATE_DEFAULT_NAME


def _parse_time_offset_days(value: str) -> Optional[int]:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if "半年" in text:
        return 183
    match = re.search(r"(-?\d+(?:\.\d+)?)\s*(年|个月|月|周|星期|天|日)", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit == "年":
        return int(round(number * 365))
    if unit in {"月", "个月"}:
        return int(round(number * 30))
    if unit in {"周", "星期"}:
        return int(round(number * 7))
    return int(round(number))


def _split_slot_values(value: object) -> List[str]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        values: List[str] = []
        for item in value:
            values.extend(_split_slot_values(item))
        return _unique_list([item for item in values if item])
    text = str(value).strip()
    if not text:
        return []
    normalized = re.sub(r"\s*(和|与|跟|及)\s*", ",", text)
    parts = re.split(r"[,\uff0c\u3001;/|]", normalized)
    cleaned = [part.strip() for part in parts if part and part.strip()]
    if cleaned:
        return _unique_list(cleaned)
    return [text]


def _first_int_from_text(value: object) -> Optional[int]:
    if value in (None, ""):
        return None
    text = str(value)
    match = re.search(r"-?\d+", text)
    if not match:
        return None
    try:
        return int(match.group(0))
    except Exception:
        return None


def _parse_play_mode_slots(slots: dict) -> Tuple[int, int]:
    duration_raw = _slot_text(slots, "play_duration", "duration", "play_length")
    count_raw = _slot_text(slots, "play_count", "count")
    duration_value = _first_int_from_text(duration_raw)
    count_value = _first_int_from_text(count_raw)
    if duration_value is not None and duration_value > 0:
        return max(1, duration_value), 1
    if count_value is not None and count_value > 0:
        return max(1, count_value), 2
    return 1, 2


def _parse_volume_slot(slots: dict) -> int:
    raw = _slot_text(slots, "volume", "VOLUME")
    value = _first_int_from_text(raw)
    if value is None:
        return 50
    return max(1, min(100, value))


def _remote_zone_items() -> list:
    resp = _remote_request("GET", "/terminal/terzone")
    items = _remote_data_list(resp)
    if items:
        return items
    if isinstance(resp, dict):
        for key in ("zone", "zones", "items"):
            value = resp.get(key)
            if isinstance(value, list):
                return value
    return []


def _zone_item_name(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    return str(item.get("zonename") or item.get("name") or "").strip()


def _zone_exists(zone_name: str, items: list) -> bool:
    target = _compact_text(str(zone_name or ""))
    if not target:
        return False
    for item in items:
        name = _zone_item_name(item if isinstance(item, dict) else {})
        if not name:
            continue
        if _compact_text(name) == target:
            return True
    return False


def _short_error_text(detail: object, limit: int = 260) -> str:
    text = str(detail or "").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def _build_zone_create_payloads(zone_name: str) -> List[dict]:
    zone_text = str(zone_name or "").strip()
    # Remote API requires: id (0 for new), zonename, description
    return [{"id": 0, "zonename": zone_text, "description": ""}]


def _try_create_zone_remote(zone_name: str) -> Tuple[bool, List[dict]]:
    attempts: List[dict] = []
    payload_variants = _build_zone_create_payloads(zone_name)
    encoding_order = [REMOTE_POST_AS_FORM, not REMOTE_POST_AS_FORM]
    for payload in payload_variants:
        for use_form in encoding_order:
            attempt: Dict[str, object] = {
                "encoding": "form" if use_form else "json",
                "payload_keys": list(payload.keys()),
            }
            try:
                _remote_request(
                    "POST",
                    "/terminal/terzone",
                    json_body=None if use_form else payload,
                    form_body=payload if use_form else None,
                    allow_form_retry=False,
                )
            except HTTPException as exc:
                attempt["ok"] = False
                attempt["error"] = _short_error_text(exc.detail)
                attempts.append(attempt)
                continue
            try:
                if _zone_exists(zone_name, _remote_zone_items()):
                    attempt["ok"] = True
                    attempts.append(attempt)
                    return True, attempts
                attempt["ok"] = False
                attempt["error"] = "request succeeded but zone not visible after creation"
            except HTTPException as exc:
                attempt["ok"] = False
                attempt["error"] = f"verify failed: {_short_error_text(exc.detail)}"
            attempts.append(attempt)
    try:
        if _zone_exists(zone_name, _remote_zone_items()):
            return True, attempts
    except HTTPException as exc:
        attempts.append({"ok": False, "error": f"final verify failed: {_short_error_text(exc.detail)}"})
    return False, attempts


def _resolve_zone_ids(zone_names: List[str]) -> Tuple[List[str], List[str]]:
    if not zone_names:
        return [], []
    items = _remote_zone_items()
    resolved: List[str] = []
    missing: List[str] = []
    for raw_name in zone_names:
        name = str(raw_name).strip()
        if not name:
            continue
        if name.isdigit():
            resolved.append(name)
            continue
        compact_target = _compact_text(name)
        matched_id: Optional[str] = None
        for item in items:
            if not isinstance(item, dict):
                continue
            zone_name = str(item.get("zonename") or item.get("name") or "").strip()
            zone_id = item.get("id") or item.get("zoneid")
            if zone_id is None:
                continue
            if zone_name == name:
                matched_id = str(zone_id)
                break
            compact_name = _compact_text(zone_name)
            if compact_target and compact_name and (compact_target == compact_name or compact_target in compact_name):
                matched_id = str(zone_id)
                break
        if matched_id:
            resolved.append(matched_id)
        else:
            missing.append(name)
    return _unique_list(resolved), _unique_list(missing)


def _zone_terminal_ids(zone_id: str) -> List[str]:
    if not zone_id:
        return []
    encoded = urllib.parse.quote(str(zone_id), safe="")
    resp = _remote_request("GET", f"/terminal/zoneterminal/{encoded}")
    items = _remote_data_list(resp)
    ids: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        if terminal_id in (None, "", 0, "0"):
            continue
        ids.append(str(terminal_id))
    return _unique_list(ids)


def _resolve_terminal_ids_for_play_media(slots: dict) -> Tuple[List[str], Dict[str, List[str]]]:
    unresolved: Dict[str, List[str]] = {"zone_name": [], "terminal_name": [], "terminal_id": []}
    resolved_ids: List[str] = []

    for term_id_text in _split_slot_values(_slot_text(slots, "terminal_id", "scope_id")):
        if term_id_text.isdigit():
            resolved_ids.append(term_id_text)
        else:
            unresolved["terminal_id"].append(term_id_text)

    terminal_map = _remote_terminal_map()
    for terminal_name in _split_slot_values(_slot_text(slots, "terminal_name", "SCOPE", "LOC")):
        if terminal_name.isdigit():
            resolved_ids.append(terminal_name)
            continue
        candidate = terminal_map.get(terminal_name)
        if candidate is None:
            compact = _compact_text(terminal_name)
            if compact:
                candidate = terminal_map.get(compact)
        if candidate is None:
            unresolved["terminal_name"].append(terminal_name)
            continue
        resolved_ids.append(str(candidate))

    zone_names = _split_slot_values(_slot_text(slots, "zone_name"))
    zone_ids, missing_zones = _resolve_zone_ids(zone_names)
    unresolved["zone_name"] = missing_zones
    for zone_id in zone_ids:
        try:
            resolved_ids.extend(_zone_terminal_ids(zone_id))
        except HTTPException:
            unresolved["zone_name"].append(str(zone_id))

    resolved_ids = [item for item in _unique_list(resolved_ids) if item and str(item) != "0"]
    return resolved_ids, {
        key: _unique_list(values) for key, values in unresolved.items() if values
    }


def _commit_payload_with_rollback(
    new_payload: dict,
    snapshot_payload: dict,
    sync_schedules: bool = True,
    sync_broadcasts: bool = True,
    sync_livecasts: bool = True,
) -> None:
    try:
        _touch_generated_at(new_payload)
        _save_schedules_payload(
            new_payload,
            sync_schedules=sync_schedules,
            sync_broadcasts=sync_broadcasts,
            sync_livecasts=sync_livecasts,
        )
    except Exception as exc:
        try:
            rollback_payload = _clone_payload(snapshot_payload)
            _touch_generated_at(rollback_payload)
            _save_schedules_payload(
                rollback_payload,
                sync_schedules=sync_schedules,
                sync_broadcasts=sync_broadcasts,
                sync_livecasts=sync_livecasts,
            )
        except Exception as rollback_exc:
            raise HTTPException(
                status_code=500,
                detail=f"Operation failed and rollback failed: {exc}; rollback_error: {rollback_exc}",
            ) from rollback_exc
        if isinstance(exc, HTTPException):
            raise exc
        raise HTTPException(status_code=500, detail=f"Operation failed: {exc}") from exc


def _handle_pending_action(text: str) -> Optional[Tuple[str, Dict[str, Any], List[dict]]]:
    global PENDING_ACTION
    if not PENDING_ACTION:
        return None

    if _pending_expired(PENDING_ACTION):
        _clear_pending_action()
        return ("刚才的操作已超时，请重新说明。", {"missing_slots": []}, [])

    raw_text = str(text or "")
    if any(k in raw_text for k in ["算了", "不用了", "停止", "取消"]):
        _clear_pending_action()
        return ("好的，已取消刚才的操作。", {"missing_slots": []}, [])

    mode = _detect_apply_mode(raw_text)
    if not mode:
        return ("请确认要一次性执行还是永久生效？", {"missing_slots": []}, [])

    action = PENDING_ACTION
    _clear_pending_action()

    payload = _clone_payload(_load_schedules_payload())
    schedule_name = str(action.get("schedule_name") or "")
    schedule = _find_schedule(payload, schedule_name) if schedule_name else None

    handled_intents = {"move_schedule", "swap_schedule", "cancel_schedule"}
    if action.get("intent") in handled_intents and schedule_name and not schedule:
        return ("\u672a\u627e\u5230\u5bf9\u5e94\u7684\u4f5c\u606f\u65b9\u6848\uff0c\u8bf7\u91cd\u65b0\u786e\u8ba4\u3002", {"missing_slots": []}, [])

    if mode == "once" and action.get("intent") in handled_intents and not action.get("date_specific"):
        return ("\u4e00\u6b21\u6027\u64cd\u4f5c\u9700\u8981\u5177\u4f53\u65e5\u671f\uff0c\u8bf7\u8865\u5145\u65e5\u671f\u540e\u518d\u6267\u884c\u3002", {"missing_slots": []}, [])

    try:
        if action.get("intent") == "move_schedule":
            source_anchor = action.get("source_anchor") or {}
            target_anchor = action.get("target_anchor") or {}
            task_ids = _unique_list([str(item).strip() for item in action.get("task_ids", []) if str(item).strip()])
            tasks = [
                task
                for task in (schedule.get("tasks", []) or [])
                if isinstance(task, dict) and _task_id(task) in task_ids
            ]
            if not tasks:
                return ("没有找到可操作的任务，请重新确认时间条件。", {"missing_slots": []}, [])

            if mode == "once":
                source_date = source_anchor.get("date")
                target_date = target_anchor.get("date")
                if not source_date or not target_date:
                    return ("一次性挪动需要具体日期，请补充日期。", {"missing_slots": []}, [])
                fallback = datetime.combine(source_date, datetime.min.time())
                old_start, old_end = _tasks_window(tasks, fallback)
                if not old_start or not old_end:
                    return ("无法计算源时段，请重新描述要挪动的任务。", {"missing_slots": []}, [])
                day_delta = (target_date - source_date).days
                new_start = old_start + timedelta(days=day_delta)
                new_end = old_end + timedelta(days=day_delta)
                once_action = {
                    "schedule_name": schedule_name,
                    "task_ids": task_ids,
                    "time_start": old_start.strftime("%Y-%m-%d %H:%M:%S"),
                    "time_end": old_end.strftime("%Y-%m-%d %H:%M:%S"),
                    "new_time_start": new_start.strftime("%Y-%m-%d %H:%M:%S"),
                    "new_time_end": new_end.strftime("%Y-%m-%d %H:%M:%S"),
                    "date_specific": True,
                }
                entry, reply = _execute_once_migrate_action(once_action, schedule, dry_run=not _remote_enabled())
                action_log = _build_action_log(
                    "move_schedule",
                    schedule_name,
                    task_ids,
                    once_action["time_start"],
                    once_action["time_end"],
                    True,
                    new_time_start=once_action["new_time_start"],
                    new_time_end=once_action["new_time_end"],
                    mode="once",
                    details={
                        "source_time": action.get("source_text", ""),
                        "target_time": action.get("target_text", ""),
                        "override_id": entry.get("id"),
                        "shadow_task_ids": entry.get("shadow_task_ids", []),
                    },
                )
                return (reply, {"missing_slots": []}, [action_log])

            moved_tasks: List[dict] = []
            kept_tasks: List[dict] = []
            moved_old_ids: List[str] = []
            next_task_id = _coerce_int(_next_schedule_task_id(payload), 1)
            for task in schedule.get("tasks", []) or []:
                if not isinstance(task, dict):
                    continue
                task_id = _task_id(task)
                if task_id in task_ids:
                    moved = _apply_move_anchor_to_task(task, source_anchor, target_anchor)
                    if moved:
                        moved["taskid"] = str(next_task_id)
                        moved["id"] = str(next_task_id)
                        moved["sechename"] = schedule_name
                        next_task_id += 1
                        moved_tasks.append(moved)
                        moved_old_ids.append(task_id)
                        continue
                kept_tasks.append(task)

            if not moved_tasks:
                return ("未找到可挪动的任务。", {"missing_slots": []}, [])

            schedule["tasks"] = kept_tasks + moved_tasks
            _touch_generated_at(payload)
            _save_schedules_payload(payload)
            action_log = _build_action_log(
                "move_schedule",
                schedule_name,
                moved_old_ids,
                mode="permanent",
                details={
                    "source_time": action.get("source_text", ""),
                    "target_time": action.get("target_text", ""),
                    "count": len(moved_tasks),
                },
            )
            return (
                f"已将 {schedule_name} 中 {action.get('source_text', '')} 的任务挪到 {action.get('target_text', '')}，共 {len(moved_tasks)} 条。",
                {"missing_slots": []},
                [action_log],
            )

        if action.get("intent") == "swap_schedule":
            anchor_a = action.get("anchor_a") or {}
            anchor_b = action.get("anchor_b") or {}
            task_ids_a = _unique_list([str(item).strip() for item in action.get("task_ids_a", []) if str(item).strip()])
            task_ids_b = _unique_list([str(item).strip() for item in action.get("task_ids_b", []) if str(item).strip()])
            if not task_ids_a or not task_ids_b:
                return ("对调任务缺少源/目标任务，请重新确认。", {"missing_slots": []}, [])

            task_map = {
                _task_id(task): task
                for task in (schedule.get("tasks", []) or [])
                if isinstance(task, dict) and _task_id(task)
            }
            tasks_a = [task_map[task_id] for task_id in task_ids_a if task_id in task_map]
            tasks_b = [task_map[task_id] for task_id in task_ids_b if task_id in task_map]
            if not tasks_a or not tasks_b:
                return ("未找到可对调的任务。", {"missing_slots": []}, [])

            if mode == "once":
                date_a = anchor_a.get("date")
                date_b = anchor_b.get("date")
                if not date_a or not date_b:
                    return ("一次性对调需要具体日期，请补充日期。", {"missing_slots": []}, [])
                a_start, a_end = _tasks_window(tasks_a, datetime.combine(date_a, datetime.min.time()))
                b_start, b_end = _tasks_window(tasks_b, datetime.combine(date_b, datetime.min.time()))
                if not a_start or not a_end or not b_start or not b_end:
                    return ("无法计算对调时段，请重新描述。", {"missing_slots": []}, [])
                once_action = {
                    "schedule_name": schedule_name,
                    "source_task_ids": task_ids_a,
                    "target_task_ids": task_ids_b,
                    "source_time_start": a_start.strftime("%Y-%m-%d %H:%M:%S"),
                    "source_time_end": a_end.strftime("%Y-%m-%d %H:%M:%S"),
                    "target_time_start": b_start.strftime("%Y-%m-%d %H:%M:%S"),
                    "target_time_end": b_end.strftime("%Y-%m-%d %H:%M:%S"),
                    "date_specific": True,
                }
                entry, reply = _execute_once_swap_action(once_action, schedule, dry_run=not _remote_enabled())
                action_log = _build_action_log(
                    "swap_schedule",
                    schedule_name,
                    task_ids_a + task_ids_b,
                    once_action["source_time_start"],
                    once_action["source_time_end"],
                    True,
                    new_time_start=once_action["target_time_start"],
                    new_time_end=once_action["target_time_end"],
                    mode="once",
                    details={
                        "source_time": action.get("source_text", ""),
                        "target_time": action.get("target_text", ""),
                        "override_id": entry.get("id"),
                        "shadow_task_ids": entry.get("shadow_task_ids", []),
                    },
                )
                return (reply, {"missing_slots": []}, [action_log])

            changed = 0
            changed_ids: List[str] = []
            tracked_ids = set(task_ids_a + task_ids_b)
            tasks = schedule.get("tasks")
            if not isinstance(tasks, list):
                tasks = []
                schedule["tasks"] = tasks
            for idx, task in enumerate(tasks):
                if not isinstance(task, dict):
                    continue
                if _task_id(task) not in tracked_ids:
                    continue
                swapped = _apply_swap_anchor_to_task(task, anchor_a, anchor_b)
                if not swapped:
                    continue
                tasks[idx] = swapped
                changed += 1
                task_id = _task_id(task)
                if task_id:
                    changed_ids.append(task_id)

            if changed <= 0:
                return ("未找到可对调的任务。", {"missing_slots": []}, [])

            _touch_generated_at(payload)
            _save_schedules_payload(payload)
            action_log = _build_action_log(
                "swap_schedule",
                schedule_name,
                changed_ids,
                mode="permanent",
                details={
                    "source_time": action.get("source_text", ""),
                    "target_time": action.get("target_text", ""),
                    "count": changed,
                },
            )
            return (
                f"已将 {schedule_name} 中 {action.get('source_text', '')} 与 {action.get('target_text', '')} 的任务完成对调，共 {changed} 条。",
                {"missing_slots": []},
                [action_log],
            )

        if action.get("intent") == "cancel_schedule":
            task_ids = _unique_list(
                [str(item).strip() for item in action.get("task_ids", []) if str(item).strip()]
            )
            if not task_ids:
                return ("\u6ca1\u6709\u627e\u5230\u53ef\u53d6\u6d88\u7684\u4efb\u52a1\uff0c\u8bf7\u91cd\u65b0\u786e\u8ba4\u3002", {"missing_slots": []}, [])

            time_start_str = str(action.get("time_start") or "")
            time_end_str = str(action.get("time_end") or "")

            if mode == "once":
                # \u4e00\u6b21\u6027\u53d6\u6d88\uff1a\u901a\u8fc7 enabletask \u5b9a\u65f6\u7981\u7528/\u6062\u590d
                if not time_start_str or not time_end_str:
                    return ("\u4e00\u6b21\u6027\u53d6\u6d88\u9700\u8981\u5177\u4f53\u65f6\u95f4\u6bb5\uff0c\u8bf7\u8865\u5145\u5f00\u59cb\u548c\u7ed3\u675f\u65f6\u95f4\u3002", {"missing_slots": []}, [])
                once_action = {
                    "schedule_name": schedule_name,
                    "task_ids": task_ids,
                    "time_start": time_start_str,
                    "time_end": time_end_str,
                }
                entry, reply = _execute_once_cancel_action(
                    once_action, schedule or {}, dry_run=not _remote_enabled()
                )
                action_log = _build_action_log(
                    "cancel_schedule",
                    schedule_name,
                    task_ids,
                    time_start_str,
                    time_end_str,
                    True,
                    mode="once",
                    details={
                        "task_name": action.get("task_name", ""),
                        "override_id": entry.get("id"),
                    },
                )
                return (reply, {"missing_slots": []}, [action_log])

            # \u6c38\u4e45\u53d6\u6d88\uff1a\u4ece\u65b9\u6848\u4e2d\u5220\u9664\u5339\u914d\u7684\u4efb\u52a1
            removed_count = 0
            if schedule:
                tasks = schedule.get("tasks")
                if isinstance(tasks, list):
                    kept = [t for t in tasks if not isinstance(t, dict) or _task_id(t) not in task_ids]
                    removed_count = len(tasks) - len(kept)
                    schedule["tasks"] = kept
            else:
                for sched in payload.get("schedules") or []:
                    if not isinstance(sched, dict):
                        continue
                    tasks = sched.get("tasks")
                    if not isinstance(tasks, list):
                        continue
                    kept = [t for t in tasks if not isinstance(t, dict) or _task_id(t) not in task_ids]
                    removed_count += len(tasks) - len(kept)
                    sched["tasks"] = kept

            if removed_count <= 0:
                return ("\u672a\u627e\u5230\u53ef\u5220\u9664\u7684\u4efb\u52a1\u3002", {"missing_slots": []}, [])

            _touch_generated_at(payload)
            _save_schedules_payload(payload)
            action_log = _build_action_log(
                "cancel_schedule",
                schedule_name,
                task_ids,
                time_start_str,
                time_end_str,
                bool(action.get("date_specific")),
                mode="permanent",
                details={
                    "task_name": action.get("task_name", ""),
                    "removed_count": removed_count,
                },
            )
            return (
                f"\u5df2\u6c38\u4e45\u5220\u9664 {removed_count} \u6761\u4efb\u52a1\u3002",
                {"missing_slots": []},
                [action_log],
            )

    except HTTPException as exc:
        return (str(exc.detail), {"missing_slots": []}, [])

    return None


def _apply_cancel_schedule_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    """
    cancel_schedule \u4f5c\u606f\u53d6\u6d88\u3002
    \u573a\u666fA: \u65f6\u95f4\u6bb5\u6279\u91cf\u53d6\u6d88  "\u53d6\u6d8810\u67081\u65e5\u81f310\u67087\u65e5\u7684\u4efb\u52a1"
    \u573a\u666fB: \u65b9\u6848+\u65f6\u95f4\u6bb5          "\u53d6\u6d88\u6625\u5b63\u4f5c\u606f\u4e2d10\u67081\u65e5\u81f310\u67087\u65e5\u7684\u4efb\u52a1"
    \u573a\u666fC: \u65b9\u6848+\u4efb\u52a1+\u65f6\u95f4\u6bb5  "\u53d6\u6d88\u6625\u5b63\u4f5c\u606f\u4e2d\u4e0b\u5348\u4e24\u70b9\u5230\u516d\u70b9\u7684\u773c\u4fdd\u5065\u64cd"
    """
    schedule_name = _slot_text(slots, "schedule_name", "schedule_id", "SCHEDULE", "SCHEDULE_ID")
    task_name = _slot_text(slots, "task_name", "TASK", "CONTENT", "task")
    start_text = _slot_text(slots, "time_range_start", "start_time", "time_from", "source_time")
    end_text = _slot_text(slots, "time_range_end", "end_time", "time_to", "target_time")

    if not start_text and not end_text and not task_name:
        return (
            "\u8bf7\u63d0\u4f9b\u65f6\u95f4\u6bb5\uff08time_range_start / time_range_end\uff09\u6216\u4efb\u52a1\u540d\u79f0\uff08task_name\uff09\u3002",
            {"missing_slots": ["time_range_start", "time_range_end"]},
            [],
        )

    # \u89e3\u6790\u65f6\u95f4\u8303\u56f4
    start_dt: Optional[datetime] = None
    end_dt: Optional[datetime] = None
    date_specific = False
    if start_text:
        start_dt = _parse_phase1_date(start_text)
    if end_text:
        end_dt = _parse_phase1_date(end_text)
    if start_dt and not end_dt:
        end_dt = datetime.combine(start_dt.date(), datetime.max.time().replace(microsecond=0))
    if end_dt and not start_dt:
        start_dt = datetime.combine(end_dt.date(), datetime.min.time())
    if start_dt and end_dt:
        date_specific = True

    # \u52a0\u8f7d payload \u5e76\u5339\u914d\u4efb\u52a1
    payload = _clone_payload(_load_schedules_payload())
    matched_tasks: List[dict] = []
    resolved_schedule_name = ""

    if schedule_name:
        schedule = _find_schedule_loose(payload, schedule_name)
        if not schedule:
            return (f"\u672a\u627e\u5230\u4f5c\u606f\u65b9\u6848\uff1a{schedule_name}\u3002", {"missing_slots": []}, [])
        resolved_schedule_name = str(
            schedule.get("schedule_name") or schedule.get("name") or schedule_name
        )
        tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            if task_name and not _task_name_matches(task, task_name):
                continue
            if start_dt and end_dt and not _task_matches_range(task, start_dt, end_dt, date_specific):
                continue
            matched_tasks.append(task)
    else:
        schedules = payload.get("schedules") if isinstance(payload.get("schedules"), list) else []
        for sched in schedules:
            if not isinstance(sched, dict):
                continue
            sched_name = str(sched.get("schedule_name") or sched.get("name") or "")
            tasks = sched.get("tasks") if isinstance(sched.get("tasks"), list) else []
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                if task_name and not _task_name_matches(task, task_name):
                    continue
                if start_dt and end_dt and not _task_matches_range(task, start_dt, end_dt, date_specific):
                    continue
                matched_tasks.append(task)
            if not resolved_schedule_name and matched_tasks:
                resolved_schedule_name = sched_name

    task_ids = _unique_list([_task_id(task) for task in matched_tasks if _task_id(task)])
    if not task_ids:
        hint = f"\u5728\u201c{resolved_schedule_name}\u201d\u4e2d" if resolved_schedule_name else ""
        time_hint = f"{start_text or ''}\u81f3{end_text or ''}" if (start_text or end_text) else ""
        task_hint = f"\u4efb\u52a1\u201c{task_name}\u201d" if task_name else ""
        return (f"{hint}\u672a\u627e\u5230\u5339\u914d{time_hint}{task_hint}\u7684\u4efb\u52a1\u3002", {"missing_slots": []}, [])

    # \u8bbe\u7f6e pending action\uff0c\u8ffd\u95ee\u4e00\u6b21\u6027/\u6c38\u4e45
    mode = _detect_apply_mode(text)
    _set_pending_action(
        {
            "intent": "cancel_schedule",
            "schedule_name": resolved_schedule_name,
            "task_name": task_name or "",
            "task_ids": task_ids,
            "time_start": start_dt.strftime("%Y-%m-%d %H:%M:%S") if start_dt else "",
            "time_end": end_dt.strftime("%Y-%m-%d %H:%M:%S") if end_dt else "",
            "date_specific": date_specific,
        }
    )

    if not mode:
        preview = _summarize_tasks(matched_tasks)
        return (
            f"\u627e\u5230\u8fd9\u4e9b\u4efb\u52a1\uff1a{preview}\u3002\u8bf7\u786e\u8ba4\u8981\u4e00\u6b21\u6027\u53d6\u6d88\u8fd8\u662f\u6c38\u4e45\u53d6\u6d88\uff1f",
            {"missing_slots": []},
            [],
        )

    return _handle_pending_action(mode)


def _apply_move_schedule_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name = _slot_text(slots, "schedule_name", "schedule_id", "SCHEDULE", "SCHEDULE_ID")
    source_text = _slot_text(slots, "source_time", "time_from", "from_time")
    target_text = _slot_text(slots, "target_time", "time_to", "to_time")

    missing: List[str] = []
    if not schedule_name:
        missing.append("schedule_name")
    if not source_text:
        missing.append("source_time")
    if not target_text:
        missing.append("target_time")
    if missing:
        return ("请补充完整：方案名称、源时间、目标时间。", {"missing_slots": missing}, [])

    source_anchor = _parse_phase1_time_anchor(source_text)
    target_anchor = _parse_phase1_time_anchor(target_text)
    if not source_anchor or not target_anchor:
        return ("时间槽位解析失败，请使用“周三/周五”或“2026-02-10/2月10日”这类格式。", {"missing_slots": []}, [])
    if source_anchor.get("kind") != target_anchor.get("kind"):
        return ("源时间和目标时间需要同一维度（都为星期，或都为日期）。", {"missing_slots": []}, [])

    payload = _clone_payload(_load_schedules_payload())
    schedule = _find_schedule(payload, schedule_name)
    if not schedule:
        return ("未找到对应的作息方案，请检查方案名称。", {"missing_slots": []}, [])
    tasks = schedule.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return ("该作息方案下没有任务可挪动。", {"missing_slots": []}, [])

    matched_tasks = [task for task in tasks if isinstance(task, dict) and _task_matches_anchor(task, source_anchor)]
    task_ids = _unique_list([_task_id(task) for task in matched_tasks if _task_id(task)])
    if not task_ids:
        return (f"在 {schedule_name} 中未找到匹配“{source_text}”的任务。", {"missing_slots": []}, [])

    date_specific = bool(source_anchor.get("kind") == "date" and target_anchor.get("kind") == "date")
    mode = _detect_apply_mode(text)
    _set_pending_action(
        {
            "intent": "move_schedule",
            "schedule_name": str(schedule_name),
            "source_text": source_text,
            "target_text": target_text,
            "source_anchor": source_anchor,
            "target_anchor": target_anchor,
            "task_ids": task_ids,
            "date_specific": date_specific,
        }
    )

    if not mode:
        preview = _summarize_tasks(matched_tasks)
        return (
            f"找到这些任务：{preview}。请确认要一次性执行还是永久生效？",
            {"missing_slots": []},
            [],
        )

    return _handle_pending_action(mode)
def _extract_swap_time_values(slots: dict) -> Tuple[str, str]:
    source_text = _slot_text(slots, "source_time", "time_a", "time_from")
    target_text = _slot_text(slots, "target_time", "time_b", "time_to")
    if source_text and not target_text:
        raw_source = slots.get("source_time")
        if isinstance(raw_source, list):
            items = [str(item).strip() for item in raw_source if str(item).strip()]
            if len(items) >= 2:
                return items[0], items[1]
        split = re.split(r"\s*(?:和|与|跟|,|，)\s*", source_text, maxsplit=1)
        if len(split) == 2 and split[0].strip() and split[1].strip():
            return split[0].strip(), split[1].strip()
    return source_text, target_text


def _apply_swap_schedule_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name = _slot_text(slots, "schedule_name", "schedule_id", "SCHEDULE", "SCHEDULE_ID")
    source_text, target_text = _extract_swap_time_values(slots)

    missing: List[str] = []
    if not schedule_name:
        missing.append("schedule_name")
    if not source_text:
        missing.append("source_time")
    if not target_text:
        missing.append("target_time")
    if missing:
        return ("请补充完整：方案名称、时间A、时间B。", {"missing_slots": missing}, [])

    anchor_a = _parse_phase1_time_anchor(source_text)
    anchor_b = _parse_phase1_time_anchor(target_text)
    if not anchor_a or not anchor_b:
        return ("时间槽位解析失败，请使用“周三/周五”或“2026-02-10/2月10日”这类格式。", {"missing_slots": []}, [])
    if anchor_a.get("kind") != anchor_b.get("kind"):
        return ("对调时间需要同一维度（都为星期，或都为日期）。", {"missing_slots": []}, [])

    payload = _clone_payload(_load_schedules_payload())
    schedule = _find_schedule(payload, schedule_name)
    if not schedule:
        return ("未找到对应的作息方案，请检查方案名称。", {"missing_slots": []}, [])
    tasks = schedule.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return ("该作息方案下没有任务可对调。", {"missing_slots": []}, [])

    tasks_a = [task for task in tasks if isinstance(task, dict) and _task_matches_anchor(task, anchor_a)]
    tasks_b = [task for task in tasks if isinstance(task, dict) and _task_matches_anchor(task, anchor_b)]
    task_ids_a = _unique_list([_task_id(task) for task in tasks_a if _task_id(task)])
    task_ids_b = _unique_list([_task_id(task) for task in tasks_b if _task_id(task)])
    if not task_ids_a or not task_ids_b:
        return (f"在 {schedule_name} 中未找到可对调的“{source_text}/{target_text}”任务。", {"missing_slots": []}, [])

    date_specific = bool(anchor_a.get("kind") == "date" and anchor_b.get("kind") == "date")
    mode = _detect_apply_mode(text)
    _set_pending_action(
        {
            "intent": "swap_schedule",
            "schedule_name": str(schedule_name),
            "source_text": source_text,
            "target_text": target_text,
            "anchor_a": anchor_a,
            "anchor_b": anchor_b,
            "task_ids_a": task_ids_a,
            "task_ids_b": task_ids_b,
            "date_specific": date_specific,
        }
    )

    if not mode:
        preview_a = _summarize_tasks(tasks_a)
        preview_b = _summarize_tasks(tasks_b)
        return (
            f"找到两组任务：A[{preview_a}]，B[{preview_b}]。请确认要一次性执行还是永久生效？",
            {"missing_slots": []},
            [],
        )

    return _handle_pending_action(mode)
def _apply_create_scheme_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("未配置远端服务，无法执行新建方案。", {"missing_slots": []}, [])

    schedule_kind = _slot_text(slots, "schedule_kind", "scene", "schedule_type")
    schedule_name = _slot_text(slots, "schedule_name", "new_schedule_name", "name")
    if not schedule_kind:
        return ("请先说明方案场景类型（如小学/中学/高中）。", {"missing_slots": ["schedule_kind"]}, [])
    desired_name = schedule_name or f"{schedule_kind}作息方案"

    start_text = _slot_text(slots, "time_range_start", "start_date", "start")
    offset_text = _slot_text(slots, "time_offset", "duration_offset")
    end_text = _slot_text(slots, "time_range_end", "end_date", "end")

    if (offset_text or end_text) and not start_text:
        return ("设置有效期时，请先提供开始日期（time_range_start）。", {"missing_slots": ["time_range_start"]}, [])
    if offset_text and end_text:
        return ("time_offset 与 time_range_end 二选一即可，请保留其中一个。", {"missing_slots": []}, [])

    start_date = _parse_phase1_date(start_text) if start_text else None
    if start_text and not start_date:
        return ("time_range_start 解析失败，请使用“2026-02-10”或“2月10日”格式。", {"missing_slots": []}, [])
    end_date = _parse_phase1_date(end_text) if end_text else None
    if end_text and not end_date:
        return ("time_range_end 解析失败，请使用“2026-09-10”或“9月10日”格式。", {"missing_slots": []}, [])

    if start_date and offset_text:
        offset_days = _parse_time_offset_days(offset_text)
        if offset_days is None:
            return ("time_offset 解析失败，请使用“30天/6个月/1年”等格式。", {"missing_slots": []}, [])
        end_date = start_date + timedelta(days=offset_days)
    if start_date and end_date and end_date < start_date:
        return ("结束日期不能早于开始日期。", {"missing_slots": []}, [])

    template_name = _load_phase1_template_name()
    try:
        existing_names = _remote_schedule_names()
    except HTTPException as exc:
        return (f"读取远端方案列表失败：{exc.detail}", {"missing_slots": []}, [])

    final_name = desired_name
    suffix = 1
    while final_name in existing_names:
        final_name = f"{desired_name}({suffix})"
        suffix += 1

    copy_payload = {"fromtaskname": template_name, "totaskname": final_name}
    try:
        _remote_request(
            "POST",
            "/task/sechinfo",
            json_body=None if REMOTE_POST_AS_FORM else copy_payload,
            form_body=copy_payload if REMOTE_POST_AS_FORM else None,
            allow_form_retry=False,
        )
    except HTTPException as exc:
        return (f"远端复制方案失败：{exc.detail}", {"missing_slots": []}, [])

    updated_task_ids: List[str] = []
    if start_date:
        try:
            remote_tasks = [_normalize_remote_task(item) for item in _remote_fetch_schedule_tasks(final_name)]
        except HTTPException as exc:
            return (f"方案已创建，但读取新方案任务失败：{exc.detail}", {"missing_slots": []}, [])
        media_map = _remote_media_map()
        terminal_map = _remote_terminal_map()
        rollback_items: List[Tuple[str, dict, dict]] = []
        target_start = start_date.strftime("%Y-%m-%d")
        fixed_end = end_date.strftime("%Y-%m-%d") if end_date else ""
        try:
            for task in remote_tasks:
                if not isinstance(task, dict):
                    continue
                task_id = _task_id(task)
                if not task_id or not _is_numeric_id(task_id):
                    continue
                original = _clone_payload(task)
                updated = _clone_payload(task)
                if fixed_end:
                    updated["startdate"] = target_start
                    updated["enddate"] = fixed_end
                else:
                    old_start = _parse_iso_date(updated.get("startdate"))
                    old_end = _parse_iso_date(updated.get("enddate")) or old_start
                    if old_start and old_end:
                        span_days = max((old_end - old_start).days, 0)
                    else:
                        span_days = 0
                    updated["startdate"] = target_start
                    updated["enddate"] = (start_date + timedelta(days=span_days)).strftime("%Y-%m-%d")
                if (
                    str(updated.get("startdate") or "") == str(original.get("startdate") or "")
                    and str(updated.get("enddate") or "") == str(original.get("enddate") or "")
                ):
                    continue
                _remote_update_task(task_id, final_name, updated, media_map, terminal_map, original)
                rollback_items.append((task_id, original, updated))
                updated_task_ids.append(task_id)
        except HTTPException as exc:
            for task_id, original, updated in reversed(rollback_items):
                try:
                    _remote_update_task(task_id, final_name, original, media_map, terminal_map, updated)
                except HTTPException:
                    continue
            return (f"方案已创建，但有效期更新失败并已回滚：{exc.detail}", {"missing_slots": []}, [])

    try:
        _sync_remote_data(force=True, keys=["broadcast_schedules"])
    except Exception:
        pass

    detail = {"template": template_name, "kind": schedule_kind, "updated_tasks": len(updated_task_ids)}
    action_log = _build_action_log("create_scheme", final_name, [], details=detail)
    if start_date:
        period_text = start_date.strftime("%Y-%m-%d")
        if end_date:
            period_text = f"{period_text} 至 {end_date.strftime('%Y-%m-%d')}"
        return (
            f"已基于“{template_name}”创建方案“{final_name}”，并设置有效期为 {period_text}。",
            {"missing_slots": []},
            [action_log],
        )
    return (
        f"已基于“{template_name}”创建方案“{final_name}”。",
        {"missing_slots": []},
        [action_log],
    )


def _task_name_matches(task: dict, task_name: str) -> bool:
    if not isinstance(task, dict) or not task_name:
        return False
    target = _compact_text(task_name)
    candidates = [
        task.get("taskname"),
        task.get("name"),
        task.get("customName"),
        task.get("audio"),
        task.get("medianame"),
    ]
    for value in candidates:
        if not value:
            continue
        value_text = str(value)
        if value_text == task_name:
            return True
        compact = _compact_text(value_text)
        if compact == target or (target and target in compact):
            return True
    return False


def _schedule_name_matches(item: dict, schedule_name: str) -> bool:
    if not isinstance(item, dict) or not schedule_name:
        return False
    target = _compact_text(schedule_name)
    candidates = [
        item.get("schedule_name"),
        item.get("name"),
        item.get("sechename"),
        item.get("schedule"),
    ]
    for value in candidates:
        if not value:
            continue
        value_text = str(value)
        if value_text == schedule_name:
            return True
        compact = _compact_text(value_text)
        if compact and target and (compact == target or target in compact or compact in target):
            return True
    return False


def _apply_play_task_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name, task_name = _resolve_schedule_and_task_slots(slots)
    if not task_name:
        return ("请补充要播放的任务名称（task_name）。", {"missing_slots": ["task_name"]}, [])

    payload = _clone_payload(_load_schedules_payload())
    matched_tasks: List[dict] = []
    resolved_schedule_name = ""
    if schedule_name:
        schedule = _find_schedule_loose(payload, schedule_name)
        if not schedule:
            return (f"未找到作息方案：{schedule_name}。", {"missing_slots": []}, [])
        resolved_schedule_name = str(schedule.get("schedule_name") or schedule.get("name") or schedule_name)
        tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []
        for task in tasks:
            if _task_name_matches(task, task_name):
                matched_tasks.append(task)
    else:
        schedules = payload.get("schedules") if isinstance(payload.get("schedules"), list) else []
        for schedule in schedules:
            tasks = schedule.get("tasks") if isinstance(schedule, dict) else None
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                if _task_name_matches(task, task_name):
                    matched_tasks.append(task)
        for key in ("broadcasts", "livecasts"):
            items = payload.get(key) if isinstance(payload.get(key), list) else []
            for task in items:
                if _task_name_matches(task, task_name):
                    matched_tasks.append(task)
    if not matched_tasks:
        if resolved_schedule_name:
            return (f"在方案“{resolved_schedule_name}”中未找到任务“{task_name}”。", {"missing_slots": []}, [])
        return (f"未找到名称匹配“{task_name}”的任务。", {"missing_slots": []}, [])

    updated_ids: List[str] = []
    offline_names: List[str] = []
    for task in matched_tasks:
        task_id = _task_id(task)
        if _remote_enabled() and task_id and _is_numeric_id(task_id):
            try:
                _remote_set_task_state(task_id, 1)
                updated_ids.append(str(task_id))
            except HTTPException:
                continue
        terminal_ids = _get_task_terminal_ids(task)
        if terminal_ids:
            _, offline = _check_terminal_online_status(terminal_ids)
            if offline:
                offline_names.extend(offline)
        task["taskstate"] = 1
        task["status"] = _task_display_status(1, task.get("status"))
        if task_id:
            updated_ids.append(str(task_id))

    if _remote_enabled() and not updated_ids:
        return ("播放失败：没有可执行的任务ID，或远端执行失败。", {"missing_slots": []}, [])

    _touch_generated_at(payload)
    _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
    unique_offline = _unique_list(offline_names)
    reply = f"已执行任务播放：{task_name}。"
    if unique_offline:
        warning = "、".join(unique_offline[:5])
        if len(unique_offline) > 5:
            warning += f" 等{len(unique_offline)}个终端"
        reply += f"\n注意：{warning} 当前离线。"
    action_log = _build_action_log(
        "play_task",
        resolved_schedule_name,
        updated_ids,
        mode="runtime",
        details={"task_name": task_name, "schedule_name": resolved_schedule_name, "count": len(matched_tasks)},
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_stop_task_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name, task_name = _resolve_schedule_and_task_slots(slots)
    if not task_name:
        return ("请补充要停止的任务名称（task_name）。", {"missing_slots": ["task_name"]}, [])

    payload = _clone_payload(_load_schedules_payload())
    matched_tasks: List[dict] = []
    resolved_schedule_name = ""

    if schedule_name:
        schedule = _find_schedule_loose(payload, schedule_name)
        if not schedule:
            return (f"未找到作息方案：{schedule_name}。", {"missing_slots": []}, [])
        resolved_schedule_name = str(schedule.get("schedule_name") or schedule.get("name") or schedule_name)
        tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []
        for task in tasks:
            if _task_name_matches(task, task_name):
                matched_tasks.append(task)
    else:
        schedules = payload.get("schedules") if isinstance(payload.get("schedules"), list) else []
        for schedule in schedules:
            tasks = schedule.get("tasks") if isinstance(schedule, dict) else None
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                if _task_name_matches(task, task_name):
                    matched_tasks.append(task)
        for key in ("broadcasts", "livecasts"):
            items = payload.get(key) if isinstance(payload.get(key), list) else []
            for task in items:
                if _task_name_matches(task, task_name):
                    matched_tasks.append(task)

    if not matched_tasks:
        if resolved_schedule_name:
            return (f"在方案“{resolved_schedule_name}”中未找到任务“{task_name}”。", {"missing_slots": []}, [])
        return (f"未找到名称匹配“{task_name}”的任务。", {"missing_slots": []}, [])

    updated_ids: List[str] = []
    for task in matched_tasks:
        task_id = _task_id(task)
        if _remote_enabled() and task_id and _is_numeric_id(task_id):
            try:
                _remote_set_task_state(task_id, 0)
            except HTTPException:
                continue
        task["taskstate"] = 0
        task["status"] = _task_display_status(0, task.get("status"))
        if task_id:
            updated_ids.append(str(task_id))

    if _remote_enabled() and not updated_ids:
        return ("停止失败：没有可执行的任务ID，或远端执行失败。", {"missing_slots": []}, [])

    _touch_generated_at(payload)
    _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
    action_log = _build_action_log(
        "stop_task",
        resolved_schedule_name,
        updated_ids,
        mode="runtime",
        details={"task_name": task_name, "schedule_name": resolved_schedule_name, "count": len(matched_tasks)},
    )
    return (f"已停止任务：{task_name}。", {"missing_slots": []}, [action_log])


def _apply_task_pause_resume_intent(
    text: str,
    slots: dict,
    *,
    state_value: int,
    action_name: str,
    action_text: str,
) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name, task_name = _resolve_schedule_and_task_slots(slots)
    if not task_name:
        return (f"请补充要{action_text}的任务名称（task_name）。", {"missing_slots": ["task_name"]}, [])

    payload = _clone_payload(_load_schedules_payload())
    matched_tasks: List[dict] = []
    resolved_schedule_name = ""

    if schedule_name:
        schedule = _find_schedule_loose(payload, schedule_name)
        if not schedule:
            return (f"未找到作息方案：{schedule_name}。", {"missing_slots": []}, [])
        resolved_schedule_name = str(schedule.get("schedule_name") or schedule.get("name") or schedule_name)
        tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []
        for task in tasks:
            if _task_name_matches(task, task_name):
                matched_tasks.append(task)
    else:
        schedules = payload.get("schedules") if isinstance(payload.get("schedules"), list) else []
        for schedule in schedules:
            tasks = schedule.get("tasks") if isinstance(schedule, dict) else None
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                if _task_name_matches(task, task_name):
                    matched_tasks.append(task)
        for key in ("broadcasts", "livecasts"):
            items = payload.get(key) if isinstance(payload.get(key), list) else []
            for task in items:
                if _task_name_matches(task, task_name):
                    matched_tasks.append(task)

    if not matched_tasks:
        if resolved_schedule_name:
            return (f"在方案“{resolved_schedule_name}”中未找到任务“{task_name}”。", {"missing_slots": []}, [])
        return (f"未找到名称匹配“{task_name}”的任务。", {"missing_slots": []}, [])

    updated_ids: List[str] = []
    for task in matched_tasks:
        task_id = _task_id(task)
        if _remote_enabled() and task_id and _is_numeric_id(task_id):
            try:
                _remote_set_task_state(task_id, state_value)
            except HTTPException:
                continue
        task["taskstate"] = state_value
        task["status"] = _task_display_status(state_value, task.get("status"))
        if task_id:
            updated_ids.append(str(task_id))

    if _remote_enabled() and not updated_ids:
        return (f"{action_text}失败：没有可执行的任务ID，或远端执行失败。", {"missing_slots": []}, [])

    _touch_generated_at(payload)
    _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
    action_log = _build_action_log(
        action_name,
        resolved_schedule_name,
        updated_ids,
        mode="runtime",
        details={"task_name": task_name, "schedule_name": resolved_schedule_name, "count": len(matched_tasks)},
    )
    return (f"已{action_text}任务：{task_name}。", {"missing_slots": []}, [action_log])


def _apply_task_pause_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_task_pause_resume_intent(
        text,
        slots,
        state_value=2,
        action_name="task_pause",
        action_text="暂停",
    )


def _apply_task_resume_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_task_pause_resume_intent(
        text,
        slots,
        state_value=3,
        action_name="task_resume",
        action_text="恢复",
    )


def _apply_play_media_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    media_text = _slot_text(slots, "media_name", "CONTENT", "TASK", "audio", "medianame")
    if not media_text:
        return ("请补充要播放的媒体名称（media_name）。", {"missing_slots": ["media_name"]}, [])
    if not _remote_enabled():
        return ("未配置远端服务，无法执行即时媒体播放。", {"missing_slots": []}, [])

    terminal_ids, unresolved = _resolve_terminal_ids_for_play_media(slots)
    if not terminal_ids:
        missing = ["zone_name/terminal_id/terminal_name"]
        detail = "请至少提供分区、终端ID或终端名称中的一个。"
        if unresolved:
            detail = f"{detail} 未匹配信息：{unresolved}。"
        return (detail, {"missing_slots": missing}, [])

    media_map = _remote_media_map()
    media_match = _match_media_from_map(media_text, media_map)
    if not media_match:
        return (f"媒体库中未找到“{media_text}”。", {"missing_slots": []}, [])
    media_id, media_name = str(media_match[0]), str(media_match[1])

    timelength, timelengthtype = _parse_play_mode_slots(slots)
    volume = _parse_volume_slot(slots)
    addtemp_playtype = 1 if timelengthtype == 1 else 2
    addtemp_playlength = timelength * 60 if addtemp_playtype == 1 else timelength

    created_task_id: Optional[str] = None
    try:
        created_task_id = _remote_add_temp_task(
            media_ids=[media_id],
            terminal_ids=terminal_ids,
            volume=volume,
            playtype=addtemp_playtype,
            playlength=addtemp_playlength,
            playpriority=10,
        )
    except HTTPException as exc:
        return (f"即时媒体播放失败：{exc.detail}", {"missing_slots": []}, [])

    offline_names: List[str] = []
    try:
        _, offline_names = _check_terminal_online_status(terminal_ids)
    except Exception:
        offline_names = []

    duration_desc = f"{timelength}次" if timelengthtype == 2 else f"{timelength}分钟"
    reply = f"已执行即时媒体播放：{media_name}，目标终端 {len(terminal_ids)} 个，播放{duration_desc}。"
    if offline_names:
        unique_offline = _unique_list(offline_names)
        warning = "、".join(unique_offline[:5])
        if len(unique_offline) > 5:
            warning += f" 等{len(unique_offline)}个终端"
        reply += f"\n注意：{warning} 当前离线。"
    if unresolved:
        reply += f"\n未匹配项：{unresolved}。"

    action_task_ids = [created_task_id] if created_task_id else []
    action_log = _build_action_log(
        "play_media",
        "",
        action_task_ids,
        mode="runtime",
        details={
            "media_name": media_name,
            "terminal_count": len(terminal_ids),
            "timelength": timelength,
            "timelengthtype": timelengthtype,
            "playtype": addtemp_playtype,
            "playlength": addtemp_playlength,
            "volume": volume,
            "unresolved": unresolved,
        },
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_replace_media_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    old_media = _slot_text(slots, "media_name", "media_old", "old_media", "source_media")
    new_media = _slot_text(slots, "new_media_name", "media_new", "new_media", "target_media")
    missing: List[str] = []
    if not old_media:
        missing.append("media_old")
    if not new_media:
        missing.append("media_new")
    if missing:
        return ("请补充完整：旧媒体与新媒体名称。", {"missing_slots": missing}, [])

    if _remote_enabled():
        media_map = _remote_media_map()
    else:
        media_map = {}
        for item in _remote_data_list(_store_get("all_audio")):
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("medianame") or item.get("media_name")
            media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
            if name and media_id is not None:
                media_map[str(name)] = str(media_id)

    old_match = _match_media_from_map(old_media, media_map)
    new_match = _match_media_from_map(new_media, media_map)
    if not old_match:
        return (f"媒体库中未找到旧媒体：{old_media}。", {"missing_slots": []}, [])
    if not new_match:
        return (f"媒体库中未找到新媒体：{new_media}。", {"missing_slots": []}, [])
    old_media_id, old_media_name = str(old_match[0]), str(old_match[1])
    new_media_id, new_media_name = str(new_match[0]), str(new_match[1])
    if old_media_id == new_media_id:
        return ("旧媒体与新媒体相同，无需替换。", {"missing_slots": []}, [])

    snapshot = _clone_payload(_load_schedules_payload())
    payload = _clone_payload(snapshot)
    updated = 0
    updated_ids: List[str] = []
    old_compact = _compact_text(old_media_name)

    def maybe_replace(task: dict) -> bool:
        if not isinstance(task, dict):
            return False
        media_id = task.get("mediaid") or task.get("media_id")
        media_name = task.get("medianame") or task.get("audio") or task.get("taskname")
        by_id = media_id is not None and str(media_id) == old_media_id
        by_name = bool(media_name) and _compact_text(str(media_name)) == old_compact
        if not by_id and not by_name:
            return False
        task["mediaid"] = _coerce_int(new_media_id, 0)
        task["medianame"] = new_media_name
        if not task.get("audio") or _compact_text(str(task.get("audio"))) == old_compact:
            task["audio"] = new_media_name
        return True

    for schedule in payload.get("schedules", []):
        tasks = schedule.get("tasks") if isinstance(schedule, dict) else None
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if maybe_replace(task):
                updated += 1
                task_id = _task_id(task)
                if task_id:
                    updated_ids.append(task_id)
    for key in ("broadcasts", "livecasts"):
        items = payload.get(key) if isinstance(payload.get(key), list) else []
        for task in items:
            if maybe_replace(task):
                updated += 1
                task_id = _task_id(task)
                if task_id:
                    updated_ids.append(task_id)

    if updated <= 0:
        return (f"没有找到引用“{old_media_name}”的任务。", {"missing_slots": []}, [])

    try:
        _commit_payload_with_rollback(payload, snapshot, sync_schedules=True, sync_broadcasts=True, sync_livecasts=True)
    except HTTPException as exc:
        return (f"媒体替换失败并已回滚：{exc.detail}", {"missing_slots": []}, [])

    action_log = _build_action_log(
        "replace_media",
        "",
        updated_ids,
        details={"media_old": old_media_name, "media_new": new_media_name, "count": updated},
    )
    return (
        f"已将“{old_media_name}”替换为“{new_media_name}”，共更新 {updated} 条任务（含作息、broadcasts、livecasts）。",
        {"missing_slots": []},
        [action_log],
    )


def _find_schedule_loose(payload: dict, schedule_name: str) -> Optional[dict]:
    schedule = _find_schedule(payload, schedule_name)
    if schedule:
        return schedule
    target = _compact_text(schedule_name)
    if not target:
        return None
    schedules = payload.get("schedules") if isinstance(payload, dict) else []
    if not isinstance(schedules, list):
        return None
    for item in schedules:
        if not isinstance(item, dict):
            continue
        name = str(item.get("schedule_name") or item.get("name") or "")
        compact = _compact_text(name)
        if compact and (compact == target or target in compact or compact in target):
            return item
    return None


def _parse_time_offset_minutes(value: str) -> Optional[int]:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if "半小时" in text:
        return 30
    match = re.search(r"(-?\d+(?:\.\d+)?)\s*(分钟|分|小时|时|天|日|周|星期|个月|月|年)", text)
    if not match:
        number = _first_int_from_text(text)
        return number if number is not None else None
    number = float(match.group(1))
    unit = match.group(2)
    if unit in {"分钟", "分"}:
        return int(round(number))
    if unit in {"小时", "时"}:
        return int(round(number * 60))
    if unit in {"天", "日"}:
        return int(round(number * 24 * 60))
    if unit in {"周", "星期"}:
        return int(round(number * 7 * 24 * 60))
    if unit in {"月", "个月"}:
        return int(round(number * 30 * 24 * 60))
    if unit == "年":
        return int(round(number * 365 * 24 * 60))
    return int(round(number))


def _shift_hhmmss_with_day_delta(value: object, delta_minutes: int) -> Tuple[str, int]:
    raw = _format_hhmmss(str(value or "00:00:00")) or "00:00:00"
    parts = str(raw).split(":")
    if len(parts) < 2:
        return raw, 0
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) >= 3 else 0
    except Exception:
        return raw, 0
    base = datetime(2000, 1, 1, hour=hour, minute=minute, second=second)
    shifted = base + timedelta(minutes=delta_minutes)
    day_delta = (shifted.date() - base.date()).days
    return shifted.strftime("%H:%M:%S"), day_delta


def _rotate_weekdays(weekdays: List[str], day_delta: int) -> List[str]:
    ordered = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    offset = day_delta % 7
    if not weekdays or offset == 0:
        return _unique_list([str(day) for day in weekdays if day])
    rotated: List[str] = []
    for day in weekdays:
        if day not in ordered:
            continue
        idx = ordered.index(day)
        rotated.append(ordered[(idx + offset) % 7])
    return [day for day in ordered if day in _unique_list(rotated)]


def _shift_task_by_minutes(task: dict, delta_minutes: int) -> dict:
    shifted = _clone_payload(task)
    new_time, day_delta = _shift_hhmmss_with_day_delta(shifted.get("starttime") or shifted.get("time"), delta_minutes)
    shifted["starttime"] = new_time
    shifted["time"] = _format_hhmm(new_time)
    if day_delta == 0:
        return shifted
    weekdays = shifted.get("weekdays")
    if isinstance(weekdays, list) and weekdays:
        rotated = _rotate_weekdays([str(day) for day in weekdays if day], day_delta)
        if rotated:
            shifted["weekdays"] = rotated
            shifted["execmode"] = _execmode_from_weekdays(rotated)
    else:
        mapped = _weekdays_from_execmode(shifted.get("execmode"))
        if mapped:
            rotated = _rotate_weekdays(mapped, day_delta)
            shifted["weekdays"] = rotated
            shifted["execmode"] = _execmode_from_weekdays(rotated)
    start_dt = _parse_iso_date(shifted.get("startdate"))
    end_dt = _parse_iso_date(shifted.get("enddate"))
    if start_dt:
        shifted["startdate"] = (start_dt + timedelta(days=day_delta)).strftime("%Y-%m-%d")
    if end_dt:
        shifted["enddate"] = (end_dt + timedelta(days=day_delta)).strftime("%Y-%m-%d")
    return shifted


def _media_map_for_replace() -> dict:
    if _remote_enabled():
        return _remote_media_map()
    media_map: Dict[str, str] = {}
    for item in _remote_data_list(_store_get("all_audio")):
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("medianame") or item.get("media_name")
        media_id = item.get("mediaid") or item.get("id") or item.get("media_id")
        if name and media_id is not None:
            media_map[str(name)] = str(media_id)
    return media_map


def _resolve_schedule_and_task_slots(slots: dict) -> Tuple[str, str]:
    schedule_name = _slot_text(slots, "schedule_name", "schedule_id", "SCHEDULE", "SCHEDULE_ID")
    task_name = _slot_text(slots, "task_name", "TASK", "CONTENT", "task")
    return schedule_name, task_name


def _apply_enable_disable_schedule_intent(
    text: str,
    slots: dict,
    *,
    enabled: bool,
    action_name: str,
) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name, task_name = _resolve_schedule_and_task_slots(slots)
    if not schedule_name and not task_name:
        return ("请提供方案名称或任务名称。", {"missing_slots": ["schedule_name/task_name"]}, [])

    payload = _clone_payload(_load_schedules_payload())
    target_schedule_name = ""
    candidate_tasks: List[dict] = []

    if schedule_name:
        schedule = _find_schedule_loose(payload, schedule_name)
        if not schedule:
            return (f"未找到作息方案：{schedule_name}。", {"missing_slots": []}, [])
        target_schedule_name = str(schedule.get("schedule_name") or schedule.get("name") or schedule_name)
        tasks = schedule.get("tasks")
        if not isinstance(tasks, list):
            tasks = []
        if task_name:
            candidate_tasks = [task for task in tasks if _task_name_matches(task, task_name)]
            if not candidate_tasks:
                return (f"在方案“{target_schedule_name}”中未找到任务“{task_name}”。", {"missing_slots": []}, [])
        else:
            schedule["status"] = "启用" if enabled else "停用"
            if _remote_enabled():
                try:
                    _remote_set_schedule_status(target_schedule_name, enabled)
                except HTTPException as exc:
                    return (f"设置方案状态失败：{exc.detail}", {"missing_slots": []}, [])
            _touch_generated_at(payload)
            _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
            action_log = _build_action_log(
                action_name,
                target_schedule_name,
                [],
                mode="runtime",
                details={"enabled": enabled, "scope": "schedule"},
            )
            state_text = "启用" if enabled else "停用"
            return (f"已{state_text}方案“{target_schedule_name}”。", {"missing_slots": []}, [action_log])
    else:
        schedules = payload.get("schedules") if isinstance(payload.get("schedules"), list) else []
        for schedule in schedules:
            tasks = schedule.get("tasks") if isinstance(schedule, dict) else None
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                if _task_name_matches(task, task_name):
                    candidate_tasks.append(task)
        for key in ("broadcasts", "livecasts"):
            items = payload.get(key) if isinstance(payload.get(key), list) else []
            for task in items:
                if _task_name_matches(task, task_name):
                    candidate_tasks.append(task)
        if not candidate_tasks:
            return (f"未找到任务“{task_name}”。", {"missing_slots": []}, [])

    state_value = 1 if enabled else 0
    display_status = _task_display_status(state_value, "执行中" if enabled else "停止")
    updated_ids: List[str] = []
    for task in candidate_tasks:
        task_id = _task_id(task)
        if _remote_enabled() and task_id and _is_numeric_id(task_id):
            try:
                _remote_set_task_state(task_id, state_value)
            except HTTPException:
                continue
        task["taskstate"] = state_value
        task["status"] = display_status
        if task_id:
            updated_ids.append(task_id)
    _touch_generated_at(payload)
    _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
    state_text = "启用" if enabled else "停用"
    scope_text = f"方案“{target_schedule_name}”中的任务" if target_schedule_name else "任务"
    action_log = _build_action_log(
        action_name,
        target_schedule_name,
        updated_ids,
        mode="runtime",
        details={"enabled": enabled, "scope": scope_text, "task_name": task_name},
    )
    return (f"已{state_text}{scope_text}，共 {len(updated_ids) or len(candidate_tasks)} 条。", {"missing_slots": []}, [action_log])


def _apply_enable_schedule_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_enable_disable_schedule_intent(text, slots, enabled=True, action_name="enable_schedule")


def _apply_disable_schedule_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_enable_disable_schedule_intent(text, slots, enabled=False, action_name="disable_schedule")


def _apply_shift_schedule_intent(
    text: str,
    slots: dict,
    *,
    later: bool,
    action_name: str,
) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name = _slot_text(slots, "schedule_name", "schedule_id", "SCHEDULE", "SCHEDULE_ID")
    new_schedule_name = _slot_text(slots, "new_schedule_name", "target_schedule_name")
    offset_text = _slot_text(slots, "time_offset", "duration_offset")
    missing: List[str] = []
    if not schedule_name:
        missing.append("schedule_name")
    if not offset_text:
        missing.append("time_offset")
    if not new_schedule_name:
        missing.append("new_schedule_name")
    if missing:
        return ("请补充完整：源方案、位移量和新方案名称。", {"missing_slots": missing}, [])

    offset_minutes = _parse_time_offset_minutes(offset_text)
    if offset_minutes is None:
        return ("time_offset 解析失败，请使用如“30分钟/1小时/1天”格式。", {"missing_slots": []}, [])
    if offset_minutes <= 0:
        return ("time_offset 需要大于0。", {"missing_slots": []}, [])
    if not later:
        offset_minutes = -offset_minutes

    snapshot = _clone_payload(_load_schedules_payload())
    payload = _clone_payload(snapshot)
    source = _find_schedule_loose(payload, schedule_name)
    if not source:
        return (f"未找到源方案：{schedule_name}。", {"missing_slots": []}, [])
    if _find_schedule(payload, new_schedule_name):
        return (f"目标方案“{new_schedule_name}”已存在，请换一个名称。", {"missing_slots": []}, [])

    source_name = str(source.get("schedule_name") or source.get("name") or schedule_name)
    target = _clone_payload(source)
    target["schedule_name"] = new_schedule_name
    if "name" in target:
        target["name"] = new_schedule_name
    source_tasks = target.get("tasks") if isinstance(target.get("tasks"), list) else []
    shifted_tasks: List[dict] = []
    next_id = _coerce_int(_next_schedule_task_id(payload), 1)
    for task in source_tasks:
        if not isinstance(task, dict):
            continue
        shifted_task = _shift_task_by_minutes(task, offset_minutes)
        shifted_task["taskid"] = str(next_id)
        shifted_task["id"] = str(next_id)
        shifted_task["sechename"] = new_schedule_name
        next_id += 1
        shifted_tasks.append(shifted_task)
    target["tasks"] = shifted_tasks

    schedules = payload.get("schedules")
    if not isinstance(schedules, list):
        schedules = []
    schedules.append(target)
    payload["schedules"] = schedules

    try:
        _commit_payload_with_rollback(payload, snapshot, sync_schedules=True, sync_broadcasts=False, sync_livecasts=False)
    except HTTPException as exc:
        return (f"方案位移失败并已回滚：{exc.detail}", {"missing_slots": []}, [])

    action_log = _build_action_log(
        action_name,
        new_schedule_name,
        [],
        details={
            "source_schedule_name": source_name,
            "new_schedule_name": new_schedule_name,
            "time_offset": offset_text,
            "count": len(shifted_tasks),
        },
    )
    direction = "向后" if later else "向前"
    return (
        f"已基于“{source_name}”生成“{new_schedule_name}”，并将任务整体{direction}位移 {offset_text}。",
        {"missing_slots": []},
        [action_log],
    )


def _apply_shift_schedule_later_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_shift_schedule_intent(text, slots, later=True, action_name="shift_schedule_later")


def _apply_shift_schedule_earlier_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_shift_schedule_intent(text, slots, later=False, action_name="shift_schedule_earlier")


def _apply_delete_schedule_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name = _slot_text(slots, "schedule_name", "schedule_id", "SCHEDULE", "SCHEDULE_ID")
    if not schedule_name:
        return ("请补充要删除的方案名称（schedule_name）。", {"missing_slots": ["schedule_name"]}, [])

    snapshot = _clone_payload(_load_schedules_payload())
    payload = _clone_payload(snapshot)
    schedules = payload.get("schedules") if isinstance(payload.get("schedules"), list) else []
    removed_schedule = _find_schedule_loose(payload, schedule_name)
    if not removed_schedule:
        return (f"未找到方案：{schedule_name}。", {"missing_slots": []}, [])
    removed_name = str(removed_schedule.get("schedule_name") or removed_schedule.get("name") or schedule_name)
    task_ids = [str(_task_id(task)) for task in removed_schedule.get("tasks", []) if isinstance(task, dict) and _task_id(task)]
    payload["schedules"] = [item for item in schedules if item is not removed_schedule]

    try:
        _commit_payload_with_rollback(payload, snapshot, sync_schedules=True, sync_broadcasts=False, sync_livecasts=False)
    except HTTPException as exc:
        return (f"删除方案失败并已回滚：{exc.detail}", {"missing_slots": []}, [])

    action_log = _build_action_log("delete_schedule", removed_name, task_ids, details={"count": len(task_ids)})
    return (f"已删除方案“{removed_name}”。", {"missing_slots": []}, [action_log])


def _apply_replace_media_in_task_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name = _slot_text(slots, "schedule_name", "schedule_id", "SCHEDULE", "SCHEDULE_ID")
    old_media = _slot_text(slots, "media_name", "media_old", "old_media")
    new_media = _slot_text(slots, "new_media_name", "media_new", "new_media")
    missing: List[str] = []
    if not schedule_name:
        missing.append("schedule_name")
    if not old_media:
        missing.append("media_name")
    if not new_media:
        missing.append("new_media_name")
    if missing:
        return ("请补充完整：方案名称、旧媒体、新媒体。", {"missing_slots": missing}, [])

    media_map = _media_map_for_replace()
    old_match = _match_media_from_map(old_media, media_map)
    new_match = _match_media_from_map(new_media, media_map)
    if not old_match:
        return (f"媒体库中未找到旧媒体：{old_media}。", {"missing_slots": []}, [])
    if not new_match:
        return (f"媒体库中未找到新媒体：{new_media}。", {"missing_slots": []}, [])
    old_media_id, old_media_name = str(old_match[0]), str(old_match[1])
    new_media_id, new_media_name = str(new_match[0]), str(new_match[1])
    if old_media_id == new_media_id:
        return ("旧媒体与新媒体相同，无需替换。", {"missing_slots": []}, [])

    snapshot = _clone_payload(_load_schedules_payload())
    payload = _clone_payload(snapshot)
    schedule = _find_schedule_loose(payload, schedule_name)
    if not schedule:
        return (f"未找到方案：{schedule_name}。", {"missing_slots": []}, [])
    resolved_schedule_name = str(schedule.get("schedule_name") or schedule.get("name") or schedule_name)
    tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []

    old_compact = _compact_text(old_media_name)
    updated = 0
    updated_ids: List[str] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        media_id = task.get("mediaid") or task.get("media_id")
        media_name = task.get("medianame") or task.get("audio") or task.get("taskname")
        by_id = media_id is not None and str(media_id) == old_media_id
        by_name = bool(media_name) and _compact_text(str(media_name)) == old_compact
        if not by_id and not by_name:
            continue
        task["mediaid"] = _coerce_int(new_media_id, 0)
        task["medianame"] = new_media_name
        if not task.get("audio") or _compact_text(str(task.get("audio"))) == old_compact:
            task["audio"] = new_media_name
        task_id = _task_id(task)
        if task_id:
            updated_ids.append(task_id)
        updated += 1

    if updated <= 0:
        return (f"在方案“{resolved_schedule_name}”中未找到引用“{old_media_name}”的任务。", {"missing_slots": []}, [])

    try:
        _commit_payload_with_rollback(payload, snapshot, sync_schedules=True, sync_broadcasts=False, sync_livecasts=False)
    except HTTPException as exc:
        return (f"媒体替换失败并已回滚：{exc.detail}", {"missing_slots": []}, [])

    action_log = _build_action_log(
        "replace_media_in_task",
        resolved_schedule_name,
        updated_ids,
        details={"media_old": old_media_name, "media_new": new_media_name, "count": updated},
    )
    return (
        f"已在方案“{resolved_schedule_name}”中将“{old_media_name}”替换为“{new_media_name}”，共 {updated} 条。",
        {"missing_slots": []},
        [action_log],
    )


def _resolve_terminal_ids_from_slots(slots: dict) -> Tuple[List[str], Dict[str, List[str]]]:
    return _resolve_terminal_ids_for_play_media(slots)


def _post_remote_eventid(path: str, ids: List[str]) -> None:
    cleaned = [str(item).strip() for item in ids if str(item).strip() and str(item).strip() != "0"]
    if not cleaned:
        raise HTTPException(status_code=400, detail="Missing terminal ids.")
    payload = {"id": ",".join(_unique_list(cleaned))}
    _remote_request(
        "POST",
        path,
        json_body=None if REMOTE_POST_AS_FORM else payload,
        form_body=payload if REMOTE_POST_AS_FORM else None,
    )


def _task_state_value(task: dict) -> int:
    if not isinstance(task, dict):
        return 0
    if task.get("taskstate") is not None:
        return _coerce_int(task.get("taskstate"), _task_state_from_label(task.get("status") or ""))
    return _task_state_from_label(task.get("status") or "")


def _terminal_lookup_for_actions() -> dict:
    try:
        lookup = _remote_terminal_lookup() if _remote_enabled() else {}
    except HTTPException:
        lookup = {}
    if isinstance(lookup, dict) and lookup:
        return lookup
    built: Dict[str, dict] = {}
    for item in _store_terminalinfo_items():
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        if terminal_id is None:
            continue
        name = item.get("name") or item.get("ip") or f"terminal-{terminal_id}"
        built[str(terminal_id)] = {"name": str(name), "zone": item.get("zone")}
    return built


def _apply_query_terminal_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("未配置远端服务，无法查询终端状态。", {"missing_slots": []}, [])
    terminal_ids, unresolved = _resolve_terminal_ids_from_slots(slots)
    if not terminal_ids:
        return ("请至少提供终端ID、终端名称或分区名称。", {"missing_slots": ["terminal_id/terminal_name/zone_name"]}, [])

    info_map: Dict[str, dict] = {}
    for item in _remote_terminalinfo_items():
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        if terminal_id in (None, "", 0, "0"):
            continue
        info_map[str(terminal_id)] = item

    rows: List[dict] = []
    online = 0
    for terminal_id in terminal_ids:
        item = info_map.get(str(terminal_id), {})
        name = item.get("name") or item.get("ip") or f"终端{terminal_id}"
        netstate = str(item.get("netstate", "1"))
        if netstate != "0":
            online += 1
        rows.append(
            {
                "terminal_id": str(terminal_id),
                "terminal_name": str(name),
                "zone": item.get("zone"),
                "netstate": netstate,
                "devicestate": item.get("devicestate"),
                "taskstate": item.get("taskstate"),
            }
        )

    offline = len(rows) - online
    reply = f"已查询终端状态：共 {len(rows)} 个，在线 {online} 个，离线 {offline} 个。"
    if unresolved:
        reply += f"\n未匹配项：{unresolved}。"
    action_log = _build_action_log(
        "query_terminal",
        "",
        [],
        mode="query",
        details={"count": len(rows), "online": online, "offline": offline, "terminals": rows, "unresolved": unresolved},
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_enable_disable_terminal_intent(
    text: str,
    slots: dict,
    *,
    enabled: bool,
    action_name: str,
) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("未配置远端服务，无法执行终端控制。", {"missing_slots": []}, [])
    terminal_ids, unresolved = _resolve_terminal_ids_from_slots(slots)
    if not terminal_ids:
        return ("请至少提供终端ID、终端名称或分区名称。", {"missing_slots": ["terminal_id/terminal_name/zone_name"]}, [])
    path = "/terminal/enable" if enabled else "/terminal/disable"
    try:
        _post_remote_eventid(path, terminal_ids)
    except HTTPException as exc:
        return (f"终端状态设置失败：{exc.detail}", {"missing_slots": []}, [])
    state_text = "启用" if enabled else "停用"
    reply = f"已{state_text}终端 {len(terminal_ids)} 个。"
    if unresolved:
        reply += f"\n未匹配项：{unresolved}。"
    action_log = _build_action_log(
        action_name,
        "",
        [],
        mode="runtime",
        details={"terminal_ids": terminal_ids, "count": len(terminal_ids), "unresolved": unresolved},
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_enable_terminal_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_enable_disable_terminal_intent(text, slots, enabled=True, action_name="enable_terminal")


def _apply_disable_terminal_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_enable_disable_terminal_intent(text, slots, enabled=False, action_name="disable_terminal")


def _apply_sync_terminal_time_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("未配置远端服务，无法执行终端受时。", {"missing_slots": []}, [])
    terminal_ids, unresolved = _resolve_terminal_ids_from_slots(slots)
    if not terminal_ids:
        return ("请至少提供终端ID、终端名称或分区名称。", {"missing_slots": ["terminal_id/terminal_name/zone_name"]}, [])
    try:
        _post_remote_eventid("/terminal/syncntp", terminal_ids)
    except HTTPException as exc:
        return (f"终端受时失败：{exc.detail}", {"missing_slots": []}, [])
    reply = f"已向 {len(terminal_ids)} 个终端下发受时指令。"
    if unresolved:
        reply += f"\n未匹配项：{unresolved}。"
    action_log = _build_action_log(
        "sync_terminal_time",
        "",
        [],
        mode="runtime",
        details={"terminal_ids": terminal_ids, "count": len(terminal_ids), "unresolved": unresolved},
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_check_terminal_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("未配置远端服务，无法执行终端自检。", {"missing_slots": []}, [])
    terminal_ids, unresolved = _resolve_terminal_ids_from_slots(slots)
    if not terminal_ids:
        terminal_ids = []
        for item in _remote_terminalinfo_items():
            if not isinstance(item, dict):
                continue
            terminal_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
            if terminal_id in (None, "", 0, "0"):
                continue
            terminal_ids.append(str(terminal_id))
        terminal_ids = _unique_list(terminal_ids)
    if not terminal_ids:
        return ("未找到可自检的终端。", {"missing_slots": []}, [])

    online_ids, offline_names = _check_terminal_online_status(terminal_ids)
    offline_names = _unique_list(offline_names)
    reply = f"终端自检完成：共 {len(terminal_ids)} 个，在线 {len(online_ids)} 个，离线 {len(offline_names)} 个。"
    if offline_names:
        preview = "、".join(offline_names[:8])
        if len(offline_names) > 8:
            preview += f" 等{len(offline_names)}个终端"
        reply += f"\n离线终端：{preview}。"
    if unresolved:
        reply += f"\n未匹配项：{unresolved}。"
    action_log = _build_action_log(
        "check_terminal",
        "",
        [],
        mode="query",
        details={
            "count": len(terminal_ids),
            "online_ids": online_ids,
            "offline_names": offline_names,
            "unresolved": unresolved,
        },
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_create_zone_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("Remote service is not configured; cannot create zone.", {"missing_slots": []}, [])
    zone_names = _split_slot_values(_slot_text(slots, "zone_name", "ZONE"))
    if not zone_names:
        return ("Please provide zone_name.", {"missing_slots": ["zone_name"]}, [])

    existing_compact = {
        _compact_text(_zone_item_name(item)): _zone_item_name(item)
        for item in _remote_zone_items()
        if isinstance(item, dict)
    }

    created: List[str] = []
    skipped: List[str] = []
    failures: Dict[str, List[dict]] = {}
    for zone_name in zone_names:
        compact = _compact_text(zone_name)
        if compact and compact in existing_compact:
            skipped.append(zone_name)
            continue
        ok, attempts = _try_create_zone_remote(zone_name)
        if ok:
            created.append(zone_name)
            existing_compact[compact] = zone_name
            continue
        skipped.append(zone_name)
        failures[zone_name] = attempts

    try:
        _sync_remote_data(force=True, keys=["all_loc"])
    except Exception:
        pass

    if not created:
        detail_hint = ""
        for failed_zone_name, attempts in failures.items():
            for attempt in attempts:
                error_text = str(attempt.get("error") or "").strip()
                if error_text:
                    detail_hint = f"{failed_zone_name}: {error_text}"
                    break
            if detail_hint:
                break
        reply = "No zone was created. Remote endpoint rejected the request or payload did not match."
        if detail_hint:
            reply = reply + chr(10) + "First error: " + detail_hint
        action_log = _build_action_log(
            "create_zone",
            "",
            [],
            mode="runtime",
            details={"created": created, "skipped": skipped, "failures": failures},
        )
        return (reply, {"missing_slots": []}, [action_log])

    reply = "Created zones: " + ", ".join(created) + "."
    if skipped:
        reply = reply + chr(10) + "Skipped: " + ", ".join(skipped) + "."
    if failures:
        reply = reply + chr(10) + "Some zones failed; see action_log.details.failures."
    action_log = _build_action_log(
        "create_zone",
        "",
        [],
        mode="runtime",
        details={"created": created, "skipped": skipped, "failures": failures},
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_delete_zone_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("未配置远端服务，无法删除分区。", {"missing_slots": []}, [])
    zone_names = _split_slot_values(_slot_text(slots, "zone_name", "ZONE"))
    if not zone_names:
        return ("请补充分区名称（zone_name）。", {"missing_slots": ["zone_name"]}, [])

    zone_ids, missing = _resolve_zone_ids(zone_names)
    if not zone_ids:
        return ("未找到可删除的分区。", {"missing_slots": []}, [])
    payload = {"id": ",".join(zone_ids)}
    try:
        _remote_request(
            "DELETE",
            "/terminal/terzone",
            json_body=None if REMOTE_POST_AS_FORM else payload,
            form_body=payload if REMOTE_POST_AS_FORM else None,
        )
    except HTTPException as exc:
        return (f"删除分区失败：{exc.detail}", {"missing_slots": []}, [])

    try:
        _sync_remote_data(force=True, keys=["all_loc"])
    except Exception:
        pass

    reply = f"已删除分区 {len(zone_ids)} 个。"
    if missing:
        reply += f"\n未匹配分区：{missing}。"
    action_log = _build_action_log(
        "delete_zone",
        "",
        [],
        mode="runtime",
        details={"zone_ids": zone_ids, "missing": missing},
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_add_remove_terminal_to_zone_intent(
    text: str,
    slots: dict,
    *,
    add: bool,
    action_name: str,
) -> Tuple[str, Dict[str, Any], List[dict]]:
    if not _remote_enabled():
        return ("未配置远端服务，无法执行分区终端调整。", {"missing_slots": []}, [])
    zone_names = _split_slot_values(_slot_text(slots, "zone_name", "ZONE"))
    if not zone_names:
        return ("请补充分区名称（zone_name）。", {"missing_slots": ["zone_name"]}, [])
    zone_ids, missing_zone = _resolve_zone_ids(zone_names)
    if not zone_ids:
        return ("未找到可操作的分区。", {"missing_slots": []}, [])

    terminal_ids, unresolved = _resolve_terminal_ids_from_slots(slots)
    if not terminal_ids:
        return ("请至少提供终端ID、终端名称或分区名称。", {"missing_slots": ["terminal_id/terminal_name"]}, [])

    if add:
        data = []
        for zone_id in zone_ids:
            for terminal_id in terminal_ids:
                data.append(
                    {
                        "id": _coerce_int(zone_id, 0),
                        "zone": 255,
                        "terminalid": _coerce_int(terminal_id, 0),
                        "terminalzone": 0,
                    }
                )
        payload = {"data": data}
        method = "POST"
    else:
        data = []
        for zone_id in zone_ids:
            for terminal_id in terminal_ids:
                data.append({"id": _coerce_int(terminal_id, 0), "taskid": _coerce_int(zone_id, 0)})
        payload = {"data": data}
        method = "DELETE"
    try:
        _remote_request(
            method,
            "/terminal/zoneterminal",
            json_body=payload,
            form_body=None,
            allow_form_retry=False,
        )
    except HTTPException as exc:
        return (f"分区终端调整失败：{exc.detail}", {"missing_slots": []}, [])

    try:
        _sync_remote_data(force=True, keys=["all_loc"])
    except Exception:
        pass

    op_text = "添加到" if add else "从中移除"
    reply = f"已将 {len(terminal_ids)} 个终端{op_text} {len(zone_ids)} 个分区。"
    if unresolved or missing_zone:
        reply += f"\n未匹配项：{{'zone_name': {missing_zone}, 'terminal': {unresolved}}}。"
    action_log = _build_action_log(
        action_name,
        "",
        [],
        mode="runtime",
        details={
            "zone_ids": zone_ids,
            "terminal_ids": terminal_ids,
            "missing_zone": missing_zone,
            "unresolved": unresolved,
        },
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_add_terminal_to_zone_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_add_remove_terminal_to_zone_intent(
        text,
        slots,
        add=True,
        action_name="add_terminal_to_zone",
    )


def _apply_remove_terminal_from_zone_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_add_remove_terminal_to_zone_intent(
        text,
        slots,
        add=False,
        action_name="remove_terminal_from_zone",
    )


def _select_task_targets_for_terminal_op(payload: dict, schedule_name: str, task_name: str) -> Tuple[str, List[dict]]:
    if schedule_name:
        schedule = _find_schedule_loose(payload, schedule_name)
        if not schedule:
            return "", []
        resolved_schedule_name = str(schedule.get("schedule_name") or schedule.get("name") or schedule_name)
        tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []
        if task_name:
            return resolved_schedule_name, [task for task in tasks if _task_name_matches(task, task_name)]
        return resolved_schedule_name, [task for task in tasks if isinstance(task, dict)]
    if not task_name:
        return "", []
    selected: List[dict] = []
    for key in ("broadcasts", "livecasts"):
        items = payload.get(key) if isinstance(payload.get(key), list) else []
        for task in items:
            if _task_name_matches(task, task_name):
                selected.append(task)
    return "", selected


def _apply_add_remove_terminal_to_task_intent(
    text: str,
    slots: dict,
    *,
    add: bool,
    action_name: str,
) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name, task_name = _resolve_schedule_and_task_slots(slots)
    if not schedule_name and not task_name:
        return ("请至少提供任务名称或方案名称。", {"missing_slots": ["schedule_name/task_name"]}, [])

    terminal_ids, unresolved = _resolve_terminal_ids_from_slots(slots)
    if not terminal_ids:
        return ("请至少提供终端ID、终端名称或分区名称。", {"missing_slots": ["terminal_id/terminal_name"]}, [])

    payload = _clone_payload(_load_schedules_payload())
    resolved_schedule_name, targets = _select_task_targets_for_terminal_op(payload, schedule_name, task_name)
    if not targets:
        if resolved_schedule_name and task_name:
            return (f"在方案“{resolved_schedule_name}”中未找到任务“{task_name}”。", {"missing_slots": []}, [])
        return ("未找到可操作的任务。", {"missing_slots": []}, [])

    terminal_lookup = _terminal_lookup_for_actions()
    update_ids: List[str] = []
    changed = 0
    remove_set = {str(item) for item in terminal_ids}
    for task in targets:
        if not isinstance(task, dict):
            continue
        current_ids = _get_task_terminal_ids(task)
        if add:
            new_ids = _unique_list(current_ids + terminal_ids)
        else:
            new_ids = [item for item in current_ids if str(item) not in remove_set]
        if _unique_list(current_ids) == _unique_list(new_ids):
            continue
        task_id = _task_id(task)
        if _remote_enabled() and task_id and _is_numeric_id(task_id):
            try:
                _remote_replace_taskterminals(task_id, new_ids)
            except HTTPException:
                continue
        task["terminalids"] = _unique_list(new_ids)
        if new_ids:
            first_id = new_ids[0]
            task["liveterminalid"] = _coerce_int(first_id, 0)
            lookup = terminal_lookup.get(str(first_id), {})
            if isinstance(lookup, dict) and lookup.get("name"):
                task["liveterminalname"] = str(lookup.get("name"))
            location = _location_paths_from_terminals(new_ids, terminal_lookup)
            if location:
                task["location"] = location
        else:
            task["liveterminalid"] = 0
            task["liveterminalname"] = ""
            task["location"] = []
        if task_id:
            update_ids.append(task_id)
        changed += 1

    if changed <= 0:
        return ("没有任务发生变化。", {"missing_slots": []}, [])

    _touch_generated_at(payload)
    _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
    op_text = "添加终端" if add else "移除终端"
    reply = f"已为 {changed} 条任务{op_text}。"
    if unresolved:
        reply += f"\n未匹配项：{unresolved}。"
    action_log = _build_action_log(
        action_name,
        resolved_schedule_name,
        update_ids,
        mode="runtime",
        details={
            "schedule_name": resolved_schedule_name,
            "task_name": task_name,
            "terminal_ids": terminal_ids,
            "changed": changed,
            "unresolved": unresolved,
        },
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_add_terminal_to_task_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_add_remove_terminal_to_task_intent(
        text,
        slots,
        add=True,
        action_name="add_terminal_to_task",
    )


def _apply_remove_terminal_from_task_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    return _apply_add_remove_terminal_to_task_intent(
        text,
        slots,
        add=False,
        action_name="remove_terminal_from_task",
    )


def _parse_query_datetime(value: str) -> Optional[datetime]:
    if not value:
        return None
    parsed = _parse_phase1_date(value)
    if parsed:
        return parsed
    try:
        return ENGINE._parse_time_point(str(value), None)
    except Exception:
        return None


def _task_matches_query_time(
    task: dict,
    start_dt: Optional[datetime],
    end_dt: Optional[datetime],
    start_raw: str,
) -> bool:
    if not start_dt and not end_dt:
        return _task_state_value(task) in {1, 3}
    task_minutes = _parse_time_minutes(str(task.get("starttime") or task.get("time") or ""))
    if task_minutes is None:
        return False
    if start_dt and not end_dt:
        anchor = _parse_phase1_time_anchor(start_raw) if start_raw else None
        if anchor and _task_matches_anchor(task, anchor):
            return True
        target_minutes = start_dt.hour * 60 + start_dt.minute
        return task_minutes == target_minutes
    if start_dt and end_dt:
        start_minutes = start_dt.hour * 60 + start_dt.minute
        end_minutes = end_dt.hour * 60 + end_dt.minute
        if end_minutes >= start_minutes:
            return start_minutes <= task_minutes <= end_minutes
        return task_minutes >= start_minutes or task_minutes <= end_minutes
    return True


def _collect_query_task_rows(payload: dict) -> List[dict]:
    rows: List[dict] = []
    schedules = payload.get("schedules") if isinstance(payload.get("schedules"), list) else []
    for schedule in schedules:
        if not isinstance(schedule, dict):
            continue
        schedule_name = str(schedule.get("schedule_name") or schedule.get("name") or "")
        tasks = schedule.get("tasks")
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if isinstance(task, dict):
                rows.append({"kind": "schedule", "schedule_name": schedule_name, "task": task})
    for key in ("broadcasts", "livecasts"):
        items = payload.get(key) if isinstance(payload.get(key), list) else []
        for task in items:
            if isinstance(task, dict):
                rows.append({"kind": key[:-1], "schedule_name": "", "task": task})
    return rows


def _detect_volume_direction(volume_text: str) -> Optional[str]:
    """
    检测用户意图：增加、减少还是设置到特定值
    返回: "increase", "decrease", "set", 或 None
    """
    if not volume_text:
        return None
    text_norm = str(volume_text).lower().strip()
    
    increase_keywords = {"增加", "提高", "上调", "加大", "增大", "高一点", "大一点", "加音"}
    decrease_keywords = {"减少", "降低", "下调", "减小", "降小", "低一点", "小一点", "减音"}
    
    if any(kw in text_norm for kw in increase_keywords):
        return "increase"
    if any(kw in text_norm for kw in decrease_keywords):
        return "decrease"
    
    # 尝试提取数字作为绝对值设置
    digits = "".join(ch for ch in text_norm if ch.isdigit())
    if digits and int(digits) <= 100:
        return "set"
    
    return None


def _apply_adjust_volume_global(volume_text: str) -> Tuple[str, Dict[str, Any], List[dict]]:
    """
    【场景A】全局控制：调整所有输出通道的增益
    以 ±10 为单位，范围 0-100
    """
    if not _remote_enabled():
        return ("未配置远端服务，无法调整音量。", {"missing_slots": []}, [])
    
    direction = _detect_volume_direction(volume_text)
    if not direction:
        return ("未识别出增加、减小或具体数值。请说'音量增加'或'音量减小'。", {"missing_slots": ["volume"]}, [])
    
    step = 10
    affected_count = 0
    default_volume = 50  # 默认音量基准
    
    try:
        # 获取所有终端
        term_info_items = _remote_terminalinfo_items()
        if not term_info_items:
            return ("无法获取终端列表，无法调整音量。", {"missing_slots": []}, [])
        
        affected_terminals = []
        for item in term_info_items:
            if not isinstance(item, dict):
                continue
            terminal_id = str(item.get("id") or item.get("terminalid") or item.get("terminal_id") or "")
            if not terminal_id or terminal_id == "0":
                continue
            
            term_name = item.get("name") or f"终端{terminal_id}"
            
            if direction == "increase":
                new_volume = min(100, default_volume + step)
            elif direction == "decrease":
                new_volume = max(0, default_volume - step)
            else:  # set
                new_volume = int("".join(ch for ch in str(volume_text) if ch.isdigit()) or "50")
                new_volume = max(0, min(100, new_volume))
            
            try:
                _remote_set_terminal_volume(terminal_id, new_volume)
                affected_count += 1
                affected_terminals.append({
                    "terminal_id": terminal_id,
                    "terminal_name": term_name,
                    "new_volume": new_volume,
                })
            except HTTPException:
                # 继续处理其他终端，不要中断
                pass
        
        if affected_count == 0:
            return ("无法调整任何终端的音量。", {"missing_slots": []}, [])
        
        if direction == "increase":
            action_desc = f"增加 {step}%"
        elif direction == "decrease":
            action_desc = f"减少 {step}%"
        else:
            new_vol = int("".join(ch for ch in str(volume_text) if ch.isdigit()) or "50")
            action_desc = f"设置为 {new_vol}%"
        
        reply = f"已向 {affected_count} 个终端下发音量{action_desc}的指令。"
        
        action_log = _build_action_log(
            "adjust_volume",
            "",
            [],
            mode="global",
            details={
                "action": f"将 {affected_count} 个终端音量{action_desc}",
                "direction": direction,
                "step": step if direction != "set" else None,
                "affected_count": affected_count,
                "details": affected_terminals,
            },
        )
        
        # 【缓存同步】刷新本地缓存，强制下次查询时从远端拉取最新数据
        _cache_set("media_map", {})
        _cache_set("taskinfo:broadcast", [])
        _cache_set("taskinfo:livecast", [])
        _ttl_cache_set("terminalinfo_payload", None, 0)
        
        return (reply, {"missing_slots": []}, [action_log])
    
    except Exception as exc:
        LOGGER.error(f"全局音量调整失败: {exc}")
        return ("音量调整失败，请稍后重试。", {"missing_slots": []}, [])


def _apply_adjust_volume_task(task_name: str, volume_text: str) -> Tuple[str, Dict[str, Any], List[dict]]:
    """
    【场景B】任务指向性控制：仅改变特定任务的音轨音量
    """
    if not _remote_enabled():
        return ("未配置远端服务，无法调整任务音量。", {"missing_slots": []}, [])
    
    direction = _detect_volume_direction(volume_text)
    if not direction:
        return ("未识别出增加、减小或具体数值。请说'把任务音量增加'。", {"missing_slots": ["volume"]}, [])
    
    payload = _clone_payload(_load_schedules_payload())
    rows = _collect_query_task_rows(payload)
    
    # 查找匹配的任务
    matching_tasks = [
        row for row in rows
        if _task_name_matches(row.get("task") or {}, task_name)
    ]
    
    if not matching_tasks:
        return (f"未找到任务'{task_name}'。", {"missing_slots": ["task_name"]}, [])
    
    affected_tasks = []
    step = 10
    for row in matching_tasks:
        task = row.get("task") or {}
        task_id = _task_id(task)
        if not task_id:
            continue
        
        current_volume = _coerce_int(task.get("volume"), 50)
        
        if direction == "increase":
            new_volume = min(100, current_volume + step)
            action_desc = f"增加 {step}%"
        elif direction == "decrease":
            new_volume = max(0, current_volume - step)
            action_desc = f"减少 {step}%"
        else:  # set
            new_volume = int("".join(ch for ch in str(volume_text) if ch.isdigit()) or "50")
            new_volume = max(0, min(100, new_volume))
            action_desc = f"设置为 {new_volume}%"
        
        try:
            _remote_set_task_volume(task_id, new_volume)
            affected_tasks.append({
                "task_id": task_id,
                "task_name": _phase1_task_name(task),
                "old_volume": current_volume,
                "new_volume": new_volume,
            })
        except HTTPException as exc:
            LOGGER.warning(f"调整任务 {task_id} 音量失败: {exc.detail}")
    
    if not affected_tasks:
        return (f"无法调整任务'{task_name}'的音量（可能任务不存在）。", {"missing_slots": []}, [])
    
    reply = f"已调整任务 '{task_name}' 的音量（{action_desc}）。"
    action_log = _build_action_log(
        "adjust_volume",
        "",
        [t["task_id"] for t in affected_tasks],
        mode="task",
        details={
            "task_name": task_name,
            "direction": direction,
            "step": step if direction != "set" else None,
            "affected_count": len(affected_tasks),
            "details": affected_tasks,
        },
    )
    
    # 【缓存同步】清除本地缓存，下次查询时将从远端刷新最新数据
    _cache_set("taskinfo:broadcast", [])
    _cache_set("taskinfo:livecast", [])
    _ttl_cache_set("mediainfo_payload", None, 0)
    
    return (reply, {"missing_slots": []}, [action_log])


def _apply_adjust_volume_terminal(terminal_ids: List[str], volume_text: str) -> Tuple[str, Dict[str, Any], List[dict]]:
    """
    【场景C】终端/硬件指向性控制：下发指令给特定的物理终端硬件
    """
    if not _remote_enabled():
        return ("未配置远端服务，无法调整终端音量。", {"missing_slots": []}, [])
    
    if not terminal_ids:
        return ("未指定终端。请说'走廊音箱音量减小'或'终端1音量增加'。", {"missing_slots": ["terminal_id"]}, [])
    
    direction = _detect_volume_direction(volume_text)
    if not direction:
        return ("未识别出增加、减小或具体数值。", {"missing_slots": ["volume"]}, [])
    
    # 获取终端信息
    term_info_map: Dict[str, dict] = {}
    for item in _remote_terminalinfo_items():
        if not isinstance(item, dict):
            continue
        term_id = str(item.get("id") or item.get("terminalid") or item.get("terminal_id") or "")
        if term_id and term_id != "0":
            term_info_map[term_id] = item
    
    affected_terminals = []
    step = 10
    default_volume = 50
    
    for term_id in terminal_ids:
        term_info = term_info_map.get(str(term_id), {})
        term_name = term_info.get("name") or f"终端{term_id}"
        
        # 计算目标音量
        if direction == "increase":
            new_volume = min(100, default_volume + step)
            action_desc = f"增加 {step}%"
        elif direction == "decrease":
            new_volume = max(0, default_volume - step)
            action_desc = f"减少 {step}%"
        else:  # set
            digits_str = "".join(ch for ch in str(volume_text) if ch.isdigit())
            new_volume = int(digits_str) if digits_str else 50
            new_volume = max(0, min(100, new_volume))
            action_desc = f"设置为 {new_volume}%"
        
        try:
            # 调用远端接口调整终端音量
            _remote_set_terminal_volume(term_id, new_volume)
            affected_terminals.append({
                "terminal_id": term_id,
                "terminal_name": term_name,
                "new_volume": new_volume,
                "action": action_desc,
            })
        except HTTPException as exc:
            LOGGER.warning(f"调整终端 {term_id} 音量失败: {exc.detail}")
    
    if not affected_terminals:
        return ("未能成功调整任何终端的音量。", {"missing_slots": []}, [])
    
    term_names = "、".join([t["terminal_name"] for t in affected_terminals])
    # 使用第一个操作的描述作为统一描述（如果有多个）
    first_action = affected_terminals[0]["action"]
    reply = f"已调整 {term_names} 的音量（{first_action}）。"
    
    action_log = _build_action_log(
        "adjust_volume",
        "",
        [],
        mode="terminal",
        details={
            "direction": direction,
            "step": step if direction != "set" else None,
            "affected_count": len(affected_terminals),
            "details": affected_terminals,
        },
    )
    
    # 【缓存同步】清除终端信息缓存，确保下次查询时获取最新状态
    _ttl_cache_set("terminalinfo_payload", None, 0)
    _cache_set("media_map", {})
    
    return (reply, {"missing_slots": []}, [action_log])


def _apply_adjust_volume_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    """
    处理音量调整意图，支持三个场景：
    - 场景A：全局控制（无目标）
    - 场景B：任务指向（task_name）
    - 场景C：终端指向（terminal_id/terminal_name/zone_name）
    """
    volume_text = _slot_text(slots, "volume")
    if not volume_text:
        return ("请告诉我是增加还是减小音量，或者增加/减小到多少。", {"missing_slots": ["volume"]}, [])
    
    task_name = _slot_text(slots, "task_name")
    terminal_ids, _ = _resolve_terminal_ids_from_slots(slots)
    
    # 优先级：有任务→有终端→全局
    if task_name:
        return _apply_adjust_volume_task(task_name, volume_text)
    
    if terminal_ids:
        return _apply_adjust_volume_terminal(terminal_ids, volume_text)
    
    # 默认：全局调整
    return _apply_adjust_volume_global(volume_text)


def _apply_query_task_intent(text: str, slots: dict) -> Tuple[str, Dict[str, Any], List[dict]]:
    schedule_name, task_name = _resolve_schedule_and_task_slots(slots)
    start_raw = _slot_text(slots, "time_range_start", "start_time", "start")
    end_raw = _slot_text(slots, "time_range_end", "end_time", "end")

    start_dt = _parse_query_datetime(start_raw) if start_raw else None
    end_dt = _parse_query_datetime(end_raw) if end_raw else None
    if start_raw and not start_dt:
        return ("time_range_start 解析失败，请换一种时间表达。", {"missing_slots": []}, [])
    if end_raw and not end_dt:
        return ("time_range_end 解析失败，请换一种时间表达。", {"missing_slots": []}, [])
    if start_dt and end_dt and end_dt < start_dt and not (ENGINE._contains_date_word(end_raw) if end_raw else False):
        end_dt = end_dt + timedelta(days=1)

    payload = _clone_payload(_load_schedules_payload())
    rows = _collect_query_task_rows(payload)

    if schedule_name:
        rows = [
            row
            for row in rows
            if row.get("kind") == "schedule"
            and _schedule_name_matches({"schedule_name": row.get("schedule_name")}, schedule_name)
        ]
    if task_name:
        rows = [row for row in rows if _task_name_matches(row.get("task") or {}, task_name)]
    rows = [row for row in rows if _task_matches_query_time(row.get("task") or {}, start_dt, end_dt, start_raw)]

    if not rows:
        return ("未查询到匹配任务。", {"missing_slots": []}, [])

    rows.sort(key=lambda row: _parse_time_minutes(str((row.get("task") or {}).get("starttime") or "")) or 0)
    task_items: List[dict] = []
    for row in rows[:50]:
        task = row.get("task") or {}
        state_value = _task_state_value(task)
        task_items.append(
            {
                "task_id": _task_id(task),
                "task_name": _phase1_task_name(task),
                "time": _format_hhmm(str(task.get("starttime") or task.get("time") or "")),
                "status": task.get("status") or _task_display_status(state_value),
                "state": state_value,
                "kind": row.get("kind"),
                "schedule_name": row.get("schedule_name") or "",
            }
        )

    preview = "、".join(
        [f"{item.get('task_name') or '未命名任务'}({item.get('time') or '--:--'})" for item in task_items[:5]]
    )
    reply = f"已查询到 {len(rows)} 条任务。"
    if preview:
        reply += f"\n示例：{preview}。"
    action_log = _build_action_log(
        "query_task",
        schedule_name,
        [item["task_id"] for item in task_items if item.get("task_id")],
        mode="query",
        details={
            "count": len(rows),
            "schedule_name": schedule_name,
            "task_name": task_name,
            "time_range_start": start_raw,
            "time_range_end": end_raw,
            "tasks": task_items,
        },
    )
    return (reply, {"missing_slots": []}, [action_log])


def _apply_phase1_intent(intent: str, text: str, slots: dict) -> Optional[Tuple[str, Dict[str, Any], List[dict]]]:
    if intent == "move_schedule":
        return _apply_move_schedule_intent(text, slots)
    if intent == "swap_schedule":
        return _apply_swap_schedule_intent(text, slots)
    if intent == "cancel_schedule":
        return _apply_cancel_schedule_intent(text, slots)
    if intent == "create_scheme":
        return _apply_create_scheme_intent(text, slots)
    if intent == "play_task":
        return _apply_play_task_intent(text, slots)
    if intent == "stop_task":
        return _apply_stop_task_intent(text, slots)
    if intent in {"task_pause", "pause_task"}:
        return _apply_task_pause_intent(text, slots)
    if intent in {"task_resume", "resume_task"}:
        return _apply_task_resume_intent(text, slots)
    if intent == "play_media":
        return _apply_play_media_intent(text, slots)
    if intent == "replace_media":
        return _apply_replace_media_intent(text, slots)
    if intent == "enable_schedule":
        return _apply_enable_schedule_intent(text, slots)
    if intent == "disable_schedule":
        return _apply_disable_schedule_intent(text, slots)
    if intent == "shift_schedule_later":
        return _apply_shift_schedule_later_intent(text, slots)
    if intent == "shift_schedule_earlier":
        return _apply_shift_schedule_earlier_intent(text, slots)
    if intent == "delete_schedule":
        return _apply_delete_schedule_intent(text, slots)
    if intent == "replace_media_in_task":
        return _apply_replace_media_in_task_intent(text, slots)
    if intent == "query_terminal":
        return _apply_query_terminal_intent(text, slots)
    if intent == "enable_terminal":
        return _apply_enable_terminal_intent(text, slots)
    if intent == "disable_terminal":
        return _apply_disable_terminal_intent(text, slots)
    if intent == "sync_terminal_time":
        return _apply_sync_terminal_time_intent(text, slots)
    if intent == "check_terminal":
        return _apply_check_terminal_intent(text, slots)
    if intent == "create_zone":
        return _apply_create_zone_intent(text, slots)
    if intent == "delete_zone":
        return _apply_delete_zone_intent(text, slots)
    if intent == "add_terminal_to_zone":
        return _apply_add_terminal_to_zone_intent(text, slots)
    if intent == "remove_terminal_from_zone":
        return _apply_remove_terminal_from_zone_intent(text, slots)
    if intent == "add_terminal_to_task":
        return _apply_add_terminal_to_task_intent(text, slots)
    if intent == "remove_terminal_from_task":
        return _apply_remove_terminal_from_task_intent(text, slots)
    if intent == "query_task":
        return _apply_query_task_intent(text, slots)
    if intent == "adjust_volume":
        return _apply_adjust_volume_intent(text, slots)
    return None


def _apply_action(text: str, result: dict) -> Optional[Tuple[str, Dict[str, Any], List[dict]]]:
    pending_reply = _handle_pending_action(text)
    if pending_reply:
        return pending_reply

    intent = _normalize_intent_label(result.get("intent", ""))
    slots = result.get("slots") or {}

    if intent in PHASE1_INTENTS:
        return _apply_phase1_intent(intent, text, slots)

    legacy_intents = {
        "set_task",
        "task_cancel",
        "task_migrate",
        "add_scope",
        "play_now",
        "terminal_pause",
        "terminal_resume",
        "volume_adjust",
    }
    if intent in legacy_intents:
        return (
            f"Intent `{intent}` is deprecated and has been removed. Use the new intent set.",
            {"missing_slots": []},
            [],
        )

    if result.get("status") != "success":
        return None

    return None

class InferRequest(BaseModel):
    text: str


class InferResponse(BaseModel):
    intent: str
    confidence: float
    slots: dict
    missing_slots: List[str] = []
    raw_entities: dict
    tokens: List[str]
    tags: List[int]
    output_speech: Optional[str] = None
    message: Optional[str] = None


def compute_missing(intent: str, slots: dict) -> List[str]:
    required = REQUIRED_SLOTS.get(intent, [])
    return [slot for slot in required if slot not in slots or not slots[slot]]


@app.post("/infer", response_model=InferResponse)
def infer_api(payload: InferRequest) -> InferResponse:
    result = ENGINE.infer(payload.text)
    missing = result.get("missing_slots") or []
    output_speech = result.get("output_speech")
    return InferResponse(
        intent=result.get("intent", ""),
        confidence=float(result.get("intent_confidence", 0.0)),
        slots=result.get("slots", {}),
        missing_slots=missing,
        raw_entities=result.get("entities", {}),
        tokens=result.get("tokens", []),
        tags=result.get("tag_ids", []),
        output_speech=output_speech,
        message=output_speech,
    )


class ChatResponse(BaseModel):
    reply: str
    output_speech: Optional[str] = None
    intent: str
    confidence: float
    slots: dict
    missing_slots: List[str]
    raw_entities: dict
    tokens: List[str]
    tags: List[int]
    action_log: Optional[List[dict]] = None


class TaskStateRequest(BaseModel):
    task_ids: List[str] = []
    status: Optional[str] = None
    state: Optional[int] = None
    kind: Optional[str] = "broadcast"


class TestPhase1IntentRequest(BaseModel):
    """用于直接测试Phase1意图的请求模型（跳过NLU）"""
    intent: str
    text: str = ""
    slots: Dict[str, Any] = {}


class TestPhase1IntentResponse(BaseModel):
    """测试Phase1意图的响应模型"""
    success: bool
    reply: str
    missing_slots: List[str] = []
    action_logs: List[dict] = []
    error: Optional[str] = None


class DebugApplyActionRequest(BaseModel):
    text: str = ""
    intent: str = ""
    slots: Dict[str, Any] = {}
    status: str = "success"
    intent_confidence: float = 1.0
    entities: Dict[str, Any] = {}
    missing_slots: List[str] = []
    clear_pending: bool = False
    pending_only: bool = False


class DebugApplyActionResponse(BaseModel):
    reply: str
    intent: str
    normalized_intent: str
    confidence: float
    slots: dict
    missing_slots: List[str]
    action_log: List[dict] = []
    pending_action: Optional[dict] = None
    applied: bool = False


def build_reply(intent: str, missing: List[str], slots: dict) -> str:
    if missing:
        missing_str = "、".join(missing)
        return f"我需要补充这些信息：{missing_str}。请告诉我。"
    if intent == "SET_SCHEDULE":
        return f"好的，已记录排程请求：{slots}"
    if intent == "DELETE_TASK":
        return "好的，已收到删除任务的请求。"
    if intent == "INSTANT_PLAY":
        return "好的，准备立即播放。"
    if intent == "VOL_ADJUST":
        val = slots.get("value")
        return f"好的，音量调整到 {val}。" if val else "已收到音量调整指令。"
    if intent == "OTHERS":
        return OTHERS_MESSAGE
    return "好的，我已经理解了。"

@app.post("/assistant/chat", response_model=ChatResponse)
async def chat_api(request: Request) -> ChatResponse:
    # --- 1. 接收请求 ---
    LOGGER.debug("=" * 60)
    LOGGER.debug("CHAT API 收到POST请求")
    body = await request.body()
    
    # 重置body
    async def receive():
        return {"type": "http.request", "body": body}
    request._receive = receive
    
    text = await _extract_text_from_request(request)
    if not text:
        raise HTTPException(status_code=400, detail="Missing text in request body.")
    
    LOGGER.debug("前端发来了: [%s]", text)

    # --- 2. NLU 识别 ---
    result = ENGINE.infer(text)
    LOGGER.debug("NLU原始结果 Intent: %s, Slots: %s", result.get('intent'), result.get('slots'))

    # --- 3. 执行动作 ---
    missing = result.get("missing_slots") or []
    output_speech = result.get("output_speech")
    reply = output_speech or ""
    action_log: List[dict] = []
    
    action_reply = _apply_action(text, result)
    if action_reply:
        reply, overrides, action_log = action_reply
        output_speech = reply
        if overrides:
            if "intent" in overrides: result["intent"] = overrides["intent"]
            if "slots" in overrides: result["slots"] = overrides["slots"]
            if "missing_slots" in overrides: missing = overrides["missing_slots"]
    
    LOGGER.debug("交互结束 回复内容: %s", reply)
    LOGGER.debug("=" * 60)

    return ChatResponse(
        reply=reply,
        output_speech=output_speech,
        intent=result.get("intent", ""),
        confidence=float(result.get("intent_confidence", 0.0)),
        slots=result.get("slots", {}),
        missing_slots=missing,
        raw_entities=result.get("entities", {}),
        tokens=result.get("tokens", []),
        tags=result.get("tag_ids", []),
        action_log=action_log,
    )


@app.post("/debug/test_phase1_intent", response_model=TestPhase1IntentResponse)
def debug_test_phase1_intent(payload: TestPhase1IntentRequest) -> TestPhase1IntentResponse:
    """
    【测试接口】直接测试Phase1意图处理（跳过NLU模型）
    
    用途：在NLU模型尚未完成时，快速测试各个Phase1意图的业务逻辑
    
    请求示例：
    {
        "intent": "adjust_volume",
        "text": "音量增加",
        "slots": {
            "volume": "增加"
        }
    }
    
    响应示例：
    {
        "success": true,
        "reply": "已向所有终端下发音量增加 10% 的指令。",
        "missing_slots": [],
        "action_logs": [{...}]
    }
    """
    intent = str(payload.intent or "").strip().lower()
    text = str(payload.text or "").strip()
    slots = payload.slots if isinstance(payload.slots, dict) else {}
    
    # 验证意图是否在PHASE1_INTENTS中
    if intent not in PHASE1_INTENTS:
        available_intents = sorted(list(PHASE1_INTENTS))
        return TestPhase1IntentResponse(
            success=False,
            reply="",
            error=f"意图 '{intent}' 不在 PHASE1_INTENTS 中。可用意图：{', '.join(available_intents)}",
        )
    
    # 如果text为空，使用intent作为text
    if not text:
        text = intent
    
    try:
        result = _apply_phase1_intent(intent, text, slots)
        if result:
            reply, missing_slots_dict, action_logs = result
            missing_slots = missing_slots_dict.get("missing_slots", []) if isinstance(missing_slots_dict, dict) else []
            return TestPhase1IntentResponse(
                success=True,
                reply=reply,
                missing_slots=missing_slots,
                action_logs=action_logs if isinstance(action_logs, list) else [],
            )
        else:
            return TestPhase1IntentResponse(
                success=False,
                reply="",
                error="意图处理返回None（可能未实现或无法匹配槽位）",
            )
    except HTTPException as exc:
        return TestPhase1IntentResponse(
            success=False,
            reply="",
            error=f"HTTP异常: {exc.detail}",
        )
    except Exception as exc:
        return TestPhase1IntentResponse(
            success=False,
            reply="",
            error=f"处理异常: {str(exc)}",
        )


@app.post("/debug/apply_action", response_model=DebugApplyActionResponse)
def debug_apply_action(payload: DebugApplyActionRequest) -> DebugApplyActionResponse:
    if payload.clear_pending:
        _clear_pending_action()

    text = str(payload.text or "").strip()
    intent = str(payload.intent or "").strip()
    slots = payload.slots if isinstance(payload.slots, dict) else {}
    confidence = float(payload.intent_confidence or 0.0)
    missing = list(payload.missing_slots or [])
    action_log: List[dict] = []
    applied = False

    if payload.pending_only or not intent:
        if not text:
            raise HTTPException(status_code=400, detail="text is required when pending_only=true or intent is empty.")
        action_reply = _handle_pending_action(text)
        if not action_reply:
            raise HTTPException(status_code=400, detail="No pending action to continue.")
        reply, overrides, action_log = action_reply
        if overrides and "missing_slots" in overrides:
            missing = list(overrides.get("missing_slots") or [])
        normalized_intent = _normalize_intent_label(intent) if intent else ""
        return DebugApplyActionResponse(
            reply=reply,
            intent=intent,
            normalized_intent=normalized_intent,
            confidence=confidence,
            slots=slots,
            missing_slots=missing,
            action_log=action_log,
            pending_action=_clone_payload(PENDING_ACTION) if isinstance(PENDING_ACTION, dict) else None,
            applied=True,
        )

    if not text:
        text = intent

    result = {
        "intent": intent,
        "intent_confidence": confidence,
        "slots": slots,
        "status": payload.status or "success",
        "entities": payload.entities or {},
        "missing_slots": missing,
        "tokens": [],
        "tag_ids": [],
    }

    action_reply = _apply_action(text, result)
    if action_reply:
        reply, overrides, action_log = action_reply
        applied = True
        if overrides:
            if "intent" in overrides:
                result["intent"] = overrides["intent"]
            if "slots" in overrides:
                result["slots"] = overrides["slots"]
            if "missing_slots" in overrides:
                missing = list(overrides["missing_slots"] or [])
    else:
        missing = result.get("missing_slots") or compute_missing(result.get("intent", ""), result.get("slots", {}))
        reply = build_reply(result.get("intent", ""), missing, result.get("slots", {}))

    final_intent = str(result.get("intent", ""))
    final_slots = result.get("slots", {})
    return DebugApplyActionResponse(
        reply=reply,
        intent=final_intent,
        normalized_intent=_normalize_intent_label(final_intent),
        confidence=float(result.get("intent_confidence", confidence)),
        slots=final_slots if isinstance(final_slots, dict) else {},
        missing_slots=list(missing or []),
        action_log=action_log,
        pending_action=_clone_payload(PENDING_ACTION) if isinstance(PENDING_ACTION, dict) else None,
        applied=applied,
    )


def _add_item(path: Path, id_key: str, item: dict) -> dict:
    if not isinstance(item, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    payload, items = _read_data_container(path)
    new_id = item.get(id_key) or _next_id(items, id_key)
    if any(str(i.get(id_key)) == str(new_id) for i in items if isinstance(i, dict)):
        raise HTTPException(status_code=409, detail=f"{id_key} already exists")
    item[id_key] = new_id
    items.append(item)
    payload["data"] = items
    _write_json(path, payload)
    return {"id": new_id, "count": len(items)}


def _update_item(path: Path, id_key: str, item_id: str, patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    payload, items = _read_data_container(path)
    idx, existing = _find_item(items, id_key, item_id)
    merged = {**existing, **patch}
    merged[id_key] = existing.get(id_key, item_id)
    items[idx] = merged
    payload["data"] = items
    _write_json(path, payload)
    return merged


def _delete_item(path: Path, id_key: str, item_id: str) -> dict:
    payload, items = _read_data_container(path)
    idx, existing = _find_item(items, id_key, item_id)
    items.pop(idx)
    payload["data"] = items
    _write_json(path, payload)
    return {"deleted": existing, "count": len(items)}

def _normalize_setvolume_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    def pick(keys: Tuple[str, ...]) -> str:
        for key in keys:
            if key in payload and payload[key] not in (None, ""):
                return str(payload[key])
        return ""
    device_id = pick(("DEVICE_ID", "device_id", "deviceId", "id"))
    if not device_id:
        raise HTTPException(status_code=400, detail="DEVICE_ID is required")
    volume = pick(("VOLUME", "volume"))
    if volume == "":
        raise HTTPException(status_code=400, detail="VOLUME is required")
    device_ip = pick(("DEVICE_IP", "device_ip", "deviceIp", "ip"))
    return {
        "DEVICE_ID": device_id,
        "DEVICE_IP": device_ip or "",
        "VOLUME": str(volume),
    }

def _terminal_map_from_items(items: list) -> dict:
    mapping: Dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        terminal_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        if terminal_id is None:
            continue
        terminal_id_str = str(terminal_id)
        name = item.get("name")
        ip = item.get("ip")
        if name:
            name_str = str(name)
            mapping[name_str] = terminal_id_str
            compact = _compact_text(name_str)
            if compact:
                mapping[compact] = terminal_id_str
        if ip:
            ip_str = str(ip)
            mapping[ip_str] = terminal_id_str
            compact = _compact_text(ip_str)
            if compact:
                mapping[compact] = terminal_id_str
    return mapping

def _terminal_name_by_id(terminal_id: str) -> str:
    if not terminal_id:
        return ""
    try:
        lookup = _remote_terminal_lookup() if _remote_enabled() else {}
    except HTTPException:
        lookup = {}
    entry = lookup.get(str(terminal_id)) if isinstance(lookup, dict) else None
    if isinstance(entry, dict) and entry.get("name"):
        return str(entry.get("name"))
    items = _store_terminalinfo_items()
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id") or item.get("terminalid") or item.get("terminal_id")
        if item_id is not None and str(item_id) == str(terminal_id):
            name = item.get("name") or item.get("ip")
            if name:
                return str(name)
    return ""

def _task_matches_terminal(task: dict, terminal_id: str, terminal_name: str, terminal_map: dict) -> bool:
    if not isinstance(task, dict):
        return False
    terminal_id_str = str(terminal_id) if terminal_id else ""
    if terminal_id_str:
        for key in ("liveterminalid", "terminalid", "terminal_id"):
            value = task.get(key)
            if value is not None and str(value) == terminal_id_str:
                return True
    if terminal_name:
        for key in ("liveterminalname", "terminalname", "terminal_name"):
            value = task.get(key)
            if value and str(value) == terminal_name:
                return True
    location = task.get("location")
    if isinstance(location, list):
        def matches_value(value: object) -> bool:
            if value is None:
                return False
            value_str = str(value)
            if terminal_name and value_str == terminal_name:
                return True
            if terminal_id_str and value_str == terminal_id_str:
                return True
            if terminal_map:
                mapped = terminal_map.get(value_str)
                if mapped is None:
                    compact = _compact_text(value_str)
                    if compact:
                        mapped = terminal_map.get(compact)
                if mapped is not None and terminal_id_str and str(mapped) == terminal_id_str:
                    return True
            return False
        for entry in location:
            if isinstance(entry, list):
                for value in entry:
                    if matches_value(value):
                        return True
            else:
                if matches_value(entry):
                    return True
    return False

def _persist_volume_for_terminal(terminal_id: str, volume: int) -> int:
    try:
        payload = _clone_payload(_load_schedules_payload())
    except HTTPException:
        return 0
    if not isinstance(payload, dict):
        return 0
    terminal_name = _terminal_name_by_id(terminal_id)
    try:
        terminal_map = _remote_terminal_map() if _remote_enabled() else _terminal_map_from_items(_store_terminalinfo_items())
    except HTTPException:
        terminal_map = _terminal_map_from_items(_store_terminalinfo_items())
    updated = 0
    updated_task_ids: List[str] = []

    def apply_task(task: dict) -> None:
        nonlocal updated
        if not isinstance(task, dict):
            return
        if not _task_matches_terminal(task, terminal_id, terminal_name, terminal_map):
            return
        task["volume"] = volume
        updated += 1
        task_id = _task_id(task)
        if task_id:
            updated_task_ids.append(str(task_id))

    for key in ("broadcasts", "livecasts"):
        items = payload.get(key)
        if isinstance(items, list):
            for task in items:
                apply_task(task)
    schedules = payload.get("schedules")
    if isinstance(schedules, list):
        for schedule in schedules:
            tasks = schedule.get("tasks") if isinstance(schedule, dict) else None
            if isinstance(tasks, list):
                for task in tasks:
                    apply_task(task)
    if updated <= 0:
        return 0
    payload = _touch_generated_at(payload)
    _store_set("broadcast_schedules", payload)
    _write_cache_json(SCHEDULES_PATH, payload)
    _write_engine_schedules(payload)
    all_task_payload = _build_all_task_payload(payload)
    _store_set("all_task", all_task_payload)
    _write_cache_json(ALL_TASK_PATH, all_task_payload)
    _write_engine_all_task(all_task_payload)
    if _remote_enabled():
        unique_ids = _unique_list([task_id for task_id in updated_task_ids if _is_numeric_id(task_id)])
        for task_id in unique_ids:
            try:
                _remote_set_task_volume(task_id, volume)
            except HTTPException:
                continue
    return updated


@app.get("/data/all_audio")
def get_all_audio():
    status_code = 503 if _remote_enabled() else 404
    return _store_require("all_audio", "all_audio", status_code)


@app.get("/data/all_loc")
def get_all_loc():
    status_code = 503 if _remote_enabled() else 404
    return _store_require("all_loc", "all_loc", status_code)

@app.get("/terminal/terminalinfo")
def get_terminalinfo(force: bool = False):
    if not _remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    return _remote_terminalinfo_payload(force=force)

@app.get("/terminal/terzone")
def get_terminal_zones():
    if not _remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    return _remote_request("GET", "/terminal/terzone")

@app.get("/terminal/zoneterminal/{zone_id}")
@app.get("/terminal/terzoneterminal/{zone_id}")
def get_terminals_by_zone(zone_id: str):
    if not _remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    zone_value = urllib.parse.quote(str(zone_id), safe="")
    return _remote_request("GET", f"/terminal/zoneterminal/{zone_value}")

@app.post("/setvolume")
def set_volume(payload: dict = Body(...)):
    if not _remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    body = _normalize_setvolume_payload(payload)
    resp = _remote_request(
        "POST",
        "/setvolume",
        json_body=None if REMOTE_POST_AS_FORM else body,
        form_body=body if REMOTE_POST_AS_FORM else None,
    )
    volume_value = _coerce_int(body.get("VOLUME"), 0)
    volume_value = max(0, min(100, volume_value))
    _persist_volume_for_terminal(body.get("DEVICE_ID") or "", volume_value)
    return resp


@app.get("/data/all_task")
def get_all_task():
    return _store_require("all_task", "all_task", 404)
@app.put("/data/all_task")
def put_all_task(payload: dict = Body(...), scope: str = Query("all")):
    # 1. 标准化输入
    payload = _normalize_all_task_payload(payload)
    incoming = payload.get("data") or []
    scope_key = str(scope or "all").lower()
    broadcast_type = _coerce_int(REMOTE_BROADCAST_TASK_TYPE, 2)
    livecast_type = _coerce_int(REMOTE_LIVECAST_TASK_TYPE, 3)

    # 2. 智能刷新 Media 查找表 (保持不变)
    try:
        media_lookup = _remote_media_lookup() if _remote_enabled() else _store_media_lookup()
    except HTTPException:
        media_lookup = _store_media_lookup()

    # (中间的刷新逻辑省略，保持不变...)

    # 3. 数据清洗与【核心修复：双字段补全 + 脏数据清洗】
    for item in incoming:
        if not isinstance(item, dict): continue
        
        # --- 修复 1：确保名字存在 ---
        real_name = item.get("taskname") or item.get("name") or item.get("medianame") or item.get("audio")
        if real_name:
            real_name_str = str(real_name)
            if not item.get("taskname"): item["taskname"] = real_name_str
            if not item.get("name"): item["name"] = real_name_str
            if not item.get("medianame"): item["medianame"] = real_name_str

        # --- 修复 2：处理 ID 为 0 的情况（防止引擎崩溃）---
        # 如果终端ID是0，AI引擎可能会崩溃。尝试将其设为 None 或一个默认安全值（如1）
        # 或者仅仅是确保它是 int 类型
        term_id = item.get("liveterminalid")
        if term_id is not None:
             # 很多引擎不喜欢字符串类型的 "0"，确保是 int
             item["liveterminalid"] = _coerce_int(term_id, 0)
        
        # ID 匹配逻辑 (保持不变)
        medianame = item.get("medianame")
        if medianame is None or str(medianame).strip().lower() == "string":
            media_id = item.get("mediaid")
            if media_id is not None:
                resolved = media_lookup.get(str(media_id))
                if resolved:
                    item["medianame"] = str(resolved)

    # 4. 根据 Scope 筛选合并 (保持不变)
    def task_type(item: dict) -> int:
        return _coerce_int(item.get("tasktype"), 0)

    def filter_type(items: list, type_value: int) -> list:
        return [item for item in items if isinstance(item, dict) and task_type(item) == type_value]

    existing_payload = _store_get("all_task")
    existing_items = []
    if isinstance(existing_payload, dict) and isinstance(existing_payload.get("data"), list):
        existing_items = [item for item in existing_payload["data"] if isinstance(item, dict)]

    if scope_key in {"broadcasts", "broadcast", "2"}:
        for item in incoming: item["tasktype"] = broadcast_type
        broadcast_items = incoming
        livecast_items = filter_type(existing_items, livecast_type)
    elif scope_key in {"livecasts", "livecast", "live", "3"}:
        for item in incoming: item["tasktype"] = livecast_type
        livecast_items = incoming
        broadcast_items = filter_type(existing_items, broadcast_type)
    else:
        broadcast_items = filter_type(incoming, broadcast_type)
        livecast_items = filter_type(incoming, livecast_type)

    merged = broadcast_items + livecast_items
    
    # 5. 保存文件
    stored = {"data": merged}

    if _remote_enabled():
        if scope_key in {"all", "broadcasts", "broadcast", "2"}:
            _sync_remote_taskinfo("broadcast", REMOTE_BROADCAST_TASK_TYPE, broadcast_items)
        if scope_key in {"all", "livecasts", "livecast", "live", "3"}:
            _sync_remote_taskinfo("livecast", REMOTE_LIVECAST_TASK_TYPE, livecast_items)

    _store_set("all_task", stored)
    _write_cache_json(ALL_TASK_PATH, stored)
    _write_engine_all_task(stored)

    schedules_payload = _store_get("broadcast_schedules")
    if isinstance(schedules_payload, dict):
        if scope_key in {"all", "broadcasts", "broadcast", "2"}:
            schedules_payload["broadcasts"] = broadcast_items
        if scope_key in {"all", "livecasts", "livecast", "live", "3"}:
            schedules_payload["livecasts"] = livecast_items
        schedules_payload = _touch_generated_at(schedules_payload)
        _store_set("broadcast_schedules", schedules_payload)
        _write_cache_json(SCHEDULES_PATH, schedules_payload)
        _write_engine_schedules(schedules_payload)

    # 6. 热重载AI引擎 - 数据已保存，引擎重载失败不应丢失数据
    engine_error = None
    try:
        LOGGER.info("Executing Engine Reload...")
        _reload_engine_assets()
        LOGGER.info("Engine Reload Successful.")
    except Exception as e:
        engine_error = str(e)
        LOGGER.error(f"AI引擎重载失败（任务数据已保存）。错误详情: {e}")

    result = {"status": "ok", "count": len(merged)}
    if engine_error:
        result["status"] = "partial"
        result["warning"] = f"数据已保存，但AI引擎重载失败: {engine_error}"
    return result

@app.get("/data/broadcast_schedules")
def get_broadcast_schedules(light: bool = False):
    if light:
        return _load_schedules_summary_payload()
    return _load_schedules_payload()

@app.get("/data/broadcast_schedules/broadcasts")
def get_broadcasts():
    payload = _clone_payload(_load_schedules_payload())
    raw_list = payload.get("broadcasts", []) if isinstance(payload.get("broadcasts"), list) else []
    
    # === 关键修改：在返回前加一层翻译 ===
    broadcasts = [_normalize_view_task(t) for t in raw_list]
    
    return {"broadcasts": broadcasts, "generated_at": _now_str()}



@app.get("/data/broadcast_schedules/livecasts")
def get_livecasts():
    payload = _clone_payload(_load_schedules_payload())
    raw_list = payload.get("livecasts", []) if isinstance(payload.get("livecasts"), list) else []
    
    # === 关键修改：在返回前加一层翻译 ===
    livecasts = [_normalize_view_task(t) for t in raw_list]
    
    return {"livecasts": livecasts, "generated_at": _now_str()}

@app.post("/data/task_state")
def set_task_state(request: TaskStateRequest):
    if not _remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    task_ids = [str(task_id) for task_id in (request.task_ids or []) if task_id not in (None, "")]
    if not task_ids:
        raise HTTPException(status_code=400, detail="task_ids is required.")
    state_value = request.state
    if state_value is None:
        if not request.status:
            raise HTTPException(status_code=400, detail="state or status is required.")
        state_value = _task_state_from_label(request.status)
    state_value = _coerce_int(state_value, -1)
    if state_value not in {0, 1, 2, 3}:
        raise HTTPException(status_code=400, detail="Unsupported task state.")
    display_status = _task_display_status(state_value, request.status)
    kind = str(request.kind or "broadcast").lower()
    if kind in {"broadcast", "broadcasts", "2"}:
        key = "broadcasts"
    elif kind in {"livecast", "livecasts", "live", "3"}:
        key = "livecasts"
    else:
        raise HTTPException(status_code=400, detail="Unsupported kind.")
    payload = _clone_payload(_load_schedules_payload())
    items = payload.get(key, []) if isinstance(payload, dict) else []
    updated_ids: List[str] = []
    skipped_ids: List[str] = []
    request_set = set(task_ids)
    for item in items:
        if not isinstance(item, dict):
            continue
        task_id = _task_id(item)
        if not task_id or task_id not in request_set:
            continue
        try:
            _remote_set_task_state(task_id, state_value)
        except HTTPException:
            skipped_ids.append(task_id)
            continue
        item["status"] = display_status
        item["taskstate"] = state_value
        updated_ids.append(task_id)
    if updated_ids:
        _touch_generated_at(payload)
        _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
    missing_ids = [task_id for task_id in task_ids if task_id not in updated_ids and task_id not in skipped_ids]
    return {
        "status": "ok",
        "updated": len(updated_ids),
        "updated_ids": updated_ids,
        "skipped_ids": skipped_ids,
        "missing_ids": missing_ids,
        "state": state_value,
        "display_status": display_status,
    }


@app.get("/data/task_overrides")
def get_task_overrides():
    return _load_overrides_payload()


@app.put("/data/broadcast_schedules")
def put_broadcast_schedules(payload: dict = Body(...)):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    existing = _load_schedules_payload()
    sync_schedules = "schedules" in payload
    sync_broadcasts = "broadcasts" in payload
    sync_livecasts = "livecasts" in payload
    if not sync_schedules:
        payload["schedules"] = existing.get("schedules", [])
    if not sync_broadcasts:
        payload["broadcasts"] = existing.get("broadcasts", [])
    if not sync_livecasts:
        payload["livecasts"] = existing.get("livecasts", [])
    payload = _touch_generated_at(payload)
    _save_schedules_payload(
        payload,
        sync_schedules=sync_schedules,
        sync_broadcasts=sync_broadcasts,
        sync_livecasts=sync_livecasts,
    )
    return {"status": "ok"}


@app.post("/data/broadcast_schedules/schedules")
def add_schedule(schedule: dict = Body(...)):
    if not isinstance(schedule, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    payload = _clone_payload(_load_schedules_payload())
    schedules = payload.get("schedules")
    if not isinstance(schedules, list):
        schedules = []
    name = schedule.get("schedule_name") or schedule.get("name")
    if not name:
        raise HTTPException(status_code=400, detail="schedule_name is required")
    if any(isinstance(s, dict) and s.get("schedule_name") == name for s in schedules):
        raise HTTPException(status_code=409, detail="schedule already exists")
    schedule["schedule_name"] = name
    schedules.append(schedule)
    payload["schedules"] = schedules
    payload = _touch_generated_at(payload)
    _save_schedules_payload(payload)
    return {"schedule_name": name, "count": len(schedules)}


@app.get("/data/broadcast_schedules/schedules/{schedule_name}/tasks")
def get_schedule_tasks(schedule_name: str):
    if not schedule_name:
        raise HTTPException(status_code=400, detail="schedule_name is required")
    payload = _clone_payload(_load_schedules_payload())
    schedule = _find_schedule(payload, schedule_name)
    if not schedule:
        raise HTTPException(status_code=404, detail="schedule not found")
    tasks = schedule.get("tasks") if isinstance(schedule.get("tasks"), list) else []
    return {"schedule_name": schedule_name, "tasks": tasks}


@app.put("/data/broadcast_schedules/schedules/{schedule_name}")
def update_schedule(schedule_name: str, schedule: dict = Body(...)):
    if not isinstance(schedule, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    payload = _clone_payload(_load_schedules_payload())
    schedules = payload.get("schedules")
    if not isinstance(schedules, list):
        schedules = []
    updated = None
    for idx, item in enumerate(schedules):
        if isinstance(item, dict) and item.get("schedule_name") == schedule_name:
            schedule["schedule_name"] = schedule_name
            schedules[idx] = schedule
            updated = schedule
            break
    if updated is None:
        raise HTTPException(status_code=404, detail="schedule not found")
    payload["schedules"] = schedules
    payload = _touch_generated_at(payload)
    _save_schedules_payload(payload)
    return updated


@app.delete("/data/broadcast_schedules/schedules/{schedule_name}")
def delete_schedule(schedule_name: str):
    payload = _clone_payload(_load_schedules_payload())
    schedules = payload.get("schedules")
    if not isinstance(schedules, list):
        schedules = []
    idx = None
    for i, item in enumerate(schedules):
        if isinstance(item, dict) and item.get("schedule_name") == schedule_name:
            idx = i
            break
    if idx is None:
        raise HTTPException(status_code=404, detail="schedule not found")
    removed = schedules.pop(idx)
    payload["schedules"] = schedules
    payload = _touch_generated_at(payload)
    _save_schedules_payload(payload)
    return {"deleted": removed, "count": len(schedules)}


@app.post("/admin/reload")
def reload_assets():
    if _remote_enabled():
        _sync_remote_data(force=True)
    _reload_engine_assets()
    return {"status": "ok"}


@app.post("/admin/sync_data")
def sync_data():
    if not _remote_enabled():
        raise HTTPException(status_code=400, detail="Remote base URL is not configured.")
    results = _sync_remote_data(force=True)
    if any(results.values()):
        _reload_engine_assets()
    status = "ok" if results and all(results.values()) else "partial"
    return {"status": status, "synced": results}
@app.get("/debug/diagnose")
def debug_diagnose():
    """
    终极诊断：全链路检查文件路径、内容读取、以及 AI 索引状态
    """
    import os
    
    # 1. 检查路径解析情况
    # 获取 main.py 中定义的全局变量
    target_path = ALL_TASK_PATH 
    abs_path = target_path.resolve() if isinstance(target_path, Path) else Path(str(target_path)).resolve()
    
    diagnosis = {
        "1_env_cwd": os.getcwd(),  # 当前运行目录
        "2_config_path_raw": str(target_path), # 代码里写的路径
        "3_config_path_abs": str(abs_path),    # 实际解析的绝对路径
        "4_file_exists": abs_path.exists(),    # 文件到底在不在？
    }

    # 2. 尝试读取文件内容
    file_content_preview = "N/A"
    parse_success = False
    item_count = 0
    names_found = []
    
    if abs_path.exists():
        try:
            content = abs_path.read_text(encoding="utf-8")
            file_content_preview = content[:200] + "..." # 只看前200个字符
            
            data = json.loads(content)
            items = data.get("data", []) if isinstance(data, dict) else data
            if isinstance(items, list):
                item_count = len(items)
                # 模拟 adaptation 的读取逻辑看看能不能读到名字
                for item in items[:5]: # 只检查前5个
                    # 优先找 taskname, 然后 name
                    found = item.get("taskname") or item.get("name") or item.get("medianame")
                    names_found.append(str(found))
            parse_success = True
        except Exception as e:
            parse_success = False
            file_content_preview = f"Error reading file: {str(e)}"

    diagnosis["5_read_test"] = {
        "success": parse_success,
        "item_count_on_disk": item_count,
        "names_extracted_test": names_found, # 看看这里有没有“蜡笔小新”
        "content_preview": file_content_preview
    }

    # 3. 检查 AI 引擎内存状态
    engine_index = getattr(ENGINE, "task_index", None)
    engine_names = []
    if isinstance(engine_index, dict):
        engine_names = list(engine_index.keys())
    elif hasattr(engine_index, "names"): # 兼容 adaptation 的 AssetIndex 对象
        engine_names = engine_index.names
        
    diagnosis["6_engine_memory"] = {
        "count_in_memory": len(engine_names),
        "has_labixiaoxin": "蜡笔小新" in engine_names,
        "sample_memory": engine_names[:10]
    }
    return diagnosis

@app.get("/debug/fix_brain")
def debug_fix_brain():
    """
    强制手术：把 AI 引擎的读取路径强行扭送到 backend/data 目录下，并立即重载
    """
    # 1. 获取正确的绝对路径
    correct_task_path = ALL_TASK_PATH.resolve() if isinstance(ALL_TASK_PATH, Path) else Path(str(ALL_TASK_PATH)).resolve()
    correct_media_path = ALL_AUDIO_PATH.resolve() if isinstance(ALL_AUDIO_PATH, Path) else Path(str(ALL_AUDIO_PATH)).resolve()
    correct_loc_path = ALL_LOC_PATH.resolve() if isinstance(ALL_LOC_PATH, Path) else Path(str(ALL_LOC_PATH)).resolve()

    LOGGER.info("强制 AI 读取路径: %s", correct_task_path)

    # 2. 强行调用 adaptation 加载（绕过 Engine Config）
    from src.adaptation import load_adaptation_assets
    
    # 这里的关键是：必须传入字符串路径，且必须是 backend/data 下的那个
    new_media, new_loc, new_task, new_zone = load_adaptation_assets(
        str(correct_media_path), 
        str(correct_loc_path), 
        str(correct_task_path), 
        str(correct_loc_path)
    )

    # 3. 强行替换 AI 内存
    ENGINE.media_index = new_media
    ENGINE.loc_index = new_loc
    ENGINE.task_index = new_task
    ENGINE.zone_index = new_zone
    
    # 4. 刷新调度（如果需要）
    _reload_engine_schedules()

    # 5. 验证结果
    engine_names = []
    if hasattr(ENGINE.task_index, "names"):
        engine_names = ENGINE.task_index.names
    elif isinstance(ENGINE.task_index, dict):
        engine_names = list(ENGINE.task_index.keys())

    return {
        "status": "success", 
        "message": "Brain Transplant Completed",
        "correct_path": str(correct_task_path),
        "memory_count_after_fix": len(engine_names),
        "has_labixiaoxin": "蜡笔小新" in engine_names,
        "current_memory": engine_names
    }


def _perform_import_from_template(source_template: str, target_name: str):
    # 1. 读取模板文件
    if not TEMPLATES_PATH.exists():
        return None, "错误：后台没有找到 templates.json 模板文件。"
    
    try:
        tpl_data = json.loads(TEMPLATES_PATH.read_text(encoding="utf-8"))
        tpl_list = tpl_data.get("schedules", [])
    except Exception as e:
        return None, f"模板文件损坏: {str(e)}"

    # 2. 寻找母本
    source_schedule = None
    for s in tpl_list:
        curr = s.get("schedule_name") or s.get("name")
        if curr == source_template:
            source_schedule = s
            break
    
    if not source_schedule:
        return None, f"系统里没找到【{source_template}】这个母本，无法复制。"

    # 3. 准备新名字
    payload = _clone_payload(_load_schedules_payload())
    current_schedules = payload.get("schedules", [])
    existing_names = {str(s.get("schedule_name")) for s in current_schedules}
    
    final_name = target_name
    counter = 1
    while final_name in existing_names:
        final_name = f"{target_name}({counter})"
        counter += 1

    # 4. 执行克隆
    new_schedule = _clone_payload(source_schedule)
    new_schedule["schedule_name"] = final_name 
    new_schedule["status"] = "启用"
    
    # 5. 遍历任务，进行关键修正！
    new_tasks = new_schedule.get("tasks", [])
    for task in new_tasks:
        # 改名
        task["sechename"] = final_name
        task["info"] = final_name
        
        task["weekdays"] = ["周一", "周二", "周三", "周四", "周五"]
        task["execmode"] = 31  # 1+2+4+8+16 = 31 (周一至周五)

    # 6. 保存
    current_schedules.append(new_schedule)
    payload["schedules"] = current_schedules
    _touch_generated_at(payload)
    _save_schedules_payload(payload, sync_schedules=False, sync_broadcasts=False, sync_livecasts=False)
    
    return final_name, len(new_tasks)
