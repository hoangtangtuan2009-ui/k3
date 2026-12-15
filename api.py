import json
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import requests
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

BASE_URL = "https://vn168api.com/api/webapi"

ENDPOINTS = {
    "login": f"{BASE_URL}/Login",
    "user_info": f"{BASE_URL}/GetUserInfo",
    "k3_history": f"{BASE_URL}/GetK3NoaverageEmerdList",
    "k3_one_emerd": f"{BASE_URL}/GetK3OneEmerd",
    "game_k3_issue": f"{BASE_URL}/GetGameK3Issue",
}

LOGIN_PAYLOAD = {
    "username": "84964524772",
    "pwd": "Thanhnha123123",
    "phonetype": 0,
    "logintype": "mobile",
    "packId": "",
    "adId": "",
    "deviceId": "5db48ae7e47f98adc3a4845c9dc255bc",
    "fbc": "",
    "fbcId": "",
    "fbp": "",
    "language": 2,
    "pixelId": "",
    "random": "f7c165883b5c44f09a18d6de691781f3",
    "signature": "EEFAC988C8AA77B306780C20205358CB",
    "timestamp": 1797315672,
}

AUTH_TOKEN = ""

HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json;charset=UTF-8",
    "Origin": "https://d168vn.pro",
    "Referer": "https://d168vn.pro/",
    "ar-origin": "https://d168vn.pro",
    "X-App-Type": "PC",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
}

if AUTH_TOKEN.strip():
    HEADERS["Authorization"] = AUTH_TOKEN.strip()

BASE_PAYLOAD = {
    "language": 2,
    "pageNo": 1,
    "pageSize": 10,
    "random": "9be192e1a3c049c297c16a3175e7cc49",
    "signature": "B5646B0F7695BEC2E8B5DB88A01BACB6",
    "timestamp": 1797313199,
    "typeId": 9,
}

OVERRIDE_TIMESTAMP = False
POLL_INTERVAL = 3
LOGIN_COOLDOWN = 5
TYPE_ID = 9

# Bộ nhớ đệm lưu kết quả mới nhất để trả về qua API
STATE: dict[str, Any] = {
    "status": "initializing",
    "updated_at": None,
    "type_id": TYPE_ID,
    "latest": None,
    "history": [],
    "error": None,
}
STATE_LOCK = threading.Lock()


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def set_auth_header(raw_token: str, token_header: str = "Bearer ") -> None:
    token = (raw_token or "").strip()
    if not token:
        return
    if token.lower().startswith("bearer "):
        HEADERS["Authorization"] = token
    else:
        prefix = (token_header or "Bearer ").strip()
        HEADERS["Authorization"] = f"{prefix} {token}".strip()


def extract_token_from_login_response(data) -> tuple[str | None, str]:
    if not isinstance(data, dict):
        return None, "Bearer "

    candidates = [data.get("data"), data]
    for container in candidates:
        if isinstance(container, dict):
            token_header = (
                container.get("tokenHeader")
                or container.get("token_header")
                or "Bearer "
            )
            for key in ("token", "accessToken", "access_token", "jwt", "Authorization"):
                val = container.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip(), token_header
    return None, "Bearer "


def perform_login(session: requests.Session, timeout: int = 10) -> bool:
    payload = LOGIN_PAYLOAD.copy()
    try:
        resp = session.post(ENDPOINTS["login"], json=payload, headers=HEADERS, timeout=timeout)
        try:
            parsed = resp.json()
        except ValueError:
            print(f"[{now_str()}] [Login] Phản hồi không phải JSON (HTTP {resp.status_code})")
            return False

        if not (200 <= resp.status_code < 300):
            print(f"[{now_str()}] [Login] HTTP {resp.status_code}: {parsed}")
            return False

        if isinstance(parsed, dict):
            code = parsed.get("code")
            if code not in (None, 0, 200, "0", "200"):
                msg = parsed.get("msg") or parsed.get("message") or ""
                print(f"[{now_str()}] [Login] Thất bại (code={code}): {msg}")
                return False

        token, token_header = extract_token_from_login_response(parsed)
        if token:
            set_auth_header(token, token_header)
            print(f"[{now_str()}] [Login] Làm mới Token thành công.")
            return True

        print(f"[{now_str()}] [Login] Không tìm thấy token trong response.")
        return False
    except requests.RequestException as exc:
        print(f"[{now_str()}] [Login] Lỗi kết nối: {exc}")
        return False


def parse_k3_dice(raw_value) -> dict[str, Any]:
    digits = [int(ch) for ch in str(raw_value) if ch.isdigit()]
    if len(digits) == 3:
        total = sum(digits)
        tx = "Tài" if total >= 11 else "Xỉu"
        cl = "Chẵn" if total % 2 == 0 else "Lẻ"
        return {
            "dice": digits,
            "sum": total,
            "tai_xiu": tx,
            "chan_le": cl,
            "formatted": f"{digits[0]} - {digits[1]} - {digits[2]} (Tổng: {total} | {tx} - {cl})",
        }
    return {
        "dice": [],
        "sum": None,
        "tai_xiu": None,
        "chan_le": None,
        "formatted": str(raw_value) if raw_value else "Chưa có kết quả",
    }


