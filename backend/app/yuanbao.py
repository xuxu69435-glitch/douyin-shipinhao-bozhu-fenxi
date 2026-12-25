"""Own-session Yuanbao link resolution; video analysis stays in the normal pipeline."""

import asyncio
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import httpx

from .browser_collector import browser_bridge_files, stop_browser_process
from .chatgpt_plan import private_environment
from .collector import VideoCandidate
from .media import probe_media, subprocess_options
from .platform_links import parse_channels_input
from .runtime_settings import _crypt_key
from .worker import PrerequisiteMissing
from .wxchannels_collector import media_allowed


def state_path(data_dir):
    return Path(data_dir) / "yuanbao" / "session.dpapi"


def save_state(data_dir, state):
    if not isinstance(state, dict) or not isinstance(state.get("cookies"), list) or not all(isinstance(c, dict) for c in state["cookies"]):
        raise ValueError("元宝登录状态格式无效")
    if len(json.dumps(state)) > 1_000_000:
        raise ValueError("元宝登录状态超过大小限制")
    if any(item.get("domain", "").lstrip(".") not in {"tencent.com", "yuanbao.tencent.com"}
           for item in state["cookies"]):
        raise ValueError("只接受本软件元宝窗口的登录状态")
    if not isinstance(state.get("origins", []), list) or any(not isinstance(item, dict) or item.get("origin") != "https://yuanbao.tencent.com" for item in state.get("origins", [])):
        raise ValueError("元宝登录状态包含其他站点")
    names = {item.get("name") for item in state["cookies"] if item.get("value")}
    if not {"hy_token", "hy_user"}.issubset(names):
        raise ValueError("尚未检测到元宝登录标记，请完成登录")
    path = state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_bytes(_crypt_key(json.dumps(state).encode("utf8")))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_state(data_dir):
    try:
        path = state_path(data_dir)
        if not path.is_file():
            raise ValueError()
        if path.stat().st_size > 2_000_000:
            raise ValueError()
        state = json.loads(_crypt_key(path.read_bytes(), decrypt=True))
        if not isinstance(state, dict) or not isinstance(state.get("cookies"), list):
            raise ValueError()
        return state
    except (OSError, ValueError):
        raise PrerequisiteMissing("YUANBAO_LOGIN_REQUIRED", "请先在视频号页面打开元宝登录窗口，完成登录并保存后再恢复任务") from None


def login_status(data_dir):
    path = state_path(data_dir)
    valid = False
    if path.is_file():
        try:
            state = load_state(data_dir)
            names = {c.get("name") for c in state.get("cookies", []) if c.get("value")}
            valid = {"hy_token", "hy_user"}.issubset(names)
        except (PrerequisiteMissing, AttributeError, TypeError):
            pass
    return {"configured": valid, "model_called": False, "remote_login_verified": False}


def helper_files():
    node, _ = browser_bridge_files()
    root = Path(sys._MEIPASS) / "browser-bridge" if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2] / "browser-helper"
    return node, root / "yuanbao-trial.mjs"


