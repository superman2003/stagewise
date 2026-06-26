import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait

from .config import read_config
from .mail import build_mail_client
from .stagewise import StagewiseClient
from .storage import append_log, now_iso, read_accounts, update_account, upsert_account


class JobState:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.stop_event = threading.Event()
        self.kind = ""
        self.total = 0
        self.done = 0
        self.success = 0
        self.failed = 0
        self.error = ""
        self.started_at = None
        self.finished_at = None

    def snapshot(self):
        with self.lock:
            return {
                "running": self.running,
                "kind": self.kind,
                "total": self.total,
                "done": self.done,
                "success": self.success,
                "failed": self.failed,
                "error": self.error,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
            }

    def start(self, kind, total):
        with self.lock:
            if self.running:
                raise RuntimeError("已有任务正在运行")
            self.running = True
            self.stop_event.clear()
            self.kind = kind
            self.total = int(total)
            self.done = 0
            self.success = 0
            self.failed = 0
            self.error = ""
            self.started_at = now_iso()
            self.finished_at = None

    def tick(self, ok):
        with self.lock:
            self.done += 1
            if ok:
                self.success += 1
            else:
                self.failed += 1

    def finish(self, error=""):
        with self.lock:
            self.running = False
            self.error = error
            self.finished_at = now_iso()


STATE = JobState()


def _runtime_config(config):
    runtime = config.get("runtime") or {}
    return {
        "otp_wait_seconds": int(runtime.get("otp_wait_seconds") or 120),
        "otp_initial_delay_seconds": max(0, int(runtime.get("otp_initial_delay_seconds") or 0)),
        "otp_poll_interval": int(runtime.get("otp_poll_interval") or 5),
        "otp_resend_retries": max(0, int(runtime.get("otp_resend_retries") or 0)),
    }


def request_otp_with_retries(mail_client, stagewise, mail_info, email, runtime, log, stop_event):
    total_attempts = 1 + int(runtime["otp_resend_retries"])
    for attempt in range(1, total_attempts + 1):
        if stop_event.is_set():
            raise RuntimeError("任务已停止")

        otp_sent_after = time.time()
        try:
            stagewise.send_otp(email, logger=log, stop_event=stop_event)
        except Exception as exc:
            stagewise.close_browser_otp_session()
            if attempt < total_attempts and not stop_event.is_set():
                log(f"发送 OTP 失败，已关闭浏览器窗口，准备重试（第 {attempt}/{total_attempts} 轮）: {exc}")
                continue
            raise
        log(f"已向 {email} 发送 stagewise OTP（第 {attempt}/{total_attempts} 轮）")
        if stop_event.is_set():
            raise RuntimeError("任务已停止")

        initial_delay = int(runtime.get("otp_initial_delay_seconds") or 0)
        if initial_delay > 0:
            log(f"发码后等待 {initial_delay} 秒再检查最新邮件")
            if stop_event.wait(initial_delay):
                raise RuntimeError("任务已停止")

        otp = mail_client.wait_for_otp(
            mail_info["mail_token"],
            timeout_seconds=runtime["otp_wait_seconds"],
            poll_interval=runtime["otp_poll_interval"],
            logger=log,
            expected_address=email,
            sent_after=otp_sent_after,
            stop_event=stop_event,
        )
        if stop_event.is_set():
            raise RuntimeError("任务已停止")
        if otp:
            return otp, attempt, total_attempts
        if attempt < total_attempts:
            log(f"未收到 {email} 的 OTP，使用同一邮箱重新发送")
    return None, total_attempts, total_attempts


