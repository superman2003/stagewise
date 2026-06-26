import json
import base64
import os
import random
import re
import select
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urlsplit

from .config import build_requests_proxies, configured_browser_executable_path


OTP_PATH = "/v1/auth/email-otp/send-verification-otp"
SIGN_IN_PATH = "/v1/auth/sign-in/email-otp"
CAPTURES_DIR = Path(__file__).resolve().parents[1] / "captures"


def _as_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return bool(default)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _as_optional_bool_or_text(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    lowered = text.lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    try:
        return float(text)
    except ValueError:
        return text


def _first_visible(candidates, timeout_ms=1500):
    for locator in candidates:
        try:
            count = min(locator.count(), 8)
        except Exception:
            count = 1
        for index in range(count):
            item = locator.nth(index) if count > 1 else locator
            try:
                item.wait_for(state="visible", timeout=timeout_ms)
                if item.is_enabled(timeout=500):
                    return item
            except Exception:
                continue
    return None


def _type_like_user(locator, text, delay_ms=35):
    try:
        locator.click()
        locator.press("Control+A")
        locator.type(str(text), delay=delay_ms)
    except Exception:
        locator.fill(str(text))


def _fill_email(page, email):
    label_pattern = re.compile(r"email|e-mail|邮箱|邮件|电子邮件", re.I)
    candidates = [
        page.get_by_placeholder("yourname@example.com"),
        page.get_by_label("Email"),
        page.get_by_label(label_pattern),
        page.get_by_placeholder(label_pattern),
        page.locator('input[type="email"]'),
        page.locator('input[autocomplete="email"]'),
        page.locator('input[name*="email" i]'),
        page.locator('input[id*="email" i]'),
        page.locator('input:not([type="hidden"])'),
    ]
    field = _first_visible(candidates)
    if not field:
        raise RuntimeError("浏览器页面里没有找到邮箱输入框")
    _type_like_user(field, email, delay_ms=25)


def _click_send(page):
    text_pattern = re.compile(r"send|send code|continue|sign in|log in|login|next|发送|继续|登录|验证码|验证", re.I)
    candidates = [
        page.get_by_role("button", name="Send Code"),
        page.locator("button").filter(has_text="Send Code"),
        page.get_by_role("button", name=text_pattern),
        page.get_by_text(text_pattern),
        page.locator('button[type="submit"]'),
        page.locator('button:not([disabled])'),
    ]
    button = _first_visible(candidates)
    if button:
        button.click()
        return
    page.keyboard.press("Enter")


def _fill_otp(page, otp):
    pattern = re.compile(r"code|otp|verification|验证码|验证", re.I)
    candidates = [
        page.locator('input[autocomplete="one-time-code"]'),
        page.get_by_label(pattern),
        page.get_by_placeholder(pattern),
        page.locator('input[name*="otp" i]'),
        page.locator('input[name*="code" i]'),
        page.locator('input[id*="otp" i]'),
        page.locator('input[id*="code" i]'),
    ]
    field = _first_visible(candidates, timeout_ms=3000)
    if field:
        _type_like_user(field, otp, delay_ms=60)
        return

    inputs = page.locator('input:not([type="hidden"])')
    visible = []
    try:
        count = min(inputs.count(), 12)
    except Exception:
        count = 0
    for index in range(count):
        item = inputs.nth(index)
        try:
            item.wait_for(state="visible", timeout=300)
            if item.is_enabled(timeout=300):
                value = item.input_value(timeout=300)
                input_type = (item.get_attribute("type") or "").lower()
                if input_type not in ("email", "password") and "@" not in value:
                    visible.append(item)
        except Exception:
            continue
    if len(visible) >= len(str(otp)):
        for item, digit in zip(visible, str(otp)):
            _type_like_user(item, digit, delay_ms=50)
        return
    if visible:
        _type_like_user(visible[-1], otp, delay_ms=60)
        return
    raise RuntimeError("浏览器页面里没有找到 OTP 输入框")


def _click_submit_otp(page):
    text_pattern = re.compile(r"verify|continue|sign in|log in|login|submit|next|验证|继续|登录|提交", re.I)
    candidates = [
        page.get_by_role("button", name=text_pattern),
        page.locator("button").filter(has_text=text_pattern),
        page.locator('button[type="submit"]'),
        page.locator('button:not([disabled])'),
    ]
    button = _first_visible(candidates)
    if button:
        button.click()
        return
    page.keyboard.press("Enter")


def _wait_for_turnstile(page, logger=None, timeout_ms=30000, required=True):
    selector = 'input[name="cf-turnstile-response"]'
    try:
        page.locator(selector).wait_for(state="attached", timeout=10000)
    except Exception:
        if logger:
            logger("未发现 Turnstile 隐藏字段，继续发送")
        return
    if logger:
        logger("已发现 Turnstile 隐藏字段，等待验证码响应生成")
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        value = page.locator(selector).get_attribute("value") or ""
        if value.strip():
            if logger:
                logger(f"Turnstile 响应已生成，长度 {len(value)}")
            return
        time.sleep(0.5)
    if required:
        raise RuntimeError("等待 Turnstile 响应超时，cf-turnstile-response 仍为空")
    if logger:
        logger("Turnstile 响应未自动生成，继续点击 Send Code 等待页面挑战")


def _browser_launch_options(config, root_config, timeout_ms):
    headless = _as_bool(config.get("browser_headless"), True)
    channel = str(config.get("browser_channel") or "chrome").strip()
    executable_path = configured_browser_executable_path(config)
    slow_mo = int(config.get("browser_slow_mo_ms") or 0)
    launch_options = {
        "headless": headless,
        "timeout": timeout_ms,
    }
    if slow_mo > 0:
        launch_options["slow_mo"] = slow_mo
    if executable_path:
        launch_options["executable_path"] = executable_path
    elif channel:
        launch_options["channel"] = channel
    proxy_options = _playwright_proxy_options(root_config)
    if proxy_options:
        launch_options["proxy"] = proxy_options
    return launch_options


def _playwright_proxy_options(root_config):
    proxies = build_requests_proxies(root_config)
    raw = (proxies or {}).get("https") or (proxies or {}).get("http") or ""
    raw = str(raw).strip()
    if not raw:
        return None
    parse_target = raw if "://" in raw else f"http://{raw}"
    parsed = urlsplit(parse_target)
    if not parsed.hostname:
        return {"server": raw}
    scheme = parsed.scheme or "http"
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    server = f"{scheme}://{host}"
    if parsed.port:
        server = f"{server}:{parsed.port}"
    result = {"server": server}
    if parsed.username:
        result["username"] = parsed.username
    if parsed.password:
        result["password"] = parsed.password
    return result


def _browser_context_options(_config):
    return {
        "locale": "zh-CN",
        "viewport": {"width": 1280, "height": 900},
    }


def _browser_user_data_dir(config):
    raw = str(config.get("browser_user_data_dir") or "").strip()
    if not raw:
        return ""
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def _camoufox_launch_options(config, root_config, timeout_ms):
    executable_path = configured_browser_executable_path(config)
    launch_options = {
        "headless": _as_bool(config.get("browser_headless"), False),
        "timeout": timeout_ms,
        "humanize": _as_optional_bool_or_text(config.get("camoufox_humanize"), True),
        "disable_coop": _as_bool(config.get("camoufox_disable_coop"), True),
    }
    os_name = str(config.get("camoufox_os") or "").strip()
    if os_name:
        launch_options["os"] = os_name
    geoip = _as_optional_bool_or_text(config.get("camoufox_geoip"), False)
    if geoip:
        launch_options["geoip"] = geoip
    if executable_path:
        launch_options["executable_path"] = executable_path
    proxy_options = _playwright_proxy_options(root_config)
    if proxy_options:
        launch_options["proxy"] = proxy_options
    return launch_options


def _open_camoufox_context(playwright, config, root_config, timeout_ms, logger=None):
    try:
        from camoufox.sync_api import NewBrowser
    except Exception as exc:
        raise RuntimeError(
            "缺少 camoufox 依赖，请先运行 python -m pip install -r requirements.txt，"
            "然后运行 python -m camoufox fetch"
        ) from exc

    launch_options = _camoufox_launch_options(config, root_config, timeout_ms)
    if logger:
        logger(f"启动 Camoufox 浏览器: headless={launch_options.get('headless')}, profile=临时配置")

    browser = NewBrowser(playwright, **launch_options)
    context = None
    try:
        context = browser.new_context(**_browser_context_options(config))
        page = context.pages[0] if context.pages else context.new_page()
    except Exception:
        try:
            browser.close()
        except Exception:
            pass
        raise

    def cleanup():
        try:
            if context:
                context.close()
        except Exception:
            pass
        try:
            browser.close()
        except Exception:
            pass

    return browser, context, page, cleanup


def _find_chrome_executable(config):
    configured = configured_browser_executable_path(config)
    if configured and Path(configured).exists():
        return configured
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for item in candidates:
        if item and Path(item).exists():
            return item
    resolved = shutil.which("chrome") or shutil.which("chrome.exe")
    if resolved:
        return resolved
    raise RuntimeError("没有找到 Google Chrome，请在配置里填写 browser_executable_path")


class _ThreadingProxyServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _recv_until_header(sock):
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 65536:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


def _relay_sockets(left, right):
    sockets = [left, right]
    while sockets:
        readable, _, _ = select.select(sockets, [], [], 30)
        if not readable:
            break
        for source in readable:
            try:
                data = source.recv(8192)
            except Exception:
                return
            if not data:
                return
            target = right if source is left else left
            try:
                target.sendall(data)
            except Exception:
                return


def _start_authenticated_proxy_bridge(proxy_url, logger=None):
    parsed = urlsplit(str(proxy_url or ""))
    if not parsed.hostname or not parsed.port or not (parsed.username or parsed.password):
        return "", None
    upstream_host = parsed.hostname
    upstream_port = parsed.port
    username = parsed.username or ""
    password = parsed.password or ""
    auth_token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")

    class ProxyBridgeHandler(socketserver.BaseRequestHandler):
        def handle(self):
            first = _recv_until_header(self.request)
            if not first:
                return
            first_line = first.split(b"\r\n", 1)[0].decode("latin1", errors="ignore")
            try:
                upstream = socket.create_connection((upstream_host, upstream_port), timeout=20)
            except Exception:
                return
            with upstream:
                if first_line.upper().startswith("CONNECT "):
                    target = first_line.split(" ", 2)[1]
                    request = (
                        f"CONNECT {target} HTTP/1.1\r\n"
                        f"Host: {target}\r\n"
                        f"Proxy-Authorization: Basic {auth_token}\r\n"
                        "Proxy-Connection: Keep-Alive\r\n\r\n"
                    ).encode("latin1")
                    upstream.sendall(request)
                    response = _recv_until_header(upstream)
                    try:
                        self.request.sendall(response)
                    except Exception:
                        return
                    if b" 200 " not in response.split(b"\r\n", 1)[0]:
                        return
                    _relay_sockets(self.request, upstream)
                    return

                header, _, body = first.partition(b"\r\n\r\n")
                lines = header.split(b"\r\n")
                filtered = [
                    line
                    for line in lines
                    if not line.lower().startswith(b"proxy-authorization:")
                ]
                filtered.append(f"Proxy-Authorization: Basic {auth_token}".encode("latin1"))
                upstream.sendall(b"\r\n".join(filtered) + b"\r\n\r\n" + body)
                _relay_sockets(self.request, upstream)

    server = _ThreadingProxyServer(("127.0.0.1", 0), ProxyBridgeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    local_url = f"http://127.0.0.1:{server.server_address[1]}"
    if logger:
        logger(f"已启动本地认证代理桥: {local_url} -> {upstream_host}:{upstream_port}")
    return local_url, server


def _free_local_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_cdp(port, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000
    last_error = None
    url = f"http://127.0.0.1:{port}/json/version"
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=1) as response:
                data = json.loads(response.read().decode("utf-8"))
            if data.get("webSocketDebuggerUrl"):
                return
        except Exception as exc:
            last_error = exc
            time.sleep(0.2)
    raise RuntimeError(f"等待 Chrome CDP 端口超时: {last_error}")


def _remove_tree_with_retries(path, attempts=8, delay=0.4):
    target = Path(path)
    for _ in range(attempts):
        try:
            if not target.exists():
                return True
            shutil.rmtree(target, ignore_errors=False)
            return True
        except Exception:
            time.sleep(delay)
    shutil.rmtree(target, ignore_errors=True)
    return not target.exists()


def _cleanup_old_external_chrome_profiles(logger=None, max_age_seconds=600):
    temp_root = Path(tempfile.gettempdir())
    now = time.time()
    for profile in temp_root.glob("stagewise-chrome-*"):
        try:
            if not profile.is_dir():
                continue
            age = now - profile.stat().st_mtime
            if age < max_age_seconds:
                continue
            if _remove_tree_with_retries(profile, attempts=3, delay=0.2) and logger:
                logger(f"已清理旧 Chrome 临时配置目录: {profile}")
        except Exception:
            continue


def _random_chrome_fingerprint(config):
    if not _as_bool(config.get("randomize_fingerprint"), True):
        return None
    major = 0
    build = 0
    patch = 0
    viewport = random.choice(
        [
            {"width": 1280, "height": 800},
            {"width": 1365, "height": 900},
            {"width": 1440, "height": 900},
            {"width": 1536, "height": 864},
            {"width": 1600, "height": 900},
            {"width": 1920, "height": 1080},
        ]
    )
    locale = random.choice(["en-US", "en-US", "en-GB"])
    accept_language = {
        "en-US": "en-US,en;q=0.9",
        "en-GB": "en-GB,en;q=0.9,en-US;q=0.8",
    }[locale]
    timezone_id = random.choice(
        [
            "America/New_York",
            "America/Chicago",
            "America/Denver",
            "America/Los_Angeles",
        ]
    )
    full_version = f"{major}.0.{build}.{patch}"
    return {
        "major": major,
        "full_version": full_version,
        "accept_language": accept_language,
        "locale": locale,
        "timezone_id": timezone_id,
        "viewport": viewport,
        "dnt": random.choice(["1", "1", ""]),
        "metadata": {
            "platform": "Windows",
            "platformVersion": "10.0.0",
            "architecture": "x86",
            "model": "",
            "mobile": False,
        },
    }


def _apply_chrome_fingerprint(context, page, fingerprint, logger=None):
    if not fingerprint:
        return
    headers = {
        "Accept-Language": fingerprint["accept_language"],
    }
    if fingerprint.get("dnt"):
        headers["DNT"] = fingerprint["dnt"]
    try:
        context.set_extra_http_headers(headers)
    except Exception:
        pass
    try:
        page.set_viewport_size(fingerprint["viewport"])
    except Exception:
        pass
    try:
        session = context.new_cdp_session(page)
        session.send("Emulation.setTimezoneOverride", {"timezoneId": fingerprint["timezone_id"]})
        session.send("Emulation.setLocaleOverride", {"locale": fingerprint["locale"]})
    except Exception as exc:
        if logger:
            logger(f"应用 Chrome 随机指纹失败，继续使用默认指纹: {exc}")
        return
    if logger:
        viewport = fingerprint["viewport"]
        logger(
            "Chrome 保守随机指纹: "
            f"{viewport['width']}x{viewport['height']}, "
            f"{fingerprint['locale']}, {fingerprint['timezone_id']}"
        )


def _chrome_proxy_server(proxy_url, logger=None):
    raw = str(proxy_url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except Exception:
        if logger:
            logger("Chrome 代理地址格式无效，已跳过浏览器代理")
        return ""
    if parsed.username or parsed.password:
        bridge_url, bridge = _start_authenticated_proxy_bridge(raw, logger=logger)
        return bridge_url, bridge
    return raw, None


def _open_external_chrome_context(playwright, config, root_config, timeout_ms, start_url, logger=None):
    chrome_path = _find_chrome_executable(config)
    _cleanup_old_external_chrome_profiles(logger=logger)
    port = _free_local_port()
    profile_mode = str(config.get("browser_profile_mode") or "guest_default").strip().lower()
    if profile_mode not in ("guest_default", "guest", "incognito", "normal"):
        profile_mode = "guest_default"
    profile_dir = ""
    if profile_mode != "guest_default":
        profile_dir = tempfile.mkdtemp(prefix=f"stagewise-chrome-{profile_mode}-")
    args = [
        chrome_path,
        f"--remote-debugging-port={port}",
        "--new-window",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-popup-blocking",
        "about:blank",
    ]
    proxies = build_requests_proxies(root_config or {})
    proxy_bridge = None
    proxy_server, proxy_bridge = _chrome_proxy_server((proxies or {}).get("https") or (proxies or {}).get("http"), logger=logger)
    if proxy_server:
        args.insert(2, f"--proxy-server={proxy_server}")
    if profile_dir:
        args.insert(2, f"--user-data-dir={profile_dir}")
    if profile_mode in ("guest", "guest_default"):
        args.insert(3, "--guest")
    elif profile_mode == "incognito":
        args.insert(3, "--incognito")
    if logger:
        logger(f"启动系统 Chrome {profile_mode} 窗口: {chrome_path}")
        if proxy_server:
            logger("Chrome 已启用 network.proxy_url 代理")
        if profile_dir:
            logger(f"Chrome temp profile: {profile_dir}")
        else:
            logger("Chrome 使用默认用户数据目录的访客模式；如连接超时，请先关闭所有 Chrome 窗口")
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        cdp_wait_ms = min(timeout_ms, 8000) if profile_mode == "guest_default" else timeout_ms
        _wait_for_cdp(port, cdp_wait_ms)
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=timeout_ms)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = None
        deadline = time.monotonic() + min(timeout_ms / 1000, 15)
        while time.monotonic() < deadline and not page:
            for candidate in context.pages:
                if "stagewise" in candidate.url or candidate.url == "about:blank":
                    page = candidate
                    break
            if not page:
                time.sleep(0.2)
        page = page or context.new_page()
        _apply_chrome_fingerprint(
            context,
            page,
            _random_chrome_fingerprint(config),
            logger=logger,
        )
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:
                pass
        if profile_dir:
            _remove_tree_with_retries(profile_dir)
        if proxy_bridge:
            proxy_bridge.shutdown()
            proxy_bridge.server_close()
        raise

    def cleanup():
        try:
            browser.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
        if profile_dir and _remove_tree_with_retries(profile_dir) and logger:
            logger(f"已清理 Chrome 临时配置目录: {profile_dir}")
        if proxy_bridge:
            proxy_bridge.shutdown()
            proxy_bridge.server_close()

    return browser, context, page, cleanup


def _open_browser_context(playwright, config, root_config, timeout_ms, logger=None):
    launch_options = _browser_launch_options(config, root_config, timeout_ms)
    context_options = _browser_context_options(config)
    user_data_dir = _browser_user_data_dir(config)
    if user_data_dir:
        if logger:
            logger(f"使用持久浏览器配置目录: {user_data_dir}")
        context = playwright.chromium.launch_persistent_context(
            user_data_dir,
            **launch_options,
            **context_options,
        )
        page = context.pages[0] if context.pages else context.new_page()
        return None, context, page
    browser = playwright.chromium.launch(**launch_options)
    context = browser.new_context(**context_options)
    page = context.new_page()
    return browser, context, page


def _capture_failure(page, logger=None):
    CAPTURES_DIR.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d%H%M%S")
    screenshot_path = CAPTURES_DIR / f"{stamp}_browser_otp_failure.png"
    html_path = CAPTURES_DIR / f"{stamp}_browser_otp_failure.html"
    try:
        page.screenshot(path=str(screenshot_path), full_page=True)
        if logger:
            logger(f"已保存浏览器失败截图: {screenshot_path}")
    except Exception as exc:
        if logger:
            logger(f"保存浏览器失败截图失败: {exc}")
    try:
        html_path.write_text(page.content(), encoding="utf-8")
        if logger:
            logger(f"已保存浏览器失败页面: {html_path}")
    except Exception as exc:
        if logger:
            logger(f"保存浏览器失败页面失败: {exc}")


def _keep_open_if_configured(config, logger=None):
    if not _as_bool(config.get("browser_keep_open_on_error"), True):
        return
    if logger:
        logger("浏览器将保留 300 秒用于排查，手动关闭窗口即可")
    time.sleep(300)


def _request_meta_from_response(response):
    try:
        headers = response.request.headers
    except Exception:
        headers = {}
    if not isinstance(headers, dict):
        headers = {}
    lowered = {str(key).lower(): value for key, value in headers.items()}
    meta = {
        "captcha_response": lowered.get("x-captcha-response") or "",
        "visitor_id": lowered.get("x-visitor-id") or "",
        "request_id": lowered.get("x-request-id") or "",
        "user_agent": lowered.get("user-agent") or "",
        "accept_language": lowered.get("accept-language") or "",
        "sec_ch_ua": lowered.get("sec-ch-ua") or "",
        "sec_ch_ua_mobile": lowered.get("sec-ch-ua-mobile") or "",
        "sec_ch_ua_platform": lowered.get("sec-ch-ua-platform") or "",
        "referer": lowered.get("referer") or "",
    }
    return {key: value for key, value in meta.items() if value}


def _sign_in_on_page(page, api_base, email, otp, timeout_ms, logger=None):
    if logger:
        logger("准备在同一个 Chrome 页面内填写 OTP 并登录")
    _fill_otp(page, otp)
    with page.expect_response(
        lambda response: SIGN_IN_PATH in response.url and response.request.method == "POST",
        timeout=timeout_ms,
    ) as response_info:
        _click_submit_otp(page)
        if logger:
            logger("已提交 OTP，等待 Stagewise 登录请求返回")
    response = response_info.value
    status = int(response.status or 0)
    body = ""
    try:
        body = response.text()
    except Exception:
        body = ""
    if status >= 400:
        raise RuntimeError(f"浏览器页面 OTP 登录失败: HTTP {status} {body[:500]}")
    try:
        headers = response.headers
    except Exception:
        headers = {}
    auth_token = headers.get("set-auth-token") or headers.get("Set-Auth-Token")
    if logger:
        logger(f"浏览器页面 OTP 登录成功: HTTP {status}")
    return {
        "auth_token": auth_token,
        "session_cookie": auth_token,
        "response": body,
        "status_code": status,
        "headers": headers,
    }


class BrowserOtpSession:
    def __init__(self, browser, context, page, cleanup, config, timeout_ms, api_base):
        self.browser = browser
        self.context = context
        self.page = page
        self.cleanup = cleanup
        self.config = config
        self.timeout_ms = timeout_ms
        self.api_base = api_base
        self.closed = False
        self.keep_open = False

    def sign_in_with_otp(self, email, otp, logger=None):
        try:
            return _sign_in_on_page(self.page, self.api_base, email, otp, self.timeout_ms, logger=logger)
        except Exception:
            _capture_failure(self.page, logger=logger)
            if _as_bool(self.config.get("browser_keep_open_on_error"), True):
                self.keep_open = True
                if logger:
                    logger("浏览器窗口已保留用于查看登录失败页面，手动关闭窗口即可")
            raise

    def close(self, force=False):
        if self.closed:
            return
        if self.keep_open and not force:
            return
        self.closed = True
        if self.cleanup:
            self.cleanup()
            return
        try:
            self.context.close()
        except Exception:
            pass
        if self.browser:
            try:
                self.browser.close()
            except Exception:
                pass


def send_otp_with_browser_api(email, config, root_config=None, logger=None, stop_event=None):
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError("缺少 playwright 依赖，请先运行 python -m pip install -r requirements.txt") from exc

    root_config = root_config or {}
    console_origin = str(config.get("console_origin") or "https://console.stagewise.io").rstrip("/")
    api_base = str(config.get("api_base") or "https://api.stagewise.io").rstrip("/")
    start_url = str(config.get("browser_otp_url") or f"{console_origin}/")
    timeout_ms = int(config.get("browser_timeout_seconds") or 90) * 1000
    channel = str(config.get("browser_channel") or "chrome").strip()
    headless = _as_bool(config.get("browser_headless"), True)
    keep_open = _as_bool(config.get("browser_keep_open_on_error"), True)

    if logger:
        logger(f"使用浏览器页面环境发送 OTP API: headless={headless}, channel={channel or 'default'}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**_browser_launch_options(config, root_config, timeout_ms))
        context = browser.new_context(**_browser_context_options(config))
        page = context.new_page()
        should_close = True
        try:
            if stop_event and stop_event.is_set():
                raise RuntimeError("任务已停止")
            page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightTimeoutError:
                if logger:
                    logger("页面仍有后台请求，继续在页面环境发 API")

            result = page.evaluate(
                """async ({ apiBase, email }) => {
                    const response = await fetch(`${apiBase}/v1/auth/email-otp/send-verification-otp`, {
                        method: "POST",
                        mode: "cors",
                        credentials: "omit",
                        headers: {
                            "accept": "*/*",
                            "content-type": "application/json",
                            "cache-control": "no-cache",
                            "pragma": "no-cache"
                        },
                        body: JSON.stringify({ email, type: "sign-in" })
                    });
                    let text = "";
                    try { text = await response.text(); } catch (error) { text = String(error); }
                    return { status: response.status, ok: response.ok, body: text.slice(0, 1000) };
                }""",
                {"apiBase": api_base, "email": email},
            )
            status = int(result.get("status") or 0)
            body = str(result.get("body") or "")
            if status >= 400:
                raise RuntimeError(f"浏览器页面环境发送 OTP 失败: HTTP {status} {body[:300]}")
            if logger:
                logger(f"浏览器页面环境已发送 Stagewise OTP: HTTP {status}")
            return {"status_code": status, "body": body}
        except Exception:
            _capture_failure(page, logger=logger)
            if keep_open:
                should_close = False
                _keep_open_if_configured(config, logger=logger)
            raise
        finally:
            if should_close:
                context.close()
                browser.close()


def send_otp_with_browser(email, config, root_config=None, logger=None, stop_event=None):
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError("缺少 playwright 依赖，请先运行 python -m pip install -r requirements.txt") from exc

    root_config = root_config or {}
    console_origin = str(config.get("console_origin") or "https://console.stagewise.io").rstrip("/")
    start_url = str(config.get("browser_otp_url") or f"{console_origin}/")
    timeout_ms = int(config.get("browser_timeout_seconds") or 90) * 1000
    channel = str(config.get("browser_channel") or "chrome").strip()
    headless = _as_bool(config.get("browser_headless"), True)

    if logger:
        logger(f"使用 Playwright 浏览器发送 OTP: headless={headless}, channel={channel or 'default'}")

    with sync_playwright() as playwright:
        browser, context, page = _open_browser_context(playwright, config, root_config, timeout_ms, logger=logger)
        should_close = True
        try:
            if stop_event and stop_event.is_set():
                raise RuntimeError("任务已停止")
            page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightTimeoutError:
                if logger:
                    logger("页面仍有后台请求，继续尝试填写邮箱")

            if stop_event and stop_event.is_set():
                raise RuntimeError("任务已停止")
            _fill_email(page, email)
            if logger:
                logger("邮箱已填写，等待 Turnstile 后点击发送验证码")
            _wait_for_turnstile(page, logger=logger, timeout_ms=min(timeout_ms, 45000), required=True)

            with page.expect_response(
                lambda response: OTP_PATH in response.url and response.request.method == "POST",
                timeout=timeout_ms,
            ) as response_info:
                _click_send(page)
                if logger:
                    logger("已点击发送，等待 Stagewise OTP 请求返回")

            response = response_info.value
            body = ""
            try:
                body = response.text()
            except Exception:
                body = ""
            if response.status >= 400:
                raise RuntimeError(f"浏览器发送 OTP 失败: HTTP {response.status} {body[:300]}")
            if logger:
                logger(f"浏览器已触发 Stagewise OTP 请求: HTTP {response.status}")
            result = {"status_code": response.status, "body": body[:1000]}
            result.update(_request_meta_from_response(response))
            return result
        except Exception:
            _capture_failure(page, logger=logger)
            if _as_bool(config.get("browser_keep_open_on_error"), True):
                should_close = False
                _keep_open_if_configured(config, logger=logger)
            raise
        finally:
            if should_close:
                context.close()
                if browser:
                    browser.close()


def send_otp_with_browser_manual(email, config, root_config=None, logger=None, stop_event=None):
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError("缺少 playwright 依赖，请先运行 python -m pip install -r requirements.txt") from exc

    root_config = root_config or {}
    console_origin = str(config.get("console_origin") or "https://console.stagewise.io").rstrip("/")
    start_url = str(config.get("browser_otp_url") or f"{console_origin}/")
    timeout_ms = int(config.get("browser_timeout_seconds") or 180) * 1000
    channel = str(config.get("browser_channel") or "chrome").strip()
    headless = _as_bool(config.get("browser_headless"), False)
    launch_mode = str(config.get("browser_launch_mode") or "cdp_chrome").strip().lower()

    if headless:
        config = dict(config)
        config["browser_headless"] = False
        headless = False

    if logger:
        logger(f"使用浏览器接力发送 OTP: mode={launch_mode}, headless={headless}, channel={channel or 'default'}")

    with sync_playwright() as playwright:
        if logger:
            logger("Playwright 已启动，准备打开可见浏览器")
        cleanup = None
        if launch_mode == "camoufox":
            browser, context, page, cleanup = _open_camoufox_context(
                playwright,
                config,
                root_config,
                timeout_ms,
                logger=logger,
            )
        elif launch_mode in ("cdp_chrome", "external_chrome", "system_chrome"):
            browser, context, page, cleanup = _open_external_chrome_context(
                playwright,
                config,
                root_config,
                timeout_ms,
                start_url,
                logger=logger,
            )
        else:
            browser, context, page = _open_browser_context(playwright, config, root_config, timeout_ms, logger=logger)
        should_close = True
        try:
            if stop_event and stop_event.is_set():
                raise RuntimeError("任务已停止")

            if "stagewise" not in page.url:
                page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)
            else:
                page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
            if logger:
                logger(f"Stagewise 页面已加载: {page.url}")
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightTimeoutError:
                if logger:
                    logger("页面仍有后台请求，继续填写邮箱")

            if stop_event and stop_event.is_set():
                raise RuntimeError("任务已停止")
            _fill_email(page, email)
            if logger:
                logger("邮箱已填好，准备自动点击 Send Code")
            _wait_for_turnstile(page, logger=logger, timeout_ms=min(timeout_ms, 45000))

            with page.expect_response(
                lambda response: OTP_PATH in response.url and response.request.method == "POST",
                timeout=timeout_ms,
            ) as response_info:
                _click_send(page)
                if logger:
                    logger("已自动点击 Send Code，等待 Stagewise OTP 请求返回")

            response = response_info.value
            body = ""
            try:
                body = response.text()
            except Exception:
                body = ""
            if response.status >= 400:
                raise RuntimeError(f"浏览器页面发送 OTP 失败: HTTP {response.status} {body[:300]}")
            if logger:
                logger(f"浏览器页面已发送 Stagewise OTP: HTTP {response.status}")
            result = {"status_code": response.status, "body": body[:1000]}
            result.update(_request_meta_from_response(response))
            return result
        except Exception:
            _capture_failure(page, logger=logger)
            if _as_bool(config.get("browser_keep_open_on_error"), True):
                should_close = False
                _keep_open_if_configured(config, logger=logger)
            raise
        finally:
            if should_close:
                if cleanup:
                    cleanup()
                else:
                    context.close()
                    if browser:
                        browser.close()


def start_browser_otp_session(email, config, root_config=None, logger=None, stop_event=None):
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError("缺少 playwright 依赖，请先运行 python -m pip install -r requirements.txt") from exc

    root_config = root_config or {}
    api_base = str(config.get("api_base") or "https://api.stagewise.io").rstrip("/")
    console_origin = str(config.get("console_origin") or "https://console.stagewise.io").rstrip("/")
    start_url = str(config.get("browser_otp_url") or f"{console_origin}/")
    timeout_ms = int(config.get("browser_timeout_seconds") or 180) * 1000
    launch_mode = str(config.get("browser_launch_mode") or "cdp_chrome").strip().lower()
    headless = _as_bool(config.get("browser_headless"), False)
    if headless:
        config = dict(config)
        config["browser_headless"] = False

    playwright = sync_playwright().start()
    cleanup = None
    should_close = True
    try:
        if logger:
            logger(f"启动浏览器 OTP 会话: mode={launch_mode}")
        if launch_mode == "camoufox":
            browser, context, page, cleanup = _open_camoufox_context(
                playwright,
                config,
                root_config,
                timeout_ms,
                logger=logger,
            )
        elif launch_mode in ("cdp_chrome", "external_chrome", "system_chrome"):
            try:
                browser, context, page, cleanup = _open_external_chrome_context(
                    playwright,
                    config,
                    root_config,
                    timeout_ms,
                    start_url,
                    logger=logger,
                )
            except Exception:
                if str(config.get("browser_profile_mode") or "").strip().lower() != "guest_default":
                    raise
                if logger:
                    logger("默认访客模式 CDP 连接失败，自动回退到临时访客模式")
                fallback_config = dict(config)
                fallback_config["browser_profile_mode"] = "guest"
                browser, context, page, cleanup = _open_external_chrome_context(
                    playwright,
                    fallback_config,
                    root_config,
                    timeout_ms,
                    start_url,
                    logger=logger,
                )
        else:
            browser, context, page = _open_browser_context(playwright, config, root_config, timeout_ms, logger=logger)

        def close_all():
            try:
                if cleanup:
                    cleanup()
                else:
                    context.close()
                    if browser:
                        browser.close()
            finally:
                try:
                    playwright.stop()
                except Exception:
                    pass

        if stop_event and stop_event.is_set():
            raise RuntimeError("任务已停止")
        if "stagewise" not in page.url:
            page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)
        else:
            page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
        if logger:
            logger(f"Stagewise 页面已加载: {page.url}")
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except PlaywrightTimeoutError:
            if logger:
                logger("页面仍有后台请求，继续填写邮箱")

        _fill_email(page, email)
        if logger:
            logger("邮箱已填好，准备自动点击 Send Code")
        _wait_for_turnstile(page, logger=logger, timeout_ms=min(timeout_ms, 45000), required=True)
        with page.expect_response(
            lambda response: OTP_PATH in response.url and response.request.method == "POST",
            timeout=timeout_ms,
        ) as response_info:
            _click_send(page)
            if logger:
                logger("已自动点击 Send Code，等待 Stagewise OTP 请求返回")

        response = response_info.value
        body = ""
        try:
            body = response.text()
        except Exception:
            body = ""
        if response.status >= 400:
            raise RuntimeError(f"浏览器页面发送 OTP 失败: HTTP {response.status} {body[:300]}")
        if logger:
            logger(f"浏览器页面已发送 Stagewise OTP: HTTP {response.status}")

        session = BrowserOtpSession(browser, context, page, close_all, config, timeout_ms, api_base)
        result = {"status_code": response.status, "body": body[:1000], "browser_session": session}
        result.update(_request_meta_from_response(response))
        should_close = False
        return result
    except Exception:
        try:
            if "page" in locals():
                _capture_failure(page, logger=logger)
        finally:
            if should_close:
                try:
                    if cleanup:
                        cleanup()
                    elif "context" in locals():
                        context.close()
                        if "browser" in locals() and browser:
                            browser.close()
                finally:
                    try:
                        playwright.stop()
                    except Exception:
                        pass
        raise
