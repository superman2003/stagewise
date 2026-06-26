import json
import os
from copy import deepcopy

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

BROWSER_EXECUTABLE_ENV_KEYS = (
    "STAGEWISE_BROWSER_EXECUTABLE_PATH",
    "CAMOUFOX_EXECUTABLE_PATH",
)


DEFAULT_CONFIG = {
    "mail_source": "cloudflare_temp_email",
    "cloudflare_temp_email": {
        "cf_mail_api_base": "",
        "cf_mail_domain": "",
        "cf_mail_admin_password": "",
        "cf_mail_jwt_secret": "",
    },
    "imap_qq_mail": {
        "imap_host": "imap.qq.com",
        "imap_port": 993,
        "imap_ssl": True,
        "username": "",
        "password": "",
        "mail_domain": "",
        "address_mode": "catch_all",
        "fixed_address": "",
        "local_prefix": "stagewise",
        "folder": "INBOX",
        "max_messages": 10,
        "strict_recipient_match": True,
    },
    "stagewise": {
        "api_base": "https://api.stagewise.io",
        "llm_base": "https://llm.stagewise.io",
        "console_origin": "https://console.stagewise.io",
        "randomize_fingerprint": True,
        "otp_send_mode": "api",
        "browser_launch_mode": "cdp_chrome",
        "browser_headless": True,
        "browser_channel": "chrome",
        "browser_profile_mode": "guest_default",
        "browser_executable_path": "",
        "browser_user_data_dir": "",
        "camoufox_humanize": True,
        "camoufox_geoip": False,
        "camoufox_os": "windows",
        "camoufox_disable_coop": False,
        "browser_otp_url": "https://console.stagewise.io/",
        "browser_timeout_seconds": 90,
        "browser_slow_mo_ms": 0,
        "browser_keep_open_on_error": False,
        "captcha_response": "",
        "user_agent": "",
        "accept_language": "",
        "sec_ch_ua": "",
        "sec_ch_ua_mobile": "",
        "sec_ch_ua_platform": "",
        "visitor_id": "",
        "referer": "",
        "dnt": "",
        "priority": "",
        "auth_transport": "cookie",
        "auth_cookie_name": "__Secure-stagewise-auth.session_token",
        "request_timeout": 45,
    },
    "runtime": {
        "otp_wait_seconds": 120,
        "otp_initial_delay_seconds": 6,
        "otp_poll_interval": 5,
        "otp_resend_retries": 2,
        "mail_network_retries": 3,
        "default_workers": 2,
    },
    "network": {
        "proxy_url": "",
        "verify_tls": True,
    },
    "api": {
        "enabled": True,
        "api_key": "",
        "upstream_auth_transport": "bearer",
        "account_strategy": "round_robin",
        "default_model": "gpt-5.4-mini",
        "logging": {
            "enabled": True,
            "record_request": False,
            "record_response": False,
            "record_error": True,
            "preview_max_chars": 600,
            "max_entries": 1000,
        },
        "models": [
            "glm-5v-turbo",
            "minimax-m3",
            "minimax-m2.7",
            "MiniMax-M2",
            "mimo-v2.5-pro",
            "mimo-v2.5",
            "deepseek-v4-pro",
            "deepseek-v4-flash",
            "glm-5.2",
            "glm-5.1",
            "gemini-3-flash-preview",
            "claude-haiku-4.5",
            "gemini-3.1-flash-lite",
            "gpt-5.4-nano",
            "qwen3-32b",
            "qwen3-coder-30b-a3b-instruct",
            "kimi-k2.6",
            "kimi-k2.5",
            "gpt-5.3-chat",
            "gpt-5.4-mini",
            "gemini-3.5-flash",
            "gemini-3.1-pro-preview",
            "gpt-5.3-codex",
            "claude-sonnet-4.6",
            "kimi-k2.7-code",
        ],
    },
}


def deep_merge(base, override):
    result = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def read_config():
    if not os.path.exists(CONFIG_PATH):
        write_config(DEFAULT_CONFIG)
        return apply_env_overrides(deepcopy(DEFAULT_CONFIG))
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
    except Exception:
        raw = {}
    return apply_env_overrides(deep_merge(DEFAULT_CONFIG, raw))


def write_config(config):
    merged = deep_merge(DEFAULT_CONFIG, config or {})
    normalize_config(merged)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    return merged


def normalize_config(config):
    stagewise = (config or {}).setdefault("stagewise", {})
    launch_mode = str(stagewise.get("browser_launch_mode") or "").strip()
    if not launch_mode:
        executable_path = str(stagewise.get("browser_executable_path") or "").lower()
        stagewise["browser_launch_mode"] = "camoufox" if "camoufox" in executable_path else "cdp_chrome"
    return config


def first_env_value(keys):
    for key in keys:
        value = str(os.environ.get(key) or "").strip()
        if value:
            return value
    return ""


def configured_browser_executable_path(stagewise_config):
    configured = str((stagewise_config or {}).get("browser_executable_path") or "").strip()
    return configured or first_env_value(BROWSER_EXECUTABLE_ENV_KEYS)


def apply_env_overrides(config):
    merged = deepcopy(config or {})
    executable_path = first_env_value(BROWSER_EXECUTABLE_ENV_KEYS)
    if executable_path:
        merged.setdefault("stagewise", {})["browser_executable_path"] = executable_path
    return merged


def split_domains(value):
    raw = str(value or "").replace("，", ",")
    return [item.strip() for item in raw.split(",") if item.strip()]


def build_requests_proxies(config):
    proxy_url = str((config.get("network") or {}).get("proxy_url") or "").strip()
    if not proxy_url:
        return None
    return {
        "http": proxy_url,
        "https": proxy_url,
    }


def build_requests_verify(config):
    network = config.get("network") or {}
    return bool(network.get("verify_tls", True))
