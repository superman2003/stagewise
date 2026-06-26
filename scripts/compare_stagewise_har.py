import argparse
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit


SENSITIVE_RE = re.compile(
    r"(token|cookie|authorization|captcha|visitor|password|secret|session|otp|code)",
    re.I,
)


INTERESTING_PATHS = (
    "/v1/auth/email-otp/send-verification-otp",
    "/v1/auth/sign-in/email-otp",
    "/v1/auth",
    "/session",
    "/usage",
)


def load_har(path):
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def headers_to_dict(headers):
    result = {}
    for item in headers or []:
        name = str(item.get("name") or "").lower()
        if not name:
            continue
        result[name] = str(item.get("value") or "")
    return result


def redact_value(key, value):
    text = "" if value is None else str(value)
    if SENSITIVE_RE.search(str(key)):
        if not text:
            return ""
        return f"<redacted:{len(text)}>"
    if len(text) > 180:
        return text[:180] + f"...<len={len(text)}>"
    return text


def normalize_body(text):
    if not text:
        return {}
    try:
        data = json.loads(text)
    except Exception:
        return {"_raw": redact_value("_raw", text)}
    if isinstance(data, dict):
        return {key: redact_value(key, value) for key, value in sorted(data.items())}
    return {"_json": redact_value("_json", data)}


def path_matches(url):
    path = urlsplit(url).path
    return any(item in path for item in INTERESTING_PATHS)


def collect_entries(har):
    result = []
    for entry in (har.get("log") or {}).get("entries") or []:
        request = entry.get("request") or {}
        response = entry.get("response") or {}
        url = request.get("url") or ""
        if not path_matches(url):
            continue
        req_headers = headers_to_dict(request.get("headers"))
        res_headers = headers_to_dict(response.get("headers"))
        post_data = (request.get("postData") or {}).get("text") or ""
        response_text = ((response.get("content") or {}).get("text") or "")
        item = {
            "method": request.get("method"),
            "url": url,
            "path": urlsplit(url).path,
            "query": dict(parse_qsl(urlsplit(url).query)),
            "status": response.get("status"),
            "status_text": response.get("statusText"),
            "request_headers": {
                key: redact_value(key, req_headers.get(key))
                for key in sorted(req_headers)
                if key
                in {
                    "accept",
                    "accept-language",
                    "authorization",
                    "content-type",
                    "cookie",
                    "origin",
                    "referer",
                    "sec-ch-ua",
                    "sec-ch-ua-mobile",
                    "sec-ch-ua-platform",
                    "user-agent",
                    "x-captcha-response",
                    "x-visitor-id",
                    "x-request-id",
                }
            },
            "request_body": normalize_body(post_data),
            "response_headers": {
                key: redact_value(key, res_headers.get(key))
                for key in sorted(res_headers)
                if key
                in {
                    "cf-cache-status",
                    "cf-ray",
                    "content-type",
                    "server",
                    "set-auth-token",
                    "set-cookie",
                    "x-request-id",
                }
            },
            "response_body": normalize_body(response_text),
        }
        result.append(item)
    return result


def summarize(label, entries):
    print(f"\n## {label}")
    if not entries:
        print("No interesting Stagewise auth entries found.")
        return
    for index, item in enumerate(entries, 1):
        print(f"\n[{index}] {item['method']} {item['path']} -> {item['status']} {item.get('status_text') or ''}")
        if item["request_body"]:
            print(f"  request_body: {json.dumps(item['request_body'], ensure_ascii=False)}")
        if item["response_body"]:
            print(f"  response_body: {json.dumps(item['response_body'], ensure_ascii=False)}")
        for key in ("user-agent", "sec-ch-ua", "sec-ch-ua-platform", "accept-language", "referer"):
            value = item["request_headers"].get(key)
            if value:
                print(f"  {key}: {value}")
        for key in ("x-captcha-response", "x-visitor-id", "x-request-id"):
            value = item["request_headers"].get(key)
            if value:
                print(f"  {key}: {value}")


def compare_entries(left_label, left_entries, right_label, right_entries):
    print(f"\n## Diff Hints: {left_label} vs {right_label}")
    pairs = []
    for left in left_entries:
        for right in right_entries:
            if left["method"] == right["method"] and left["path"] == right["path"]:
                pairs.append((left, right))
                break
    if not pairs:
        print("No same endpoint pairs found.")
        return
    for left, right in pairs:
        print(f"\nEndpoint {left['method']} {left['path']}: {left['status']} vs {right['status']}")
        for section in ("request_headers", "request_body", "response_body"):
            left_map = left.get(section) or {}
            right_map = right.get(section) or {}
            keys = sorted(set(left_map) | set(right_map))
            diffs = []
            for key in keys:
                if left_map.get(key) != right_map.get(key):
                    diffs.append((key, left_map.get(key), right_map.get(key)))
            if diffs:
                print(f"  {section}:")
                for key, left_value, right_value in diffs[:20]:
                    print(f"    {key}: {left_value!r} <> {right_value!r}")


def main():
    parser = argparse.ArgumentParser(description="Compare Stagewise auth requests inside HAR files.")
    parser.add_argument("har", nargs="+", help="One or more HAR files")
    args = parser.parse_args()

    all_entries = []
    for har_path in args.har:
        path = Path(har_path)
        entries = collect_entries(load_har(path))
        all_entries.append((path.name, entries))
        summarize(path.name, entries)

    if len(all_entries) >= 2:
        compare_entries(all_entries[0][0], all_entries[0][1], all_entries[1][0], all_entries[1][1])


if __name__ == "__main__":
    main()
