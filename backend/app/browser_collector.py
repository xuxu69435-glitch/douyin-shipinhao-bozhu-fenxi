"""Observe normal Edge page responses through a private, bounded Node helper."""

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from .chatgpt_plan import private_environment, bridge_files
from .collector import AuthorWorks, CollectorError, normalize_f2_page
from .links import parse_douyin_input
from .media import media_url_allowed, subprocess_options


def stop_browser_process(process):
    if process.poll() is None:
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, timeout=8, **subprocess_options())
            finally:
                # Some restricted Windows sessions deny taskkill access to the process list.
                if process.poll() is None:
                    process.kill()
        else:
            process.kill()
        process.wait(timeout=5)


def browser_bridge_files():
    if getattr(sys, "frozen", False):
        return bridge_files()[0], Path(sys._MEIPASS) / "browser-bridge" / "main.mjs"
    return bridge_files()[0], Path(__file__).resolve().parents[2] / "browser-helper" / "main.mjs"


def browser_candidate(raw):
    author = str((raw.get("author") or {}).get("sec_uid") or "")
    page = normalize_f2_page({"aweme_list": [raw], "has_more": 0}, author, 0)
    if not page.videos:
        raise CollectorError("浏览器未返回可核实的作品作者")
    addresses = (raw.get("video") or {}).get("play_addr", {}).get("url_list", [])
    permitted = [url for url in addresses if isinstance(url, str) and media_url_allowed(url)]
    # The public web play endpoint can reject direct requests; prefer the actual
    # signed CDN address returned in the same normal page response.
    ordered = tuple(dict.fromkeys(sorted(permitted, key=lambda url: urlsplit(url).hostname == "www.douyin.com")))
    images = tuple(tuple(url for url in item.get("url_list", []) if isinstance(url, str) and media_url_allowed(url))[:3]
                   for item in raw.get("images", [])[:12])
    return replace(page.videos[0], media_url=next(iter(ordered), None), media_urls=ordered[:3], image_urls=images)


class BrowserCollector:
    def __init__(self, cookie=None, timeout=90, *, background=False):
        self.cookie = cookie
        self.timeout = min(120, max(15, timeout))
        self.background = background
        self.last_window_state = None

    async def _request(self, url, limit):
        if self.background:
            from .douyin_session import cookie_metadata
            from .worker import PrerequisiteMissing
            if not self.cookie or not cookie_metadata(self.cookie)["login_marker_present"]:
                raise PrerequisiteMissing("DOUYIN_LOGIN_REQUIRED", "请先在任务中心打开 Edge 登录并保存状态，再恢复任务")
        node, script = browser_bridge_files()
        if not script.is_file():
            raise CollectorError("浏览器采集组件未安装，请更新桌面安装程序")
        payload = {"url": url, "limit": limit, "timeout_ms": int(self.timeout * 1000), "cookie": self.cookie,
                   "background": self.background}
        process = subprocess.Popen([node, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=private_environment(), **subprocess_options())
        try:
            output, _ = await asyncio.wait_for(asyncio.to_thread(
                process.communicate, json.dumps(payload).encode("utf8"), timeout=self.timeout + 10), self.timeout + 12)
            if len(output) > 4_000_000:
                raise CollectorError("浏览器采集响应超过大小上限")
            final = None
            for line in output.splitlines():
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(value, dict) and isinstance(value.get("ok"), bool):
                    final = value
            if final is None or not final["ok"]:
                reason = final.get("error") if final else None
                if reason == "browser_content_unavailable":
                    from .worker import PrerequisiteMissing
                    raise PrerequisiteMissing("DOUYIN_CONTENT_UNAVAILABLE",
                        "平台未提供该作品内容（作品权限或内容不可用），请在抖音核对；未继续获取受限材料。")
                if reason == "browser_login_or_verification_required":
                    from .worker import PrerequisiteMissing
                    raise PrerequisiteMissing("DOUYIN_RELOGIN_REQUIRED",
                        "后台采集未取得作品，请在任务中心打开 Edge 完成登录或平台验证，保存后恢复任务；也可在设置中显示采集窗口排查")
                messages = {"browser_closed_by_user": "浏览器窗口已关闭，可恢复任务重试",
                            "browser_platform_denied": "正常浏览器请求仍被平台拒绝，请在浏览器核对访问权限",
                            "browser_posts_not_observed": "未观察到作品列表，请在 Edge 完成所需登录或验证后重试",
                            "browser_detail_not_observed": "未观察到作品详情，请在 Edge 核对该作品是否可见"}
                raise CollectorError(messages.get(reason, "浏览器采集未完成，请确认本机已安装 Microsoft Edge"))
            self.last_window_state = final["result"].get("window_state")
            return final["result"]
        except (asyncio.TimeoutError, subprocess.TimeoutExpired):
            raise CollectorError("浏览器采集超时，当前结果未标记为成功") from None
        finally:
            await asyncio.to_thread(stop_browser_process, process)

    async def profile_id(self, profile_url):
        link = parse_douyin_input(profile_url)
        if link.kind != "profile" or not link.platform_id:
            raise CollectorError("需要已解析的抖音主页地址")
        return link.platform_id

    async def video_detail(self, video_url):
        link = parse_douyin_input(video_url)
        if link.kind != "video":
            raise CollectorError("需要已解析的抖音作品地址")
        result = await self._request(link.url, 10)
        candidate = browser_candidate(result.get("detail") or {})
        if candidate.platform_video_id != link.platform_id:
            raise CollectorError("浏览器返回的作品 ID 与输入不一致")
        return candidate

    async def author_works(self, author_id, max_videos):
        if max_videos not in (10, 30):
            raise ValueError("max_videos must be 10 or 30")
        result = await self._request(f"https://www.douyin.com/user/{author_id}", max_videos)
        videos, seen = [], set()
        second_ids, second_sample = 0, None
        cursor = "0"
        pages = result.get("pages") or []
        for index, page in enumerate(pages):
            if str(page.get("request_cursor", "0")) != cursor:
                raise CollectorError("浏览器分页游标不连续，不能确认第二页")
            before = len(videos)
            for raw in page.get("aweme_list") or []:
                candidate = browser_candidate(raw)
                if candidate.author_platform_id != author_id:
                    raise CollectorError("浏览器作品列表包含其他作者，已停止归属")
                if candidate.platform_video_id in seen or len(videos) >= max_videos:
                    continue
                seen.add(candidate.platform_video_id)
                videos.append(candidate)
            if index == 1:
                second_ids = len(videos) - before
                second_sample = videos[before] if second_ids else None
            cursor = str(page.get("max_cursor"))
        return AuthorWorks(author_id, videos, len(pages), result.get("stop_reason", "browser_page_timeout"),
                           second_ids, second_sample)