async def resolve(data_dir, url):
    state = load_state(data_dir)
    node, script = helper_files()
    if not script.is_file():
        raise ValueError("元宝采集组件缺失，请更新安装包")
    process = subprocess.Popen([node, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, env=private_environment(), **subprocess_options())
    try:
        output, _ = await asyncio.wait_for(asyncio.to_thread(process.communicate,
            json.dumps({"state": state, "url": url, "login": False}).encode("utf8"), timeout=150), 155)
        if len(output) > 8_000_000:
            raise ValueError("元宝解析响应超过大小限制")
        final = next((item for line in reversed(output.splitlines())
            if isinstance(item := json.loads(line), dict) and "ok" in item), None)
        if not final or final.get("ok") is not True:
            raise PrerequisiteMissing("YUANBAO_RESOLVE_FAILED", "元宝链接解析未完成，请检查网络，必要时重新登录元宝后恢复")
        return final
    except (subprocess.TimeoutExpired, asyncio.TimeoutError):
        raise PrerequisiteMissing("YUANBAO_TIMEOUT", "元宝解析超时，登录与已完成材料保留，可恢复任务") from None
    finally:
        await asyncio.to_thread(stop_browser_process, process)


def preview_candidate(payload, url):
    """Preserve export provenance without inventing a native work/author ID."""
    try:
        parsed = json.loads(payload["parse"]["text"])
        if payload["parse"]["status"] in (401, 403) or parsed.get("code") in (401, 403):
            raise PrerequisiteMissing("YUANBAO_LOGIN_EXPIRED", "元宝登录已失效或访问被拒绝，请在登录窗口核对后恢复")
        if payload["parse"]["status"] != 200 or parsed.get("code") != 0:
            raise ValueError()
        data = parsed["data"]
        preview = json.loads(payload["preview"]["text"])
        if payload["preview"]["status"] not in (200, 201) or preview.get("errCode", 0) not in (0, None):
            raise ValueError()
        feed = preview["data"]["feedInfo"]
        if feed.get("mediaType") not in (None, 4):
            raise ValueError()
        export = data["wx_export_id"]
        if not isinstance(export, str) or not 1 <= len(export) <= 512 or any(ord(c) < 32 for c in export):
            raise ValueError()
        identity = "preview_" + hashlib.sha256(export.encode("utf8")).hexdigest()
        author = (preview["data"].get("authorInfo") or {}).get("nickname") or data.get("author") or ""
        title = feed.get("description") or data.get("desc") or ""
        if not isinstance(author, str) or not isinstance(title, str):
            raise ValueError()
        choices = [(feed.get("h264VideoInfo") or {}).get("videoUrl"), feed.get("videoUrl"),
                   (feed.get("h265VideoInfo") or {}).get("videoUrl")]
        streams = tuple(dict.fromkeys(item for item in choices if isinstance(item, str) and media_allowed(item)))
        if not streams:
            raise ValueError()
        created = feed.get("createtime")
        if isinstance(created, bool) or not isinstance(created, int) or not 0 <= created <= 32_503_680_000:
            created = None
        candidate = VideoCandidate(identity, "", title[:10000], created, url, "yuanbao://media/" + identity,
            author_name=author[:120], source_metadata={"collector": "yuanbao", "identifier_kind": "preview_export",
                "export_id": export, "native_work_id_verified": False, "native_author_id_verified": False,
                "author_name": author[:120]})
        return candidate, streams
    except (KeyError, TypeError, ValueError):
        raise PrerequisiteMissing("YUANBAO_MEDIA_UNAVAILABLE", "元宝或微信预览接口没有返回可核实的视频；不会将封面、昵称或导出标识当作原生作品/作者ID") from None


class YuanbaoCollector:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self._media = {}

    async def status(self):
        status = login_status(self.data_dir)
        return {"connected": status["configured"], "page_connected": False,
                "provider": "yuanbao", "batch_supported": False, **status}

    async def video_detail(self, url):
        target = parse_channels_input(url)
        if target.kind != "video" or not re.fullmatch(r"https://weixin\.qq\.com/sph/[A-Za-z0-9_-]+/?", target.url):
            raise ValueError("元宝通道支持视频号作品分享链接，请粘贴weixin.qq.com/sph链接")
        payload = await resolve(self.data_dir, target.url)
        candidate, streams = preview_candidate(payload, target.url)
        save_state(self.data_dir, payload["state"])
        self._media[candidate.media_url] = streams
        return candidate

    async def profile_id(self, url):
        raise PrerequisiteMissing("YUANBAO_AUTHOR_LIST_UNAVAILABLE", "元宝通道当前支持单作品分析；平台未提供可核实的作者ID和作品分页，请提交具体作品链接")

    async def author_works(self, author_id, max_videos):
        return await self.profile_id("")

    async def download(self, handle, destination, *, checkpoint=None, max_bytes=200_000_000):
        urls = self._media.get(handle)
        if not urls:
            raise ValueError("媒体句柄不存在，请重新解析作品链接")
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        try:
            digest, size = hashlib.sha256(), 0
            deadline = time.monotonic() + 180
            async with httpx.AsyncClient(timeout=40, trust_env=False, follow_redirects=False) as client:
                async with client.stream("GET", urls[0], headers={"Referer": "https://channels.weixin.qq.com/"}) as response:
                    if response.status_code != 200:
                        raise ValueError("视频下载未成功，请重新解析；不会自动跟随未知重定向")
                    with temporary.open("wb") as output:
                        async for chunk in response.aiter_bytes(65536):
                            if checkpoint:
                                await checkpoint()
                            size += len(chunk)
                            if size > max_bytes or time.monotonic() > deadline:
                                raise ValueError("视频下载超过200MB或180秒限制")
                            digest.update(chunk)
                            output.write(chunk)
            await asyncio.to_thread(probe_media, temporary)
            if checkpoint:
                await checkpoint()
            temporary.replace(destination)
            return {"size_bytes": size, "sha256": digest.hexdigest()}
        except httpx.HTTPError:
            raise ValueError("视频下载连接失败，已保留完成的材料，可恢复重试") from None
        finally:
            temporary.unlink(missing_ok=True)


def channels_collector(settings, data_dir):
    if settings.wxchannels_provider == "yuanbao":
        return YuanbaoCollector(data_dir)
    from .wxchannels_collector import WxChannelsCollector
    return WxChannelsCollector(settings.wxchannels_api_url)
