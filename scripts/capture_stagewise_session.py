import json
import os
from datetime import datetime

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
CAPTURES_DIR = os.path.join(ROOT, "captures")


def read_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def write_text(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text or "")


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def launch_persistent_context(browser_type, **kwargs):
    executable_path = str(kwargs.pop("executable_path", "") or "").strip()
    if executable_path:
        print(f"[capture] trying configured executable: {executable_path}", flush=True)
        return browser_type.launch_persistent_context(
            **kwargs,
            executable_path=executable_path,
        )

    errors = []
    for label, extra in (
        ("bundled chromium", {}),
        ("system chrome", {"channel": "chrome"}),
        ("system edge", {"channel": "msedge"}),
    ):
        try:
            print(f"[capture] trying {label}", flush=True)
            return browser_type.launch_persistent_context(**kwargs, **extra)
        except Exception as exc:
            errors.append(f"{label}: {exc}")
    raise RuntimeError("\n".join(errors))


def main():
    cfg = read_config()
    stagewise = cfg.get("stagewise", {})
    browser_executable_path = (
        str(stagewise.get("browser_executable_path") or "").strip()
        or str(os.environ.get("STAGEWISE_BROWSER_EXECUTABLE_PATH") or "").strip()
        or str(os.environ.get("CAMOUFOX_EXECUTABLE_PATH") or "").strip()
    )
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    capture_dir = os.path.join(CAPTURES_DIR, f"stagewise_{timestamp}")
    user_data_dir = os.path.join(capture_dir, "browser_profile")
    os.makedirs(capture_dir, exist_ok=True)

    har_path = os.path.join(capture_dir, "stagewise.har")
    response_log_path = os.path.join(capture_dir, "responses.jsonl")
    console_origin = stagewise.get("console_origin") or "https://console.stagewise.io"
    start_url = console_origin.rstrip("/") + "/login"

    print(f"[capture] output: {capture_dir}", flush=True)
    print("[capture] browser opening. Login manually, then press Enter here.", flush=True)

    response_log = open(response_log_path, "w", encoding="utf-8")

    with sync_playwright() as p:
        context = launch_persistent_context(
            p.chromium,
            user_data_dir=user_data_dir,
            headless=False,
            viewport={"width": 1365, "height": 900},
            user_agent=stagewise.get("user_agent") or None,
            executable_path=browser_executable_path,
            record_har_path=har_path,
            record_har_content="embed",
            record_har_mode="full",
        )

        def on_response(response):
            url = response.url
            if "stagewise.io" not in url and "better-auth.com" not in url:
                return
            item = {
                "url": url,
                "status": response.status,
                "headers": response.headers,
                "request": {
                    "method": response.request.method,
                    "headers": response.request.headers,
                    "post_data": response.request.post_data,
                },
            }
            try:
                content_type = response.headers.get("content-type", "")
                if "json" in content_type or "text" in content_type or "html" in content_type or "javascript" in content_type:
                    body = response.text()
                    item["body"] = body[:500000]
            except Exception as exc:
                item["body_error"] = str(exc)
            response_log.write(json.dumps(item, ensure_ascii=False) + "\n")
            response_log.flush()

        context.on("response", on_response)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(start_url, wait_until="domcontentloaded")
        write_text(os.path.join(capture_dir, "initial_dom.html"), page.content())

        input()

        active_page = context.pages[-1] if context.pages else page
        try:
            active_page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass

        write_text(os.path.join(capture_dir, "final_dom.html"), active_page.content())
        write_json(os.path.join(capture_dir, "storage_state.json"), context.storage_state())
        write_json(
            os.path.join(capture_dir, "browser_storage.json"),
            active_page.evaluate(
                """() => ({
                    url: location.href,
                    localStorage: Object.fromEntries(Object.entries(localStorage)),
                    sessionStorage: Object.fromEntries(Object.entries(sessionStorage)),
                    cookies: document.cookie
                })"""
            ),
        )
        try:
            active_page.screenshot(path=os.path.join(capture_dir, "final_page.png"), full_page=True)
        except Exception:
            pass
        context.close()
        response_log.close()

    print(f"[capture] saved: {capture_dir}", flush=True)


if __name__ == "__main__":
    main()