def sign_in_with_otp_retries(mail_client, stagewise, mail_info, email, runtime, log, stop_event):
    total_attempts = 1 + int(runtime["otp_resend_retries"])
    for attempt in range(1, total_attempts + 1):
        if stop_event.is_set():
            raise RuntimeError("任务已停止")

        otp_sent_after = time.time()
        try:
            stagewise.send_otp(email, logger=log, stop_event=stop_event)
        except Exception as exc:
            stagewise.close_browser_otp_session()
            if attempt < total_attempts and not stop_event.is_set():
                log(f"发送 OTP 失败，已关闭浏览器窗口，准备重试（第 {attempt}/{total_attempts} 轮）: {exc}")
                continue
            raise
        log(f"已向 {email} 发送 stagewise OTP（第 {attempt}/{total_attempts} 轮）")

        initial_delay = int(runtime.get("otp_initial_delay_seconds") or 0)
        if initial_delay > 0:
            log(f"发码后等待 {initial_delay} 秒再检查最新邮件")
            if stop_event.wait(initial_delay):
                raise RuntimeError("任务已停止")

        otp = mail_client.wait_for_otp(
            mail_info["mail_token"],
            timeout_seconds=runtime["otp_wait_seconds"],
            poll_interval=runtime["otp_poll_interval"],
            logger=log,
            expected_address=email,
            sent_after=otp_sent_after,
            stop_event=stop_event,
        )
        if stop_event.is_set():
            raise RuntimeError("任务已停止")
        if not otp:
            stagewise.close_browser_otp_session()
            if attempt < total_attempts:
                log(f"未收到 {email} 的 OTP，使用同一邮箱重新发送")
                continue
            raise RuntimeError("等待 OTP 超时")

        log(f"收到 {email} 的 OTP {otp}")
        try:
            sign_in = stagewise.sign_in_with_otp(email, otp)
            stagewise.close_browser_otp_session()
            return otp, sign_in
        except Exception as exc:
            text = str(exc)
            if "INVALID_OTP" in text or "Invalid OTP" in text:
                stagewise.close_browser_otp_session(force=True)
                if attempt < total_attempts:
                    log(f"OTP {otp} 已失效或不是本轮最新验证码，使用同一邮箱重新发送")
                    continue
            stagewise.close_browser_otp_session(force=True)
            raise
    raise RuntimeError("等待 OTP 超时")


def register_one(index):
    started_at = time.monotonic()
    email = "(未创建)"

    def log(message):
        elapsed = time.monotonic() - started_at
        append_log(f"[注册 {index}] [{email}] {message}，用时 {elapsed:.1f}s")

    try:
        config = read_config()
        mail_client = build_mail_client(config)
        stagewise = StagewiseClient(config["stagewise"], root_config=config)
        runtime = _runtime_config(config)

        if STATE.stop_event.is_set():
            raise RuntimeError("任务已停止")

        mail_info = mail_client.create_address(logger=log, stop_event=STATE.stop_event)
        email = mail_info["email"]
        log("创建邮箱")

        otp = request_otp_with_retries(
            mail_client,
            stagewise,
            mail_info,
            email,
            runtime,
            log,
            STATE.stop_event,
        )
        if not otp:
            raise RuntimeError("等待 OTP 超时")
        log(f"收到 {email} 的 OTP {otp}")

        sign_in = stagewise.sign_in_with_otp(email, otp)
        auth_token = sign_in.get("auth_token")
        if not auth_token:
            raise RuntimeError("登录成功但响应未返回 set-auth-token")
        session_cookie = sign_in.get("session_cookie") or auth_token

        session = stagewise.get_session(session_cookie)
        usage = stagewise.get_usage_bundle(session_cookie)
        account = {
            **mail_info,
            "auth_token": auth_token,
            "session_cookie": session_cookie,
            "session_token": session_cookie.split(".", 1)[0],
            "session": session,
            "last_usage": usage,
            "last_login_at": now_iso(),
            "last_usage_at": now_iso(),
            "last_error": "",
            "disabled": False,
        }
        upsert_account(account)
        log("完成")
        return account
    except Exception as exc:
        log(f"失败: {exc}")
        raise


def register_one(index):
    started_at = time.monotonic()
    email = "(未创建)"

    def log(message):
        elapsed = time.monotonic() - started_at
        append_log(f"[注册 {index}] [{email}] {message}，用时 {elapsed:.1f}s")

    try:
        config = read_config()
        mail_client = build_mail_client(config)
        stagewise = StagewiseClient(config["stagewise"], root_config=config)
        runtime = _runtime_config(config)

        if STATE.stop_event.is_set():
            raise RuntimeError("任务已停止")

        mail_info = mail_client.create_address(logger=log, stop_event=STATE.stop_event)
        email = mail_info["email"]
        log("创建邮箱")

        otp, sign_in = sign_in_with_otp_retries(
            mail_client,
            stagewise,
            mail_info,
            email,
            runtime,
            log,
            STATE.stop_event,
        )
        auth_token = sign_in.get("auth_token")
        if not auth_token:
            raise RuntimeError("登录成功但响应未返回 set-auth-token")
        session_cookie = sign_in.get("session_cookie") or auth_token

        session = stagewise.get_session(session_cookie)
        usage = stagewise.get_usage_bundle(session_cookie)
        account = {
            **mail_info,
            "auth_token": auth_token,
            "session_cookie": session_cookie,
            "session_token": session_cookie.split(".", 1)[0],
            "session": session,
            "last_usage": usage,
            "last_login_at": now_iso(),
            "last_usage_at": now_iso(),
            "last_error": "",
            "disabled": False,
        }
        upsert_account(account)
        log(f"完成，使用 OTP {otp}")
        return account
    except Exception as exc:
        log(f"失败: {exc}")
        raise


