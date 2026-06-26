import json
import os
import sys
from datetime import datetime, timezone
from urllib.parse import unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from stagewise_manager.storage import upsert_account  # noqa: E402


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def find_cookie(storage_state, name):
    for cookie in storage_state.get("cookies", []):
        if cookie.get("name") == name:
            return cookie.get("value") or ""
    return ""


def find_response(capture_dir, path_fragment):
    path = os.path.join(capture_dir, "responses.jsonl")
    if not os.path.exists(path):
        return None
    last_match = None
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            try:
                item = json.loads(line)
            except Exception:
                continue
            if path_fragment in item.get("url", "") and item.get("status") == 200:
                last_match = item
    return last_match


def body_json(response):
    if not response:
        return None
    body = response.get("body")
    if not body:
        return None
    try:
        return json.loads(body)
    except Exception:
        return None


def main():
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python scripts/import_capture.py captures/stagewise_YYYYMMDD_HHMMSS")

    capture_dir = os.path.abspath(sys.argv[1])
    storage_state = load_json(os.path.join(capture_dir, "storage_state.json"))
    session_cookie = find_cookie(storage_state, "__Secure-stagewise-auth.session_token")
    if not session_cookie:
        raise SystemExit("capture 中没有 __Secure-stagewise-auth.session_token")

    session_data = body_json(find_response(capture_dir, "/v1/auth/get-session")) or {}
    user = session_data.get("user") or {}
    session = session_data.get("session") or {}
    email = user.get("email")
    if not email:
        raise SystemExit("capture 中没有 session user email")

    usage = {
        "session": {"ok": True, "status_code": 200, "data": session_data},
        "plan": {
            "ok": True,
            "status_code": 200,
            "data": body_json(find_response(capture_dir, "/v1/billing/plan")),
        },
        "current": {
            "ok": True,
            "status_code": 200,
            "data": body_json(find_response(capture_dir, "/v1/usage/current")),
        },
        "history": {
            "ok": True,
            "status_code": 200,
            "data": body_json(find_response(capture_dir, "/v1/usage/history?days=30")),
        },
        "prices": {
            "ok": True,
            "status_code": 200,
            "data": body_json(find_response(capture_dir, "/v1/billing/prices")),
        },
    }

    account = upsert_account({
        "email": email,
        "auth_token": unquote(session_cookie),
        "session_cookie": unquote(session_cookie),
        "session_token": session.get("token") or unquote(session_cookie).split(".", 1)[0],
        "session": session_data,
        "last_usage": usage,
        "last_login_at": now_iso(),
        "last_usage_at": now_iso(),
        "source": os.path.basename(capture_dir),
        "last_error": "",
        "disabled": False,
    })
    print(f"imported {account['email']} from {capture_dir}")


if __name__ == "__main__":
    main()
