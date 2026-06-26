from flask import Flask, jsonify, render_template, request

from stagewise_manager.api_proxy import (
    claude_messages_response,
    configured_models,
    openai_chat_response,
    preflight_response,
    refresh_models_with_account,
    responses_response,
    test_account_hi,
)
from stagewise_manager.config import read_config, write_config
from stagewise_manager.jobs import (
    STATE,
    refresh_usage_for_account,
    start_register_task,
    start_usage_task,
    stop_current_task,
)
from stagewise_manager.storage import (
    clear_api_logs,
    clear_logs,
    delete_accounts,
    read_accounts,
    read_api_logs,
    read_logs,
    update_account,
)


app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html")


@app.get("/api/config")
def get_config():
    return jsonify({"ok": True, "config": read_config()})


@app.post("/api/config")
def save_config():
    body = request.get_json(force=True) or {}
    return jsonify({"ok": True, "config": write_config(body)})


@app.get("/api/accounts")
def list_accounts():
    return jsonify({"ok": True, "accounts": read_accounts()})


@app.delete("/api/accounts")
def remove_accounts():
    body = request.get_json(force=True) or {}
    deleted = delete_accounts(body.get("ids") or [])
    return jsonify({"ok": True, "deleted": deleted})


@app.post("/api/accounts/<account_id>/disabled")
def set_account_disabled(account_id):
    body = request.get_json(force=True) or {}
    account = update_account(account_id, {"disabled": bool(body.get("disabled"))})
    if not account:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    return jsonify({"ok": True, "account": account})


@app.post("/api/accounts/<account_id>/usage")
def refresh_one_usage(account_id):
    account = next((item for item in read_accounts() if item.get("id") == account_id), None)
    if not account:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    try:
        updated = refresh_usage_for_account(account)
        return jsonify({"ok": True, "account": updated})
    except Exception as exc:
        update_account(account_id, {"last_error": str(exc)})
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/accounts/<account_id>/test-hi")
def test_hi_api(account_id):
    return test_account_hi(account_id)


@app.post("/api/models/refresh")
def refresh_models_api():
    body = request.get_json(silent=True) or {}
    account_id = body.get("account_id")
    account = None
    if account_id:
        account = next((item for item in read_accounts() if item.get("id") == account_id), None)
        if not account:
            return jsonify({"ok": False, "error": "账号不存在"}), 404
    try:
        result = refresh_models_with_account(account)
        return jsonify({"ok": True, **result})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/register/start")
def register_start():
    body = request.get_json(force=True) or {}
    try:
        count = int(body.get("count") or 1)
        workers = int(body.get("workers") or 1)
        if count <= 0 or workers <= 0:
            raise ValueError()
        start_register_task(count, workers)
        return jsonify({"ok": True})
    except RuntimeError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    except Exception:
        return jsonify({"ok": False, "error": "count/workers 必须是正整数"}), 400


@app.post("/api/usage/start")
def usage_start():
    body = request.get_json(force=True) or {}
    try:
        start_usage_task(body.get("ids") or None, int(body.get("workers") or 4))
        return jsonify({"ok": True})
    except RuntimeError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/task/stop")
def task_stop():
    stop_current_task()
    return jsonify({"ok": True})


@app.get("/api/task/status")
def task_status():
    return jsonify({"ok": True, "status": STATE.snapshot()})


@app.get("/api/logs")
def logs():
    limit = request.args.get("limit", 300)
    return jsonify({"ok": True, "logs": read_logs(limit)})


@app.delete("/api/logs")
def logs_clear():
    if clear_logs():
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "清除日志失败"}), 500


@app.get("/api/api-logs")
def api_logs():
    limit = request.args.get("limit", 200)
    return jsonify({"ok": True, "logs": read_api_logs(limit)})


@app.delete("/api/api-logs")
def api_logs_clear():
    if clear_api_logs():
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "清除 API 日志失败"}), 500


@app.route("/v1/chat/completions", methods=["POST", "OPTIONS"])
@app.route("/openai/v1/chat/completions", methods=["POST", "OPTIONS"])
def openai_chat_completions_api():
    return openai_chat_response()


@app.route("/v1/messages", methods=["POST", "OPTIONS"])
@app.route("/anthropic/v1/messages", methods=["POST", "OPTIONS"])
def claude_messages_api():
    return claude_messages_response()


@app.route("/v1/responses", methods=["POST", "OPTIONS"])
@app.route("/openai/v1/responses", methods=["POST", "OPTIONS"])
def openai_responses_api():
    return responses_response()


@app.route("/v1/models", methods=["GET", "OPTIONS"])
@app.route("/openai/v1/models", methods=["GET", "OPTIONS"])
def models_api():
    if request.method == "OPTIONS":
        return preflight_response()
    return jsonify({
        "object": "list",
        "data": [
            {"id": model, "object": "model", "owned_by": "stagewise"}
            for model in configured_models()
        ],
    })


if __name__ == "__main__":
    print("[INFO] Stagewise Register: http://127.0.0.1:5011")
    app.run(host="127.0.0.1", port=5011, debug=False, threaded=True)
