"""Opt-in client for the user's independent wx_channels_download v261106 service.

No proxy/certificate changes, browser-profile extraction, upstream credentials,
decryption implementation or third-party binaries are included here. Only the
documented local REST endpoints are used, within the user's 10/30 work limit.
"""

import asyncio
import hashlib
import re
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .collector import AuthorWorks, VideoCandidate
from .media import InvalidMedia, probe_media
from .platform_links import FINDER_ID, parse_channels_input
from .worker import PrerequisiteMissing


WORK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CDN_DOMAINS = ("video.qq.com", "wxapp.tc.qq.com")


def validate_service_url(value: str) -> str:
    value = value.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"}
                and not parsed.username and not parsed.password and not parsed.path
                and not parsed.query and not parsed.fragment and parsed.port and 1 <= parsed.port <= 65535):
            return value
    except ValueError:
        pass
    raise ValueError("视频号服务地址须为 http://127.0.0.1:端口 或 http://[::1]:端口，不含路径、凭据或参数")


def media_allowed(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        return (parsed.scheme == "https" and parsed.port in (None, 443)
            and not parsed.username and not parsed.password
            and any(host == domain or host.endswith("." + domain) for domain in CDN_DOMAINS))
    except ValueError:
        return False


def identity(value, pattern, label):
    # JSON integers must retain precision; floats cannot represent uint64 IDs.
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not pattern.fullmatch(str(value)):
        raise ValueError(f"视频号响应缺少有效的{label}")
    return str(value)


def unwrap(value):
    """Service code -> page errCode -> page data; never ignore nested failures."""
    for _ in range(4):
        if not isinstance(value, dict):
            raise ValueError("视频号服务返回格式不兼容")
        if "code" in value or "errCode" in value:
            code = value.get("code", value.get("errCode"))
            if code != 0:
                raise PrerequisiteMissing("WXCHANNELS_REQUEST_REJECTED",
                    "视频号服务或微信页面拒绝请求。请确认目标可正常播放、页面已连接，必要时在微信中自行完成验证；不自动绕过限制。")
            value = value.get("data")
            continue
        base = value.get("BaseResponse", {})
        if not isinstance(base, dict):
            raise ValueError("视频号页面响应格式不兼容")
        if base.get("Ret", 0) != 0:
            raise PrerequisiteMissing("WXCHANNELS_ACCESS_DENIED", "微信页面未允许读取该作品或主页，请检查登录和访问权限后恢复")
        return value
    raise ValueError("视频号服务响应嵌套超过限制")


class WxChannelsCollector:
    def __init__(self, base_url: str, *, transport=None):
        self.base_url = validate_service_url(base_url)
        self.transport = transport
        self._media: dict[str, tuple[str, str]] = {}

    def client(self, timeout=25):
        return httpx.AsyncClient(transport=self.transport, timeout=timeout,
            follow_redirects=False, trust_env=False)

    async def request(self, path: str, **params):
        try:
            async with self.client() as client:
                async with client.stream("GET", self.base_url + path, params=params) as response:
                    if response.status_code != 200:
                        raise ValueError("视频号服务HTTP响应异常，请检查服务版本和端口")
                    data = bytearray()
                    async for part in response.aiter_bytes():
                        data.extend(part)
                        if len(data) > 4_000_000:
                            raise ValueError("视频号服务响应超过4MB限制")
            import json
            return unwrap(json.loads(data))
        except httpx.HTTPError:
            raise PrerequisiteMissing("WXCHANNELS_SERVICE_UNAVAILABLE",
                "无法连接视频号本机采集服务。请启动独立 wx_channels_download v261106，确认服务地址，并在已登录的微信电脑版中打开视频号页面。") from None

    async def status(self):
        state = await self.request("/api/channels/status")
        if not isinstance(state.get("available"), bool):
            raise ValueError("视频号服务不支持页面连接状态检查，请使用已验证的 v261106 协议")
        return {"connected": True, "page_connected": state["available"], "model_called": False}

    async def require_page(self):
        if not (await self.status())["page_connected"]:
            raise PrerequisiteMissing("WXCHANNELS_PAGE_REQUIRED",
                "采集服务已启动，但微信视频号页面尚未连接。请在微信电脑版打开视频号，并按独立采集服务说明完成连接后恢复。")

    def candidate(self, obj: dict, source_url: str | None = None) -> VideoCandidate:
        work = identity(obj.get("id"), WORK_ID, "作品ID")
        contact = obj.get("contact") or {}
        author = identity(contact.get("username"), FINDER_ID, "作者ID")
        desc = obj.get("objectDesc") or {}
        if desc.get("mediaType") not in (4, "4"):
            raise PrerequisiteMissing("WXCHANNELS_MEDIA_UNSUPPORTED", "视频号首版仅接入可播放视频；图集及直播暂不支持，不会将其当作视频成功处理")
        media = desc.get("media") or []
        if not media or not isinstance(media[0], dict):
            raise ValueError("视频号作品缺少媒体信息")
        stream = media[0]
        url = str(stream.get("url", "")) + str(stream.get("urlToken") or "")
        if not media_allowed(url):
            raise ValueError("视频号媒体地址不在已核实的腾讯视频CDN范围")
        key = str(stream.get("decodeKey") or "")
        if key and not re.fullmatch(r"\d{1,20}", key):
            raise ValueError("视频号媒体参数格式不兼容")
        handle = "wxchannels://media/" + work
        self._media[handle] = (url, key)
        nonce = obj.get("objectNonceId")
        if source_url is None:
            if isinstance(nonce, bool) or not isinstance(nonce, (str, int)) or not 1 <= len(str(nonce)) <= 200:
                raise ValueError("视频号作品缺少可回看的来源标识")
            source_url = "https://channels.weixin.qq.com/web/pages/feed?" + urlencode({"oid": work, "nid": str(nonce)})
        timestamp = obj.get("createtime")
        if timestamp is not None and (isinstance(timestamp, bool) or not isinstance(timestamp, int)
                or not 0 <= timestamp <= 32_503_680_000):
            raise ValueError("视频号发布时间格式不合法")
        name = contact.get("nickname")
        title = desc.get("description") or ""
        if not isinstance(title, str):
            raise ValueError("视频号作品文案格式不兼容")
        return VideoCandidate(platform_video_id=work, author_platform_id=author,
            title=title[:10000], published_at_unix=timestamp,
            source_url=source_url, media_url=handle,
            author_name=name.strip()[:120] if isinstance(name, str) else "")

    async def profile_id(self, profile_url: str) -> str:
        target = parse_channels_input(profile_url)
        if target.kind != "profile":
            raise ValueError("需要包含 username 的视频号主页链接")
        return target.platform_id

    async def video_detail(self, video_url: str) -> VideoCandidate:
        target = parse_channels_input(video_url)
        if target.kind != "video":
            raise ValueError("需要视频号作品链接")
        await self.require_page()
        # Use the user's connected page. Do not read Yuanbao cookies or deploy
        # a third-party share-link relay with unrelated account credentials.
        query = parse_qs(urlsplit(target.url).query)
        args = ({key: query[key][0] for key in ("oid", "nid", "eid") if query.get(key)}
                if urlsplit(target.url).path == "/web/pages/feed" else {"url": target.url})
        result = await self.request("/api/channels/feed/profile", **args)
        obj = result.get("object")
        if not isinstance(obj, dict):
            raise ValueError("微信页面没有返回可核实的作品详情；短链可能需在微信打开后改用作品完整链接")
        requested_id = query.get("oid", [""])[0]
        if requested_id.isascii() and requested_id.isdigit() and str(obj.get("id")) != requested_id:
            raise ValueError("视频号详情与链接中的作品ID不一致")
        return self.candidate(obj, target.url)

    async def author_works(self, author_id: str, max_videos: int) -> AuthorWorks:
        identity(author_id, FINDER_ID, "作者ID")
        if max_videos not in (10, 30):
            raise ValueError("仅支持10或30条采集上限")
        await self.require_page()
        found, seen, cursors = [], set(), set()
        marker, stop, pages, second_page_new = "", "page_limit", 0, 0
        for _ in range(10):
            page = await self.request("/api/channels/contact/feed/list", username=author_id, next_marker=marker)
            pages += 1
            objects = page.get("object")
            if not isinstance(objects, list):
                raise ValueError("微信页面未返回兼容的作者作品列表")
            new = 0
            for obj in objects:
                if not isinstance(obj, dict):
                    raise ValueError("视频号作品列表包含无效记录")
                work = identity(obj.get("id"), WORK_ID, "作品ID")
                author = identity((obj.get("contact") or {}).get("username"), FINDER_ID, "作者ID")
                if author != author_id:
                    raise ValueError("视频号作品列表包含不同作者，停止采集")
                if work in seen:
                    continue
                if not (obj.get("objectDesc") or {}).get("media"):
                    detail = await self.request("/api/channels/feed/profile", oid=work, nid=str(obj.get("objectNonceId") or ""))
                    obj = detail.get("object") or {}
                    if str(obj.get("id")) != work or (obj.get("contact") or {}).get("username") != author_id:
                        raise ValueError("视频号详情与列表身份不一致")
                found.append(self.candidate(obj))
                seen.add(work)
                new += 1
                if len(found) >= max_videos:
                    break
            if pages == 2:
                second_page_new = new
            if len(found) >= max_videos:
                stop = "requested_limit"
                break
            flag = page.get("continueFlag")
            if flag in (0, "0", False):
                stop = "end_of_list"
                break
            if flag not in (1, "1", True):
                raise ValueError("视频号分页状态不兼容，未把未知状态当作列表结束")
            next_marker = page.get("lastBuffer")
            if not isinstance(next_marker, str) or not next_marker:
                raise ValueError("视频号分页缺少下一页游标")
            if next_marker in cursors:
                stop = "repeated_cursor"
                break
            if not new:
                stop = "no_new_works"
                break
            cursors.add(next_marker)
            marker = next_marker
        return AuthorWorks(author_id, found, pages, stop, second_page_new_ids=second_page_new)

    async def download(self, handle: str, destination: Path, *, checkpoint=None, max_bytes=200_000_000):
        """Read only this collector's verified handle via its fixed loopback /play.

        The independent service supplies playable bytes. Never accept arbitrary
        loopback URLs, redirects, local filenames, or a remote media redirect.
        """
        if handle not in self._media:
            raise InvalidMedia("视频号媒体不属于本次已核实的作品")
        url, key = self._media[handle]
        params = {"url": url}
        if key:
            params["key"] = key
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_suffix(".part")
        digest, size = hashlib.sha256(), 0
        try:
            async with self.client(httpx.Timeout(90, connect=5)) as client:
                async with client.stream("GET", self.base_url + "/play", params=params) as response:
                    if response.status_code != 200:
                        raise InvalidMedia("视频号本机播放服务未返回媒体；请在微信检查作品是否可播放")
                    with part.open("wb") as output:
                        async for chunk in response.aiter_bytes(256 * 1024):
                            if checkpoint:
                                await checkpoint()
                            size += len(chunk)
                            if size > max_bytes:
                                raise InvalidMedia("视频号媒体超过200MB限制")
                            output.write(chunk)
                            digest.update(chunk)
            await asyncio.to_thread(probe_media, part)
            part.replace(destination)
            return {"size_bytes": size, "sha256": digest.hexdigest()}
        except httpx.HTTPError:
            raise InvalidMedia("视频号媒体传输失败，请检查本机采集服务并恢复任务") from None
        finally:
            part.unlink(missing_ok=True)