def start_register_task(count, workers):
    STATE.start("register", count)

    def runner():
        error = ""
        started_at = time.monotonic()
        try:
            max_workers = max(1, int(workers))
            total = int(count)
            next_index = 1
            futures = {}
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                while next_index <= total and len(futures) < max_workers and not STATE.stop_event.is_set():
                    future = pool.submit(register_one, next_index)
                    futures[future] = next_index
                    next_index += 1

                while futures:
                    if STATE.stop_event.is_set():
                        for future in futures:
                            future.cancel()
                        break
                    done, _ = wait(futures, timeout=1, return_when=FIRST_COMPLETED)
                    for future in done:
                        finished_index = futures.pop(future, "?")
                        try:
                            future.result()
                            STATE.tick(True)
                        except Exception as exc:
                            append_log(f"[注册 {finished_index}] 失败: {exc}")
                            STATE.tick(False)
                        while next_index <= total and len(futures) < max_workers and not STATE.stop_event.is_set():
                            next_future = pool.submit(register_one, next_index)
                            futures[next_future] = next_index
                            next_index += 1
                if STATE.stop_event.is_set():
                    append_log("[注册] 已停止调度新任务")
        except Exception as exc:
            error = str(exc)
            append_log(f"[注册] 任务异常: {exc}")
        finally:
            STATE.finish(error)
            elapsed = time.monotonic() - started_at
            snapshot = STATE.snapshot()
            append_log(
                f"[注册] 任务结束，用时 {elapsed:.1f}s，"
                f"成功 {snapshot['success']}，失败 {snapshot['failed']}，完成 {snapshot['done']}/{snapshot['total']}"
            )

    threading.Thread(target=runner, daemon=True, name="register-task").start()


def refresh_usage_for_account(account):
    session_token = account.get("session_cookie") or account.get("auth_token")
    if not session_token:
        raise RuntimeError("账号缺少 session_cookie/auth_token")
    config = read_config()
    usage = StagewiseClient(config["stagewise"], root_config=config).get_usage_bundle(session_token)
    updated = update_account(account["id"], {
        "last_usage": usage,
        "last_usage_at": now_iso(),
        "last_error": "",
    })
    append_log(f"[Usage] 已刷新 {account.get('email')}")
    return updated


def start_usage_task(ids=None, workers=4):
    accounts = read_accounts()
    if ids:
        id_set = set(ids)
        accounts = [item for item in accounts if item.get("id") in id_set]
    STATE.start("usage", len(accounts))

    def runner():
        error = ""
        started_at = time.monotonic()
        try:
            with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
                futures = [pool.submit(refresh_usage_for_account, account) for account in accounts]
                for future in as_completed(futures):
                    try:
                        future.result()
                        STATE.tick(True)
                    except Exception as exc:
                        append_log(f"[Usage] 刷新失败: {exc}")
                        STATE.tick(False)
        except Exception as exc:
            error = str(exc)
            append_log(f"[Usage] 任务异常: {exc}")
        finally:
            STATE.finish(error)
            elapsed = time.monotonic() - started_at
            snapshot = STATE.snapshot()
            append_log(
                f"[Usage] 任务结束，用时 {elapsed:.1f}s，"
                f"成功 {snapshot['success']}，失败 {snapshot['failed']}，完成 {snapshot['done']}/{snapshot['total']}"
            )

    threading.Thread(target=runner, daemon=True, name="usage-task").start()


def stop_current_task():
    STATE.stop_event.set()
    append_log("[任务] 已请求停止")
