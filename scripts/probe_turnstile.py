import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stagewise_manager.config import read_config
from stagewise_manager.browser_otp import _playwright_proxy_options


def main():
    browser_name = sys.argv[1] if len(sys.argv) > 1 else "chrome"
    email = sys.argv[2] if len(sys.argv) > 2 else "stagewiseprobe@example.com"
    use_proxy = not (len(sys.argv) > 3 and sys.argv[3] == "no-proxy")
    cfg = read_config()
    proxy = _playwright_proxy_options(cfg) if use_proxy else None
    if not use_proxy:
        cfg["network"]["proxy_url"] = ""
        cfg["stagewise"]["camoufox_geoip"] = False
    selector = 'input[name="cf-turnstile-response"]'

    with sync_playwright() as playwright:
        if browser_name == "cdp_chrome":
            from stagewise_manager.browser_otp import _open_external_chrome_context

            browser, context, page, cleanup = _open_external_chrome_context(
                playwright,
                cfg["stagewise"],
                cfg,
                60000,
                "https://console.stagewise.io/login",
                logger=print,
            )
            close = cleanup
        elif browser_name == "camoufox":
            from stagewise_manager.browser_otp import _open_camoufox_context

            browser, context, page, cleanup = _open_camoufox_context(
                playwright,
                cfg["stagewise"],
                cfg,
                60000,
                logger=print,
            )
            close = cleanup
        else:
            browser = playwright.chromium.launch(
                channel=browser_name,
                headless=False,
                proxy=proxy,
                timeout=60000,
            )
            context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 900})
            page = context.new_page()

            def close():
                context.close()
                browser.close()

        try:
            page.goto("https://console.stagewise.io/login", wait_until="domcontentloaded", timeout=60000)
            print("loaded", page.url)
            page.locator('input[type="email"]').fill(email)
            try:
                page.locator(selector).wait_for(state="attached", timeout=15000)
                print("field attached")
            except Exception as exc:
                print("field missing", exc)
                return 2

            deadline = time.time() + 60
            value = ""
            while time.time() < deadline:
                value = page.locator(selector).get_attribute("value") or ""
                if value:
                    break
                time.sleep(1)
            print("token_len", len(value))
            return 0 if value else 1
        finally:
            close()


if __name__ == "__main__":
    raise SystemExit(main())
