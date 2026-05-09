from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib import request, error


def _http_request(
    method: str,
    url: str,
    body: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
    timeout: int = 20,
) -> Dict[str, Any]:
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    if body is not None:
        data = json.dumps(body).encode("utf-8")

    req = request.Request(url, data=data, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"raw": raw}
    except error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8")
        except Exception:
            raw = ""
        return {"error": f"HTTP {e.code}", "raw": raw}
    except Exception as e:
        return {"error": str(e)}


def _extract_token(resp: Dict[str, Any]) -> Optional[str]:
    if "token" in resp and isinstance(resp["token"], str):
        return resp["token"]
    data = resp.get("data")
    if isinstance(data, dict):
        for key in ("token", "access_token", "auth_token"):
            if isinstance(data.get(key), str):
                return data[key]
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            for key in ("token", "access_token", "auth_token"):
                if isinstance(item.get(key), str):
                    return item[key]
    if isinstance(data, str):
        return data
    return None


def _extract_names(items: Any, keys: Iterable[str]) -> List[str]:
    if not isinstance(items, list):
        return []
    names: List[str] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        for k in keys:
            v = it.get(k)
            if isinstance(v, str) and v.strip():
                names.append(v.strip())
                break
    return names


def _dedupe_keep_order(values: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for v in values:
        if v in seen:
            continue
        seen.add(v)
        out.append(v)
    return out


def fetch_all(
    base_url: str,
    username: str,
    password: str,
    timeout: int,
) -> Dict[str, Any]:
    base = base_url.rstrip("/")

    login = _http_request(
        "POST",
        f"{base}/authorizations",
        body={"username": username, "userpwd": password},
        timeout=timeout,
    )
    token = _extract_token(login)
    if not token:
        return {"error": "login_failed", "login_response": login}

    terminals = _http_request("GET", f"{base}/terminal/terminalinfo", token=token, timeout=timeout)
    zones = _http_request("GET", f"{base}/terminal/terzone", token=token, timeout=timeout)

    schemes = _http_request("GET", f"{base}/task/sechinfoall", token=token, timeout=timeout)
    if "error" in schemes:
        schemes = _http_request("GET", f"{base}/task/sechinfo", token=token, timeout=timeout)

    # Tasks: try common task type ids (1,2,3,5,10,17)
    task_types = [1, 2, 3, 5, 10, 17]
    tasks_by_type: Dict[str, Any] = {}
    for t in task_types:
        resp = _http_request("GET", f"{base}/task/taskinfo/{t}", token=token, timeout=timeout)
        tasks_by_type[str(t)] = resp

    media = _http_request("GET", f"{base}/terminal/mediainfo", token=token, timeout=timeout)
    media_folders = _http_request("GET", f"{base}/terminal/mediafolderinfo", token=token, timeout=timeout)

    terminal_names = _extract_names(terminals.get("data"), ["name"])
    zone_names = _extract_names(zones.get("data"), ["name", "zonename"])
    scheme_names = _extract_names(schemes.get("data"), ["sechename", "name"])

    task_names: List[str] = []
    for resp in tasks_by_type.values():
        task_names.extend(_extract_names(resp.get("data"), ["taskname", "name"]))
    task_names = _dedupe_keep_order(task_names)

    media_names = _extract_names(media.get("data"), ["name", "medianame"])
    folder_names = _extract_names(media_folders.get("data"), ["name", "foldername"])

    return {
        "meta": {"base_url": base_url},
        "terminals": {"names": _dedupe_keep_order(terminal_names), "raw": terminals},
        "zones": {"names": _dedupe_keep_order(zone_names), "raw": zones},
        "schemes": {"names": _dedupe_keep_order(scheme_names), "raw": schemes},
        "tasks": {"names": task_names, "by_type": tasks_by_type},
        "media": {
            "names": _dedupe_keep_order(media_names),
            "folders": _dedupe_keep_order(folder_names),
            "raw": media,
            "raw_folders": media_folders,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch terminal/zone/scheme/task/media lists.")
    parser.add_argument(
        "--base-url",
        default=os.getenv("API_BASE_URL", "http://117.40.88.155:99/api"),
        help="API base URL, e.g. http://host:port/api",
    )
    parser.add_argument(
        "--username",
        default=os.getenv("API_USERNAME", ""),
        help="API username (or set API_USERNAME)",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("API_PASSWORD", ""),
        help="API password (or set API_PASSWORD)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=20,
        help="HTTP timeout seconds",
    )
    parser.add_argument(
        "--out",
        default="data/entity_lists.json",
        help="Output JSON path",
    )
    args = parser.parse_args()

    if not args.username or not args.password:
        print("Missing username/password. Use --username/--password or set env vars.", file=sys.stderr)
        sys.exit(2)

    result = fetch_all(args.base_url, args.username, args.password, args.timeout)
    Path = os.path
    out_dir = Path.dirname(args.out)
    if out_dir and not Path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"Saved to {args.out}")


if __name__ == "__main__":
    main()