"""Authenticated, model-free setup and sample diagnostics for Channels."""

import asyncio
import json
import tempfile
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .job_processor import safe_error
from .platform_links import parse_channels_input
from .runtime_settings import load_runtime_settings
from .worker import PrerequisiteMissing
from .wxchannels_collector import WxChannelsCollector
from .yuanbao import channels_collector


class ChannelsProbe(BaseModel):
    input_text: str = Field(min_length=1, max_length=5000)


def register_wxchannels_routes(api, data_dir: Path, busy=lambda: False):
    last_result = None

    @api.get("/wxchannels/status")
    async def status():
        try:
            settings = load_runtime_settings(data_dir, include_api_key=False)
            return await channels_collector(settings, data_dir).status()
        except (ValueError, OSError, PrerequisiteMissing) as exc:
            return {"connected": False, "page_connected": False, "model_called": False,
                    "message": safe_error(exc)}

    async def probe(text):
        result = {"platform": "wxchannels", "complete": False, "model_called": False,
                  "verification": "real_service", "steps": []}
        steps = result["steps"]
        stage = "link"
        try:
            target = parse_channels_input(text)
            result["resolved_url"] = target.url
            steps.append({"name": stage, "status": "passed", "message": "识别为视频号" + ("作品" if target.kind == "video" else "主页")})
            settings = load_runtime_settings(data_dir, include_api_key=False)
            collector = channels_collector(settings, data_dir)
            result["verification"] = "real_yuanbao_session" if settings.wxchannels_provider == "yuanbao" else "real_service"
            stage = "service"
            if settings.wxchannels_provider == "service":
                await collector.require_page()
            steps.append({"name": stage, "status": "passed", "message": "使用已保存的元宝状态进行真实解析" if settings.wxchannels_provider == "yuanbao" else "本机服务和微信页面均已连接"})
            stage = "author"
            if target.kind == "video":
                candidate = await collector.video_detail(target.url)
                author = candidate.author_platform_id
                candidates, pages, stop = [candidate], 0, "single_video"
            else:
                author = await collector.profile_id(target.url)
                works = await collector.author_works(author, 10)
                candidates, pages, stop = works.videos, works.pages_fetched, works.stop_reason
                if not candidates:
                    raise ValueError("尚未读取到可核实的作品，不能确认作者和媒体通过")
            result.update(author_platform_id=author, creator_name=candidates[0].author_name,
                collected_count=len(candidates), pages_fetched=pages, stop_reason=stop,
                batch_supported=bool(author))
            if author:
                result["author_profile_url"] = "https://channels.weixin.qq.com/web/pages/profile?username=" + author
            steps.append({"name": stage, "status": "passed" if author else "skipped", "message": "已从平台作品详情核实作者ID" if author else "已取得作者昵称，预览未提供原生作者ID；本通道仅支持单作品"})
            steps.append({"name": "works", "status": "passed", "message": f"读取{len(candidates)}条去重视频，停止原因：{stop}"})
            steps.append({"name": "page2", "status": "passed" if pages >= 2 else "skipped",
                "message": "已读取第二页" if pages >= 2 else "本次为单作品或首屏已结束/达到10条上限，未验证第二页"})
            stage = "media"
            scratch = data_dir / "scratch"
            scratch.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="channels-probe-", dir=scratch) as temporary:
                info = await collector.download(candidates[0].media_url, Path(temporary) / "sample.mp4")
                result["sample_size_bytes"] = info["size_bytes"]
            steps.append({"name": stage, "status": "passed", "message": "已读取真实媒体并通过FFprobe，临时样本已清理"})
            result["complete"] = True
        except (ValueError, RuntimeError, OSError, PrerequisiteMissing) as exc:
            steps.append({"name": stage, "status": "blocked", "message": safe_error(exc)})
        return result

    @api.post("/diagnostics/wxchannels")
    async def diagnose(body: ChannelsProbe):
        nonlocal last_result
        if busy():
            raise HTTPException(409, "请先暂停任务或完成元宝登录，再检测采集")
        try:
            last_result = await asyncio.wait_for(probe(body.input_text), timeout=300)
        except TimeoutError:
            last_result = {"platform": "wxchannels", "complete": False, "model_called": False,
                "steps": [{"name": "service", "status": "blocked", "message": "采集检测超过300秒，已停止；请检查网络、登录或采集服务后重试"}]}
        return last_result

    @api.get("/diagnostics/wxchannels/export")
    def export():
        if last_result is None:
            raise HTTPException(409, "请先运行一次视频号采集检测")
        return {"filename": "wxchannels-collection-check.json", "content": json.dumps(last_result, ensure_ascii=False, indent=2)}
