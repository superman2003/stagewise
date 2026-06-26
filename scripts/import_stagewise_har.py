import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from stagewise_manager.config import read_config, write_config


OTP_PATH = "/v1/auth/email-otp/send-verification-otp"
FINGERPRINT_HEADERS = {
    "user-agent": "user_agent",
    "accept-language": "accept_language",
    "sec-ch-ua": "sec_ch_ua",
    "sec-ch-ua-mobile": "sec_ch_ua_mobile",
    "sec-ch-ua-platform": "sec_ch_ua_platform",
    "x-visitor-id": "visitor_id",
    "referer": "referer",
    "dnt": "dnt",
    "priority": "priority",
}


def header_map(request):
    return {
        str(item.get("name") or "").lower(): str(item.get("value") or "")
        for item in request.get("headers") or []
    }


def find_otp_request(har):
    entries = ((har.get("log") or {}).get("entries") or [])
    candidates = []
    for entry in entries:
        request = entry.get("request") or {}
        response = entry.get("response") or {}
        url = str(request.get("url") or "")
        if OTP_PATH not in url:
            continue
        if str(request.get("method") or "").upper() != "POST":
            continue
        headers = header_map(request)
        candidates.append((response.get("status") == 200, headers.get("x-captcha-response"), entry))
    candidates.sort(key=lambda item: (bool(item[0]), bool(item[1])), reverse=True)
    return candidates[0][2] if candidates else None


def import_har(path):
    har = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    entry = find_otp_request(har)
    if not entry:
        raise RuntimeError(f"未找到 {OTP_PATH} 的 POST 请求")

    request = entry.get("request") or {}
    headers = header_map(request)
    captcha_response = headers.get("x-captcha-response", "")
    if not captcha_response:
        raise RuntimeError("找到 OTP 请求，但没有 x-captcha-response")

    config = read_config()
    stagewise = config.setdefault("stagewise", {})
    stagewise["captcha_response"] = captcha_response
    stagewise["randomize_fingerprint"] = False
    for header_name, config_key in FINGERPRINT_HEADERS.items():
        if headers.get(header_name):
            stagewise[config_key] = headers[header_name]
    write_config(config)
    return {
        "captcha_response_length": len(captcha_response),
        "fingerprint_fields": [
            config_key
            for header_name, config_key in FINGERPRINT_HEADERS.items()
            if headers.get(header_name)
        ],
    }


def main():
    parser = argparse.ArgumentParser(description="Import Stagewise OTP CAPTCHA headers from a browser HAR file.")
    parser.add_argument("har", nargs="?", default="console.stagewise.io.har")
    args = parser.parse_args()
    result = import_har(args.har)
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
