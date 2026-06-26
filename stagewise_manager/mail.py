import html
import imaplib
import random
import re
import time
from datetime import datetime, timezone
from email import message_from_bytes
from email import message_from_string
from email.utils import getaddresses, parsedate_to_datetime
from email.policy import default as email_policy

import requests

from .config import build_requests_verify, split_domains


ADJECTIVES = [
    "brisk", "calm", "clear", "cool", "crisp", "deep", "fair", "fast",
    "flat", "glad", "green", "hot", "keen", "kind", "lazy", "light",
    "mild", "neat", "proud", "pure", "quick", "quiet", "rare", "raw",
    "safe", "sharp", "smart", "snug", "soft", "still", "sunny", "swift",
]
NOUNS = [
    "ant", "ape", "bat", "bay", "bee", "cloud", "cove", "dell", "dew",
    "dusk", "elm", "field", "flame", "fog", "frost", "gem", "glen",
    "grove", "hare", "ice", "ivy", "jade", "maple", "mesa", "mole",
    "moon", "moss", "onyx", "peak", "pine", "pond", "rain", "ram",
    "river", "shade", "sky", "snow", "star", "stone", "sun", "trail",
    "wolf", "yak", "zinc",
]

TRANSIENT_REQUEST_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.SSLError,
)


def generate_local_name():
    return f"{random.choice(ADJECTIVES)}{random.choice(NOUNS)}{random.randint(10, 9999)}"


def configured_mail_source(root_config):
    nested = (root_config or {}).get("mail") or {}
    return str((root_config or {}).get("mail_source") or nested.get("source") or "cloudflare_temp_email").strip()


def build_mail_client(root_config):
    source = configured_mail_source(root_config)
    if source == "imap_qq":
        return ImapQQMailClient((root_config or {}).get("imap_qq_mail") or {}, root_config=root_config)
    if source == "cloudflare_temp_email":
        return CloudflareTempEmailClient((root_config or {}).get("cloudflare_temp_email") or {}, root_config=root_config)
    raise RuntimeError(f"未知邮箱来源: {source}")


def config_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return bool(default)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def transient_retry_count(root_config, key, default):
    runtime = (root_config or {}).get("runtime") or {}
    try:
        return max(0, int(runtime.get(key, default)))
    except (TypeError, ValueError):
        return int(default)


def normalize_mail_text(message):
    parts = []
    raw = message.get("raw")
    if raw:
        parts.append(extract_raw_mail_text(str(raw)))
    for key in ("subject", "text", "html", "body", "content"):
        value = message.get(key)
        if isinstance(value, list):
            value = "\n".join(str(item) for item in value)
        if value:
            parts.append(str(value))
    text = "\n".join(parts)
    text = re.sub(r"<[^>]+>", " ", html.unescape(text))
    return re.sub(r"\s+", " ", text).strip()


def extract_raw_mail_text(raw):
    try:
        parsed = message_from_string(raw, policy=email_policy)
    except Exception:
        return raw

    payloads = []
    if parsed.is_multipart():
        for part in parsed.walk():
            content_type = part.get_content_type()
            if content_type not in ("text/plain", "text/html"):
                continue
            try:
                payloads.append(part.get_content())
            except Exception:
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    payloads.append(payload.decode(part.get_content_charset() or "utf-8", errors="ignore"))
    else:
        try:
            payloads.append(parsed.get_content())
        except Exception:
            payloads.append(raw)
    return "\n".join(str(item) for item in payloads if item)


def extract_otp(message):
    text = normalize_mail_text(message)
    preferred_patterns = [
        r"(?:code|verification code|验证码)[^\d]{0,80}(\d{6})(?!\d)",
        r"(\d{6})(?!\d)[^\n\r]{0,80}(?:code|verification code|验证码)",
    ]
    for pattern in preferred_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    candidates = re.findall(r"(?<![\d-])(\d{6})(?![\d-])", text)
    return candidates[0] if candidates else None


