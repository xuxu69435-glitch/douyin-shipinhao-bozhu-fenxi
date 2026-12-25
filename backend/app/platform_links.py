"""Recognize supported sources without guessing identities from display names."""

import re
from urllib.parse import parse_qs, urlencode, urlsplit

from .links import InvalidDouyinLink, ParsedLink, URL_PATTERN, parse_douyin_input


FINDER_ID = re.compile(r"[A-Za-z0-9_.-]{1,180}@finder")


def parse_channels_input(text: str) -> ParsedLink:
    if len(text) > 5000:
        raise ValueError("分享文本过长（最多5000字符）")
    for raw in URL_PATTERN.findall(text):
        try:
            url = urlsplit(raw.rstrip(".,!?:;)"))
            if (url.scheme != "https" or url.username or url.password or url.port not in (None, 443)
                    or url.hostname not in {"weixin.qq.com", "channels.weixin.qq.com"}):
                continue
        except ValueError:
            continue
        if url.hostname == "weixin.qq.com" and re.fullmatch(r"/sph/[A-Za-z0-9_-]{3,100}/?", url.path):
            return ParsedLink(platform="wxchannels", kind="video", url=f"https://weixin.qq.com{url.path}")
        query = parse_qs(url.query)
        if url.hostname != "channels.weixin.qq.com":
            continue
        if url.path == "/finder-preview/pages/sph" and re.fullmatch(r"[A-Za-z0-9_-]{3,100}", query.get("id", [""])[0]):
            return ParsedLink(platform="wxchannels", kind="video",
                url="https://weixin.qq.com/sph/" + query["id"][0])
        if url.path == "/web/pages/feed" and (query.get("eid") or (query.get("oid") and query.get("nid"))):
            # Nonce/encrypted IDs are input to the service, not verified stable work IDs.
            keys = {key: query[key][0] for key in ("oid", "nid", "eid") if query.get(key)}
            return ParsedLink(platform="wxchannels", kind="video",
                url="https://channels.weixin.qq.com/web/pages/feed?" + urlencode(keys))
        if url.path == "/web/pages/profile":
            author = query.get("username", [""])[0]
            if FINDER_ID.fullmatch(author):
                return ParsedLink(platform="wxchannels", kind="profile", platform_id=author,
                    url="https://channels.weixin.qq.com/web/pages/profile?" + urlencode({"username": author}))
    raise ValueError("未找到可识别的视频号作品或主页链接；聊天内的视频号卡片需先取得分享链接，昵称不能代替作者ID")


def parse_platform_input(text: str) -> ParsedLink:
    try:
        return parse_douyin_input(text)
    except InvalidDouyinLink:
        return parse_channels_input(text)
