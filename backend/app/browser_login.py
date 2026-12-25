"""User-operated Edge login; reuse the existing DPAPI Cookie vault and private pipes."""

import json
import subprocess
import threading

from .browser_collector import browser_bridge_files, stop_browser_process
from .chatgpt_plan import private_environment
from .douyin_session import load_cookie, save_session, session_status
from .media import subprocess_options


class BrowserLogin:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.phase = "idle"
        self.message = ""
        self._thread = None
        self._process = None
        self._lock = threading.Lock()
        self._cancelled = threading.Event()

    def status(self):
        try:
            view = session_status(self.data_dir)
        except (OSError, ValueError):
            view = {"configured": False, "login_marker_present": False, "saved_at": None}
        return {**view, "phase": self.phase, "message": self.message}

    def active(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        with self._lock:
            if self.active():
                return self.status()
            self.phase, self.message = "opening", "正在打开登录窗口，请在 Edge 中自行完成登录与验证"
            self._cancelled.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self.status()

    def _send(self, value):
        with self._lock:
            if self._process is None or self._process.poll() is not None:
                raise ValueError("登录窗口已关闭，请重新打开")
            self._process.stdin.write(json.dumps(value).encode("utf8") + b"\n")
            self._process.stdin.flush()

    def finish(self):
        if self.phase != "waiting":
            raise ValueError("请等待 Edge 登录窗口就绪后再保存")
        self.phase = "checking"
        self._send({"action": "finish"})
        return self.status()

    def cancel(self):
        self._cancelled.set()
        process = self._process
        if process is not None and process.poll() is None:
            try:
                self._send({"action": "cancel"})
                process.wait(timeout=2)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                stop_browser_process(process)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        if self.phase != "saved":
            self.phase, self.message = "cancelled", "已关闭登录窗口，原有状态保持不变"

    def _run(self):
        process = None
        watchdog = None
        try:
            node, script = browser_bridge_files()
            if not script.is_file():
                raise ValueError("missing_bridge")
            try:
                cookie = load_cookie(self.data_dir)
            except (OSError, ValueError):
                cookie = None
            process = subprocess.Popen([node, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=private_environment(), **subprocess_options())
            with self._lock:
                self._process = process
            if self._cancelled.is_set():
                return
            watchdog = threading.Timer(340, lambda: stop_browser_process(process))
            watchdog.daemon = True
            watchdog.start()
            self._send({"op": "login", "cookie": cookie})
            for line in process.stdout:
                if len(line) > 200_000:
                    raise ValueError("oversize_login_result")
                value = json.loads(line)
                event = value.get("event")
                if event == "login_window_ready":
                    self.phase, self.message = "waiting", "完成登录后，回软件点击“完成登录并保存”；不需要复制 Cookie"
                elif event == "login_checking":
                    self.phase, self.message = "checking", "正在检查网页登录标记"
                elif event == "login_not_ready":
                    self.phase, self.message = "waiting", "尚未检测到网页登录标记，请在 Edge 完成登录或验证后再保存"
                elif value.get("ok") is True:
                    result = value.get("result") or {}
                    if not result.get("login_marker_checked") or not isinstance(result.get("cookie"), str):
                        raise ValueError("invalid_login_result")
                    if self._cancelled.is_set():
                        return
                    save_session(self.data_dir, result["cookie"])
                    self.phase, self.message = "saved", "登录状态已加密保存。可先检测目标链接，再创建分析任务"
                    return
                elif value.get("ok") is False:
                    reason = value.get("error")
                    messages = {"login_timeout": "登录窗口已超时，请重新打开并完成登录",
                                "browser_closed_by_user": "Edge 已关闭，未覆盖原有登录状态",
                                "login_cancelled": "登录已取消，原有状态保持不变"}
                    self.phase, self.message = "error", messages.get(reason, "Edge 登录未完成，请确认已安装 Edge 后重试")
                    return
            raise ValueError("login_interrupted")
        except (OSError, ValueError, subprocess.SubprocessError):
            self.phase, self.message = "error", "登录未完成，原有状态保留。请重新打开 Edge 登录窗口"
        finally:
            if watchdog:
                watchdog.cancel()
            if process:
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    stop_browser_process(process)
                process.stdin.close()
                process.stdout.close()
            with self._lock:
                self._process = None
            if self._cancelled.is_set() and self.phase != "saved":
                self.phase, self.message = "cancelled", "登录已取消，原有状态保持不变"


def register_browser_login_routes(api, data_dir, any_running):
    from fastapi import HTTPException
    login = BrowserLogin(data_dir)

    @api.get("/douyin/browser-login")
    def status():
        return login.status()

    @api.post("/douyin/browser-login/start")
    def start():
        if any_running():
            raise HTTPException(409, "请先暂停正在执行的任务，再打开登录窗口")
        return login.start()

    @api.post("/douyin/browser-login/finish")
    def finish():
        try:
            return login.finish()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/douyin/browser-login/cancel")
    def cancel():
        login.cancel()
        return login.status()

    return login