def _parse_raw_message(message):
    raw = message.get("raw")
    if not raw:
        return None
    try:
        return message_from_string(str(raw), policy=email_policy)
    except Exception:
        return None


def message_recipients(message):
    values = []
    for key in ("address", "to", "recipient", "recipients", "delivered_to"):
        value = message.get(key)
        if isinstance(value, list):
            values.extend(str(item) for item in value)
        elif value:
            values.append(str(value))
    parsed = _parse_raw_message(message)
    if parsed:
        for key in ("to", "delivered-to", "x-original-to"):
            values.extend(parsed.get_all(key, []))
    return [addr.casefold() for _, addr in getaddresses(values) if addr]


def message_sender_text(message):
    values = []
    for key in ("source", "from", "sender", "return_path", "subject"):
        value = message.get(key)
        if value:
            values.append(str(value))
    parsed = _parse_raw_message(message)
    if parsed:
        for key in ("from", "sender", "return-path", "subject"):
            values.extend(parsed.get_all(key, []))
    return " ".join(values).casefold()


def message_timestamp(message):
    for key in ("created_at", "createdAt", "date", "received_at", "receivedAt"):
        value = message.get(key)
        if not value:
            continue
        text = str(value).strip()
        try:
            if text.isdigit():
                raw = int(text)
                if raw > 10_000_000_000:
                    raw = raw / 1000
                return float(raw)
            normalized = text.replace("Z", "+00:00")
            try:
                dt = datetime.fromisoformat(normalized)
            except ValueError:
                dt = parsedate_to_datetime(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            continue

    parsed = _parse_raw_message(message)
    if parsed:
        try:
            dt = parsedate_to_datetime(parsed.get("date"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return None
    return None


def is_stagewise_message(message):
    sender = message_sender_text(message)
    if "stagewise" in sender:
        return True
    return "stagewise" in normalize_mail_text(message).casefold()


def otp_message_skip_reason(message, expected_address=None, sent_after=None):
    if expected_address:
        recipients = message_recipients(message)
        if recipients and expected_address.casefold() not in recipients:
            return f"收件人不匹配: {','.join(recipients)}"
    if not is_stagewise_message(message):
        return "来源不是 stagewise"
    if sent_after:
        created_at = message_timestamp(message)
        if created_at and created_at < float(sent_after) - 30:
            return "早于本次 OTP 发送"
    return ""


class CloudflareTempEmailClient:
    def __init__(self, config, root_config=None):
        self.config = config
        self.root_config = root_config or {}
        self.api_base = str(config.get("cf_mail_api_base") or "").rstrip("/")
        self.admin_auth = str(
            config.get("cf_mail_admin_password") or config.get("cf_mail_jwt_secret") or ""
        )
        self.domains = split_domains(config.get("cf_mail_domain"))
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.verify = build_requests_verify(self.root_config)

    def _require_config(self):
        if not self.api_base:
            raise RuntimeError("cf_mail_api_base 未配置")
        if not self.admin_auth:
            raise RuntimeError("cf_mail_admin_password 未配置")
        if not self.domains:
            raise RuntimeError("cf_mail_domain 未配置")

    def create_address(self, logger=None, stop_event=None):
        self._require_config()
        for _ in range(5):
            name = generate_local_name()
            domain = random.choice(self.domains)
            address = f"{name}@{domain}"
            retries = transient_retry_count(self.root_config, "mail_network_retries", 3)
            for attempt in range(1, retries + 2):
                if stop_event and stop_event.is_set():
                    raise RuntimeError("任务已停止")
                try:
                    resp = self.session.post(
                        f"{self.api_base}/admin/new_address",
                        json={"enablePrefix": False, "name": name, "domain": domain},
                        headers={"x-admin-auth": self.admin_auth},
                        timeout=120,
                    )
                    break
                except TRANSIENT_REQUEST_ERRORS as exc:
                    if attempt > retries:
                        raise RuntimeError(f"创建邮箱网络错误，已重试 {retries} 次: {exc}") from exc
                    if logger:
                        logger(f"创建邮箱网络错误，第 {attempt}/{retries} 次重试: {exc}")
                    wait_seconds = min(10, attempt * 2)
                    if stop_event:
                        if stop_event.wait(wait_seconds):
                            raise RuntimeError("任务已停止") from exc
                    else:
                        time.sleep(wait_seconds)
            if resp.status_code == 200:
                data = resp.json()
                jwt_token = data.get("jwt")
                if not jwt_token:
                    raise RuntimeError(f"创建邮箱未返回 JWT: {resp.text[:200]}")
                return {
                    "email": data.get("address") or address,
                    "mail_token": jwt_token,
                    "email_password": "",
                }
            if resp.status_code == 400 and "already exists" in resp.text:
                continue
            raise RuntimeError(f"创建邮箱失败: HTTP {resp.status_code} {resp.text[:200]}")
        raise RuntimeError("创建邮箱失败: 地址连续碰撞")

    def reconnect_address(self, email):
        self._require_config()
        local_name, _, domain = str(email).partition("@")
        if not local_name or not domain:
            raise RuntimeError("邮箱格式无效")
        resp = self.session.post(
            f"{self.api_base}/admin/new_address",
            json={"enablePrefix": False, "name": local_name, "domain": domain},
            headers={"x-admin-auth": self.admin_auth},
            timeout=45,
        )
        token = resp.json().get("jwt") if resp.status_code == 200 else None
        if not token:
            resp = self.session.post(
                f"{self.api_base}/admin/address_jwt",
                json={"address": email},
                headers={"x-admin-auth": self.admin_auth},
                timeout=45,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"重连邮箱失败: HTTP {resp.status_code} {resp.text[:200]}")
            token = resp.json().get("jwt")
        if not token:
            raise RuntimeError("重连邮箱未返回 JWT")
        return token

    def list_messages(self, mail_token):
        resp = self.session.get(
            f"{self.api_base}/api/mails",
            params={"limit": 20, "offset": 0},
            headers={"Authorization": f"Bearer {mail_token}"},
            timeout=120,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if isinstance(data, dict):
            for key in ("results", "items", "mails", "data"):
                if isinstance(data.get(key), list):
                    return data[key]
        return data if isinstance(data, list) else []

    def get_message(self, mail_token, message_id):
        msg_id = str(message_id or "").strip()
        if msg_id.startswith("/messages/"):
            msg_id = msg_id.split("/")[-1]
        resp = self.session.get(
            f"{self.api_base}/api/mails/{msg_id}",
            headers={"Authorization": f"Bearer {mail_token}"},
            timeout=120,
        )
        if resp.status_code != 200:
            return None
        return resp.json()

    def wait_for_otp(
        self,
        mail_token,
        timeout_seconds=120,
        poll_interval=5,
        logger=None,
        expected_address=None,
        sent_after=None,
        stop_event=None,
    ):
        deadline = time.time() + int(timeout_seconds)
        seen = set()
        poll_count = 0
        mail_label = expected_address or "(unknown)"
        while time.time() < deadline:
            if stop_event and stop_event.is_set():
                if logger:
                    logger(f"[邮箱 {mail_label}] 已停止等待 OTP")
                return None
            poll_count += 1
            messages = self.list_messages(mail_token)
            remaining = max(0, int(deadline - time.time()))
            if logger:
                logger(f"[邮箱 {mail_label}] 第 {poll_count} 次检查，看到 {len(messages)} 封邮件，剩余 {remaining} 秒")
            for item in messages:
                message_id = item.get("id") or item.get("message_id") or item.get("uid")
                detail = self.get_message(mail_token, message_id) if message_id else None
                if not isinstance(detail, dict):
                    detail = item
                if not isinstance(detail, dict):
                    if logger:
                        logger(f"[邮箱 {mail_label}] 跳过异常邮件项: {type(item).__name__}")
                    continue
                skip_reason = otp_message_skip_reason(
                    detail,
                    expected_address=expected_address,
                    sent_after=sent_after,
                )
                if skip_reason:
                    if logger:
                        subject = detail.get("subject") or item.get("subject") or "(无主题)"
                        logger(f"[邮箱 {mail_label}] 跳过邮件: {skip_reason} | {subject}")
                    continue
                key = str(message_id or normalize_mail_text(detail)[:80])
                if key in seen:
                    continue
                seen.add(key)
                otp = extract_otp(detail)
                if otp:
                    if logger:
                        logger(f"[邮箱 {mail_label}] 已提取 OTP: {otp}")
                    return otp
                if logger:
                    subject = detail.get("subject") or item.get("subject") or "(无主题)"
                    keys = ",".join(str(k) for k in detail.keys())
                    logger(f"[邮箱 {mail_label}] 邮件无 OTP: {subject} | 字段: {keys}")
            wait_seconds = max(1, int(poll_interval))
            if stop_event:
                if stop_event.wait(wait_seconds):
                    if logger:
                        logger(f"[邮箱 {mail_label}] 已停止等待 OTP")
                    return None
            else:
                time.sleep(wait_seconds)
        return None


class ImapQQMailClient:
    def __init__(self, config, root_config=None):
        self.config = config or {}
        self.root_config = root_config or {}
        self.host = str(self.config.get("imap_host") or "imap.qq.com").strip()
        self.port = int(self.config.get("imap_port") or 993)
        self.use_ssl = config_bool(self.config.get("imap_ssl"), True)
        self.username = str(self.config.get("username") or "").strip()
        self.password = str(self.config.get("password") or "")
        self.domain = str(self.config.get("mail_domain") or "").strip().lstrip("@")
        self.address_mode = str(self.config.get("address_mode") or "catch_all").strip()
        self.fixed_address = str(self.config.get("fixed_address") or "").strip()
        self.local_prefix = re.sub(r"[^a-zA-Z0-9._+-]+", "", str(self.config.get("local_prefix") or "stagewise"))
        self.folder = str(self.config.get("folder") or "INBOX").strip() or "INBOX"
        self.max_messages = max(1, int(self.config.get("max_messages") or 1))
        self.strict_recipient_match = config_bool(self.config.get("strict_recipient_match"), False)

    def _require_config(self):
        if not self.host:
            raise RuntimeError("IMAP host 未配置")
        if not self.username:
            raise RuntimeError("QQ邮箱账号未配置")
        if not self.password:
            raise RuntimeError("QQ邮箱 IMAP 授权码未配置")
        if self.address_mode == "fixed":
            if not self.fixed_address:
                raise RuntimeError("固定收件邮箱未配置")
            return
        if not self.domain:
            raise RuntimeError("域名邮箱域名未配置")

    def _connect(self):
        self._require_config()
        client = imaplib.IMAP4_SSL(self.host, self.port) if self.use_ssl else imaplib.IMAP4(self.host, self.port)
        try:
            client.login(self.username, self.password)
        except imaplib.IMAP4.error as exc:
            hint = ""
            if self.username.endswith("@qq.com") and "exmail.qq.com" in self.host:
                hint = "；QQ 个人邮箱请使用 imap.qq.com，腾讯企业/域名邮箱才使用 imap.exmail.qq.com"
            raise RuntimeError(f"IMAP 登录失败{hint}: {exc}") from exc
        return client

    def _select_folder(self, client):
        status, _ = client.select(self.folder, readonly=True)
        if status != "OK":
            raise RuntimeError(f"打开 IMAP 文件夹失败: {self.folder}")

    def create_address(self, logger=None, stop_event=None):
        self._require_config()
        if stop_event and stop_event.is_set():
            raise RuntimeError("任务已停止")
        if self.address_mode == "fixed":
            address = self.fixed_address
        else:
            local = f"{self.local_prefix}{generate_local_name()}{random.randint(1000, 999999)}"
            address = f"{local}@{self.domain}"
        if logger:
            logger(f"使用 IMAP QQ 邮箱接收 {address} 的验证码")
        return {
            "email": address,
            "mail_token": address,
            "email_password": "",
            "mail_source": "imap_qq",
        }

    def reconnect_address(self, email):
        self._require_config()
        return str(email or "")

    def list_messages(self, mail_token):
        client = None
        try:
            client = self._connect()
            self._select_folder(client)
            status, data = client.search(None, "ALL")
            if status != "OK" or not data:
                return []
            ids = data[0].split()[-self.max_messages:]
            messages = []
            for msg_id in reversed(ids):
                status, fetched = client.fetch(msg_id, "(RFC822)")
                if status != "OK" or not fetched:
                    continue
                raw_bytes = None
                for item in fetched:
                    if isinstance(item, tuple) and item[1]:
                        raw_bytes = item[1]
                        break
                if not raw_bytes:
                    continue
                parsed = message_from_bytes(raw_bytes, policy=email_policy)
                raw_text = raw_bytes.decode(parsed.get_content_charset() or "utf-8", errors="ignore")
                messages.append({
                    "id": msg_id.decode("ascii", errors="ignore"),
                    "raw": raw_text,
                    "subject": parsed.get("subject", ""),
                    "from": parsed.get("from", ""),
                    "to": parsed.get("to", ""),
                    "delivered_to": parsed.get("delivered-to", ""),
                    "date": parsed.get("date", ""),
                })
            return messages
        finally:
            if client:
                try:
                    client.close()
                except Exception:
                    pass
                try:
                    client.logout()
                except Exception:
                    pass

    def get_message(self, mail_token, message_id):
        return None

    def wait_for_otp(
        self,
        mail_token,
        timeout_seconds=120,
        poll_interval=5,
        logger=None,
        expected_address=None,
        sent_after=None,
        stop_event=None,
    ):
        deadline = time.time() + int(timeout_seconds)
        seen = set()
        poll_count = 0
        mail_label = expected_address or str(mail_token or "(unknown)")
        while time.time() < deadline:
            if stop_event and stop_event.is_set():
                if logger:
                    logger(f"[邮箱 {mail_label}] 已停止等待 OTP")
                return None
            poll_count += 1
            try:
                messages = self.list_messages(mail_token)
            except Exception as exc:
                messages = []
                if logger:
                    logger(f"[邮箱 {mail_label}] IMAP 拉取失败: {exc}")
            remaining = max(0, int(deadline - time.time()))
            if logger:
                logger(f"[邮箱 {mail_label}] 第 {poll_count} 次检查，看到 {len(messages)} 封邮件，剩余 {remaining} 秒")
            for item in messages:
                if not isinstance(item, dict):
                    continue
                skip_reason = otp_message_skip_reason(
                    item,
                    expected_address=expected_address,
                    sent_after=sent_after,
                )
                if skip_reason:
                    if logger:
                        logger(f"[邮箱 {mail_label}] 跳过邮件: {skip_reason} | {item.get('subject') or '(无主题)'}")
                    continue
                key = str(item.get("id") or normalize_mail_text(item)[:80])
                if key in seen:
                    continue
                seen.add(key)
                otp = extract_otp(item)
                if otp:
                    if logger:
                        logger(f"[邮箱 {mail_label}] 已提取 OTP: {otp}")
                    return otp
                if logger:
                    logger(f"[邮箱 {mail_label}] 邮件无 OTP: {item.get('subject') or '(无主题)'}")
            wait_seconds = max(1, int(poll_interval))
            if stop_event:
                if stop_event.wait(wait_seconds):
                    if logger:
                        logger(f"[邮箱 {mail_label}] 已停止等待 OTP")
                    return None
            else:
                time.sleep(wait_seconds)
        return None
