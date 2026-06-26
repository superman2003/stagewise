import random
import secrets
import uuid
from urllib.parse import quote, unquote
from urllib.parse import urljoin

import requests

from .browser_otp import (
    send_otp_with_browser,
    send_otp_with_browser_api,
    send_otp_with_browser_manual,
    start_browser_otp_session,
)
from .config import build_requests_proxies, build_requests_verify


LANGUAGES = [
    "zh-CN,zh;q=0.9",
    "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    "en-US,en;q=0.9",
    "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
]


def random_chrome_major():
    return random.randint(120, 149)


def build_windows_fingerprint(config):
    major = random_chrome_major()
    return {
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        ),
        "accept_language": random.choice(LANGUAGES),
        "sec_ch_ua": f"\"Google Chrome\";v=\"{major}\", \"Chromium\";v=\"{major}\", \"Not)A;Brand\";v=\"24\"",
        "sec_ch_ua_mobile": "?0",
        "sec_ch_ua_platform": "\"Windows\"",
        "visitor_id": secrets.token_hex(10),
        "referer": (config.get("console_origin") or "https://console.stagewise.io").rstrip("/") + "/",
    }


class StagewiseClient:
    def __init__(self, config, root_config=None):
        self.config = config
        self.root_config = root_config or {}
        self.api_base = str(config.get("api_base") or "https://api.stagewise.io").rstrip("/")
        self.timeout = int(config.get("request_timeout") or 45)
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.verify = build_requests_verify(self.root_config)
        proxies = build_requests_proxies(self.root_config)
        if proxies:
            self.session.proxies.update(proxies)
        self.browser_otp_session = None
        self.fingerprint = build_windows_fingerprint(config)
        if not config.get("randomize_fingerprint", True):
            self.fingerprint.update({
                "user_agent": config.get("user_agent") or self.fingerprint["user_agent"],
                "accept_language": config.get("accept_language") or self.fingerprint["accept_language"],
                "sec_ch_ua": config.get("sec_ch_ua") or self.fingerprint["sec_ch_ua"],
                "sec_ch_ua_mobile": config.get("sec_ch_ua_mobile") or self.fingerprint["sec_ch_ua_mobile"],
                "sec_ch_ua_platform": config.get("sec_ch_ua_platform") or self.fingerprint["sec_ch_ua_platform"],
                "visitor_id": config.get("visitor_id") or self.fingerprint["visitor_id"],
                "referer": config.get("referer") or self.fingerprint["referer"],
            })

    def _url(self, path):
        return urljoin(f"{self.api_base}/", path.lstrip("/"))

    def _base_headers(self, json_body=False, captcha=False, auth_token=None):
        headers = {
            "Accept": "*/*",
            "Accept-Language": self.fingerprint["accept_language"],
            "Origin": self.config.get("console_origin") or "https://console.stagewise.io",
            "Referer": self.fingerprint["referer"],
            "User-Agent": self.fingerprint["user_agent"],
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site",
            "x-request-id": str(uuid.uuid4()),
        }
        optional = {
            "sec-ch-ua": self.fingerprint["sec_ch_ua"],
            "sec-ch-ua-mobile": self.fingerprint["sec_ch_ua_mobile"],
            "sec-ch-ua-platform": self.fingerprint["sec_ch_ua_platform"],
            "x-visitor-id": self.fingerprint["visitor_id"],
            "DNT": self.config.get("dnt"),
            "Priority": self.config.get("priority"),
        }
        for key, value in optional.items():
            if value:
                headers[key] = str(value)
        if json_body:
            headers["Content-Type"] = "application/json"
        if captcha and self.config.get("captcha_response"):
            headers["x-captcha-response"] = str(self.config["captcha_response"])
        if auth_token:
            raw_auth_token = unquote(str(auth_token))
            transport = str(self.config.get("auth_transport") or "cookie").strip().lower()
            if transport == "cookie":
                cookie_name = str(
                    self.config.get("auth_cookie_name") or "__Secure-stagewise-auth.session_token"
                )
                cookie_value = quote(raw_auth_token, safe="")
                headers["Cookie"] = (
                    f"stagewise-cookie-consent=accepted; "
                    f"{cookie_name}={cookie_value}"
                )
            else:
                name = str(self.config.get("auth_header") or "Authorization")
                scheme = str(self.config.get("auth_scheme") or "Bearer").strip()
                headers[name] = f"{scheme} {raw_auth_token}".strip() if scheme else raw_auth_token
        return headers

    @staticmethod
    def _json_or_text(resp):
        if not resp.content:
            return None
        try:
            return resp.json()
        except Exception:
            return resp.text

    def send_otp(self, email, logger=None, stop_event=None):
        mode = str(self.config.get("otp_send_mode") or self.config.get("otp_send_method") or "api").strip().lower()
        if mode == "browser_api":
            return send_otp_with_browser_api(
                email,
                self.config,
                root_config=self.root_config,
                logger=logger,
                stop_event=stop_event,
            )
        if mode == "browser":
            result = send_otp_with_browser(
                email,
                self.config,
                root_config=self.root_config,
                logger=logger,
                stop_event=stop_event,
            )
            self._apply_browser_request_meta(result, logger=logger)
            return result
        if mode in ("browser_manual", "manual_browser"):
            result = start_browser_otp_session(
                email,
                self.config,
                root_config=self.root_config,
                logger=logger,
                stop_event=stop_event,
            )
            self.browser_otp_session = result.get("browser_session")
            self._apply_browser_request_meta(result, logger=logger)
            return result
        resp = self.session.post(
            self._url("/v1/auth/email-otp/send-verification-otp"),
            json={"email": email, "type": "sign-in"},
            headers=self._base_headers(json_body=True, captcha=True),
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"发送 OTP 失败: HTTP {resp.status_code} {resp.text[:300]}")
        return self._json_or_text(resp)

    def _apply_browser_request_meta(self, result, logger=None):
        if not isinstance(result, dict):
            return
        mapping = {
            "captcha_response": "captcha_response",
            "visitor_id": "visitor_id",
            "user_agent": "user_agent",
            "accept_language": "accept_language",
            "sec_ch_ua": "sec_ch_ua",
            "sec_ch_ua_mobile": "sec_ch_ua_mobile",
            "sec_ch_ua_platform": "sec_ch_ua_platform",
            "referer": "referer",
        }
        updated = []
        for result_key, config_key in mapping.items():
            value = result.get(result_key)
            if not value:
                continue
            self.config[config_key] = value
            if config_key in self.fingerprint:
                self.fingerprint[config_key] = value
            updated.append(config_key)
        if logger and updated:
            captcha = result.get("captcha_response") or ""
            suffix = f"，captcha 长度 {len(captcha)}" if captcha else ""
            logger(f"已复用浏览器 OTP 请求元信息: {', '.join(updated)}{suffix}")

    def sign_in_with_otp(self, email, otp):
        if self.browser_otp_session:
            return self.browser_otp_session.sign_in_with_otp(email, otp)
        resp = self.session.post(
            self._url("/v1/auth/sign-in/email-otp"),
            json={"email": email, "otp": otp},
            headers=self._base_headers(json_body=True),
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"OTP 登录失败: HTTP {resp.status_code} {resp.text[:300]}")
        auth_token = resp.headers.get("set-auth-token") or resp.headers.get("Set-Auth-Token")
        data = self._json_or_text(resp)
        return {
            "auth_token": auth_token,
            "session_cookie": auth_token,
            "response": data,
        }

    def close_browser_otp_session(self, force=False):
        if not self.browser_otp_session:
            return
        try:
            self.browser_otp_session.close(force=force)
        finally:
            self.browser_otp_session = None

    def get_session(self, auth_token):
        resp = self.session.get(
            self._url("/v1/auth/get-session"),
            headers=self._base_headers(auth_token=auth_token),
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"读取 session 失败: HTTP {resp.status_code} {resp.text[:300]}")
        return self._json_or_text(resp)

    def get_usage_bundle(self, auth_token, days=30):
        endpoints = {
            "session": "/v1/auth/get-session",
            "plan": "/v1/billing/plan",
            "current": "/v1/usage/current",
            "history": f"/v1/usage/history?days={int(days)}",
            "prices": "/v1/billing/prices",
        }
        bundle = {}
        for key, path in endpoints.items():
            resp = self.session.get(
                self._url(path),
                headers=self._base_headers(auth_token=auth_token),
                timeout=self.timeout,
            )
            bundle[key] = {
                "ok": resp.status_code < 400,
                "status_code": resp.status_code,
                "data": self._json_or_text(resp),
            }
        return bundle
