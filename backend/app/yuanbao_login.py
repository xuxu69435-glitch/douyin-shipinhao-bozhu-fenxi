"""User-operated Yuanbao login in an isolated Edge context, with DPAPI storage."""
import json
import subprocess
import threading

from .browser_login import BrowserLogin
from .browser_collector import stop_browser_process
from .chatgpt_plan import private_environment
from .media import subprocess_options
from .worker import PrerequisiteMissing
from .yuanbao import helper_files, load_state, save_state, login_status


class YuanbaoLogin(BrowserLogin):
    def status(self):
        return {**login_status(self.data_dir), "phase": self.phase, "message": self.message}

    def _run(self):
        process = watchdog = None
        try:
            node, script = helper_files()
            if not script.is_file():
                raise ValueError("missing_helper")
            try:
                state = load_state(self.data_dir)
            except PrerequisiteMissing:
                state = None
            process = subprocess.Popen([node, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=private_environment(), **subprocess_options())
            with self._lock:
                self._process = process
            if self._cancelled.is_set():
                return
            watchdog = threading.Timer(340, lambda: stop_browser_process(process))
            watchdog.daemon = True
            watchdog.start()
            self._send({"op": "login", "login": True, "state": state})
            for line in iter(lambda: process.stdout.readline(2_000_001), b""):
                if len(line) > 2_000_000:
                    raise ValueError("oversize_state")
                value = json.loads(line)
                event = value.get("event")
                if event in ("login_window_ready", "login_not_ready"):
                    self.phase, self.message = "waiting", "请在元宝窗口自行登录，再点击完成登录并保存"
                elif event == "login_checking":
                    self.phase, self.message = "checking", "正在检查元宝登录标记"
                elif value.get("ok") is True:
                    if not value.get("login_marker_checked"):
                        raise ValueError("login_not_checked")
                    if self._cancelled.is_set():
                        return
                    save_state(self.data_dir, value["state"])
                    self.phase, self.message = "saved", "元宝登录状态已加密保存。粘贴视频号作品链接即可创建分析任务"
                    return
                elif value.get("ok") is False:
                    raise ValueError("login_failed")
            raise ValueError("login_interrupted")
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            self.phase, self.message = "error", "元宝登录未完成，原有状态保留。请重新打开登录窗口"
        finally:
            if watchdog:
                watchdog.cancel()
            if process:
                stop_browser_process(process)
                process.stdin.close()
                process.stdout.close()
            with self._lock:
                self._process = None
            if self._cancelled.is_set() and self.phase != "saved":
                self.phase, self.message = "cancelled", "登录已取消，原有状态保留"


def register_yuanbao_routes(api, data_dir, busy):
    from fastapi import HTTPException
    login = YuanbaoLogin(data_dir)

    @api.get("/wxchannels/yuanbao-login")
    def status():
        return login.status()

    @api.post("/wxchannels/yuanbao-login/start")
    def start():
        if busy():
            raise HTTPException(409, "请先暂停正在执行的任务或完成其他登录，再打开元宝登录窗口")
        return login.start()

    @api.post("/wxchannels/yuanbao-login/finish")
    def finish():
        try:
            return login.finish()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/wxchannels/yuanbao-login/cancel")
    def cancel():
        login.cancel()
        return login.status()

    return login
