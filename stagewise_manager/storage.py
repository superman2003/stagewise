import json
import os
import uuid
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
ACCOUNTS_PATH = os.path.join(DATA_DIR, "accounts.json")
LOG_PATH = os.path.join(DATA_DIR, "events.log")
API_LOG_PATH = os.path.join(DATA_DIR, "api_events.log")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def read_accounts():
    ensure_data_dir()
    if not os.path.exists(ACCOUNTS_PATH):
        return []
    try:
        with open(ACCOUNTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def write_accounts(accounts):
    ensure_data_dir()
    tmp = f"{ACCOUNTS_PATH}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(accounts, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ACCOUNTS_PATH)


def upsert_account(account):
    accounts = read_accounts()
    email_key = str(account.get("email") or "").casefold()
    existing_index = next(
        (i for i, item in enumerate(accounts) if str(item.get("email") or "").casefold() == email_key),
        None,
    )
    if not account.get("id"):
        account["id"] = str(uuid.uuid4())
    if existing_index is None:
        account.setdefault("created_at", now_iso())
        accounts.append(account)
    else:
        merged = {**accounts[existing_index], **account}
        accounts[existing_index] = merged
    write_accounts(accounts)
    return account


def update_account(account_id, patch):
    accounts = read_accounts()
    for index, account in enumerate(accounts):
        if account.get("id") == account_id:
            accounts[index] = {**account, **patch, "updated_at": now_iso()}
            write_accounts(accounts)
            return accounts[index]
    return None


def delete_accounts(ids):
    id_set = set(ids or [])
    accounts = read_accounts()
    kept = [item for item in accounts if item.get("id") not in id_set]
    write_accounts(kept)
    return len(accounts) - len(kept)


def append_log(message):
    ensure_data_dir()
    line = json.dumps({"time": now_iso(), "message": message}, ensure_ascii=False)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _read_json_lines(path, limit=300):
    ensure_data_dir()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()[-int(limit):]
    except Exception:
        return []
    items = []
    for line in lines:
        try:
            items.append(json.loads(line))
        except Exception:
            continue
    return items


def read_logs(limit=300):
    return _read_json_lines(LOG_PATH, limit)


def append_api_log(event, max_entries=None):
    ensure_data_dir()
    item = {"time": now_iso(), **(event or {})}
    line = json.dumps(item, ensure_ascii=False)
    with open(API_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    try:
        limit = int(max_entries or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit > 0:
        try:
            with open(API_LOG_PATH, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > limit:
                with open(API_LOG_PATH, "w", encoding="utf-8") as f:
                    f.writelines(lines[-limit:])
        except Exception:
            pass


def read_api_logs(limit=200):
    return _read_json_lines(API_LOG_PATH, limit)


def _clear_file(path):
    ensure_data_dir()
    try:
        if os.path.exists(path):
            os.remove(path)
        return True
    except Exception:
        return False


def clear_logs():
    return _clear_file(LOG_PATH)


def clear_api_logs():
    return _clear_file(API_LOG_PATH)
