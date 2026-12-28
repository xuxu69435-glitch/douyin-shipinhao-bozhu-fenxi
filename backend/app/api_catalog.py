"""Discover models from a compatible provider, independently of generation."""
import asyncio
import json

import httpx


class CatalogError(ValueError):
    pass


def _text(value, key):
    if (not isinstance(value, str) or not value.strip() or len(value) > 200
            or not value.isprintable() or (key and key in value)):
        return ""
    return value.strip()


def _page(payload, key):
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("data", payload.get("models"))
    else:
        rows = None
    if not isinstance(rows, list):
        raise CatalogError("服务商未返回模型列表，请检查基础地址或手动填写模型 ID。")
    models = {}
    for row in rows:
        if isinstance(row, str):
            row = {"id": row}
        if not isinstance(row, dict):
            continue
        slug = _text(row.get("id") or row.get("slug") or row.get("model") or row.get("name"), key)
        if slug:
            name = _text(row.get("display_name") or row.get("displayName") or row.get("name"), key)
            models.setdefault(slug, name or slug)
    if rows and not models:
        raise CatalogError("列表中没有可识别的模型 ID，可手动填写。")
    if not isinstance(payload, dict):
        return models, {}
    # Only accept cursor values. Never send the credential to a provider-supplied URL.
    for field, param in (("next_cursor", "cursor"), ("next_page_token", "page_token"), ("nextPageToken", "pageToken")):
        if payload.get(field):
            cursor = payload[field]
            if not isinstance(cursor, str) or len(cursor) > 2048 or (key and key in cursor):
                raise CatalogError("服务商返回了无效的翻页标识。")
            return models, {param: cursor}
    if payload.get("has_more") is True:
        last = _text(payload.get("last_id"), key) or next(reversed(models), None)
        if not last:
            raise CatalogError("服务商未提供下一页标识。")
        return models, {"after": last}
    return models, {}


async def read_api_models(base_url: str, key: str | None):
    if key is None:
        from .runtime_settings import RuntimeSettings
        base_url = RuntimeSettings(LOCAL_BASE_URL=base_url).LOCAL_BASE_URL
    elif not key or not key.isascii() or not key.isprintable():
        raise CatalogError("API 密钥格式无效，请检查空格和换行。")
    endpoint = base_url + "/models"
    headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
    if key:
        headers["Authorization"] = "Bearer " + key
    found, params, seen = {}, {}, set()
    remaining = 8 * 1024 * 1024
    try:
        async with asyncio.timeout(35), httpx.AsyncClient(timeout=16, follow_redirects=False, trust_env=False) as client:
            for _ in range(20):
                async with client.stream("GET", endpoint, headers=headers, params=params) as response:
                    response.raise_for_status()
                    buf = bytearray()
                    async for chunk in response.aiter_bytes():
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise CatalogError("模型目录超过读取上限，请手动填写模型 ID。")
                        buf.extend(chunk)
                page, params = _page(json.loads(buf), key)
                found.update(page)
                if not params:
                    return [{"slug": slug, "displayName": found[slug]} for slug in sorted(found, key=str.casefold)]
                position = tuple(params.items())
                if position in seen:
                    break
                seen.add(position)
            raise CatalogError("目录分页重复或超过 20 页，未采用不完整列表。请手动填写模型 ID。")
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if key is None and code in (401, 403):
            raise CatalogError("本地服务要求身份验证。如需密钥，请使用兼容 API 服务。") from None
        hint = ("请检查密钥和列出模型的权限" if code in (401,403) else
                "请检查基础地址和 /models 支持情况" if code in (404,405) else
                "请稍后刷新" if code == 429 else "请检查服务地址")
        raise CatalogError(f"读取模型列表失败（HTTP {code}）。{hint}，也可手动填写 ID。") from None
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError):
        raise CatalogError("无法连接模型服务，请检查地址和网络，或手动填写模型 ID。") from None
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        raise CatalogError("服务商返回的模型列表格式无效，可手动填写模型 ID。") from None