def extract_records(data) -> list[dict[str, Any]]:
    raw_list = []
    if isinstance(data, dict):
        if isinstance(data.get("data"), dict) and isinstance(data["data"].get("list"), list):
            raw_list = data["data"]["list"]
        elif isinstance(data.get("list"), list):
            raw_list = data["list"]
        elif isinstance(data.get("data"), dict):
            raw_list = [data["data"]]

    results = []
    for item in raw_list:
        issue = (
            item.get("issueNumber")
            or item.get("issue")
            or item.get("period")
            or ""
        )
        raw_res = (
            item.get("number")
            or item.get("premium")
            or item.get("result")
            or item.get("openCode")
            or ""
        )
        parsed = parse_k3_dice(raw_res)
        results.append({
            "issue": str(issue).strip(),
            "result_raw": str(raw_res).strip(),
            **parsed,
        })
    return results


def call_post(session: requests.Session, key: str, extra_payload: dict | None = None, timeout: int = 10) -> dict:
    url = ENDPOINTS[key]
    payload = BASE_PAYLOAD.copy()
    if OVERRIDE_TIMESTAMP:
        payload["timestamp"] = int(time.time())
    if extra_payload:
        payload.update(extra_payload)

    try:
        resp = session.post(url, json=payload, headers=HEADERS, timeout=timeout)
        raw_text = resp.text
        try:
            parsed = resp.json()
        except ValueError:
            parsed = raw_text

        return {
            "ok": 200 <= resp.status_code < 300,
            "status_code": resp.status_code,
            "data": parsed,
            "raw_preview": raw_text[:300].replace("\r", " ").replace("\n", " "),
        }
    except requests.RequestException as exc:
        return {
            "ok": False,
            "status_code": None,
            "data": None,
            "raw_preview": str(exc),
        }


def fetch_k3_history(session: requests.Session, type_id: int = TYPE_ID, page_size: int = 10) -> dict:
    res = call_post(session, "k3_history", {"typeId": type_id, "pageNo": 1, "pageSize": page_size})
    if not res["ok"]:
        return {
            "ok": False,
            "status_code": res["status_code"],
            "error": res["raw_preview"],
            "records": [],
        }

    if isinstance(res["data"], dict):
        api_code = res["data"].get("code")
        msg = res["data"].get("msg") or res["data"].get("message") or ""
        if api_code not in (None, 0, 200, "0", "200"):
            return {
                "ok": False,
                "status_code": res["status_code"],
                "error": f"API code={api_code} | {msg}".strip(),
                "records": [],
            }

    records = extract_records(res["data"])
    return {
        "ok": True,
        "status_code": res["status_code"],
        "error": None,
        "records": records,
    }


def background_worker() -> None:
    last_login_attempt = 0.0
    last_seen_key = None

    with requests.Session() as session:
        if not HEADERS.get("Authorization"):
            last_login_attempt = time.time()
            perform_login(session)

        while True:
            info = fetch_k3_history(session, type_id=TYPE_ID, page_size=10)
            ts = now_str()

            if not info["ok"]:
                if info["status_code"] == 401 and (time.time() - last_login_attempt >= LOGIN_COOLDOWN):
                    last_login_attempt = time.time()
                    if perform_login(session):
                        continue

                with STATE_LOCK:
                    STATE["status"] = "error"
                    STATE["updated_at"] = ts
                    STATE["error"] = f"HTTP {info['status_code']} | {info['error']}"
            else:
                records = info["records"]
                latest = records[0] if records else None
                with STATE_LOCK:
                    STATE["status"] = "ok"
                    STATE["updated_at"] = ts
                    STATE["latest"] = latest
                    STATE["history"] = records
                    STATE["error"] = None

                if latest and latest["issue"]:
                    current_key = f"{latest['issue']}::{latest['result_raw']}"
                    if current_key != last_seen_key:
                        last_seen_key = current_key
                        print(f"[{ts}] Phiên: {latest['issue']} | {latest['formatted']}")

            time.sleep(POLL_INTERVAL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    worker = threading.Thread(target=background_worker, daemon=True)
    worker.start()
    yield


app = FastAPI(title="K3 API Server", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def root():
    with STATE_LOCK:
        return dict(STATE)


@app.get("/api/k3/latest")
def get_latest():
    with STATE_LOCK:
        return {
            "status": STATE["status"],
            "updated_at": STATE["updated_at"],
            "data": STATE["latest"],
            "error": STATE["error"],
        }


@app.get("/api/k3/history")
def get_history():
    with STATE_LOCK:
        return {
            "status": STATE["status"],
            "updated_at": STATE["updated_at"],
            "count": len(STATE["history"]),
            "data": STATE["history"],
            "error": STATE["error"],
        }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)