import asyncio
import time
from urllib.parse import urlparse

import httpx
from lxml import html

from app.policy import database
from app.policy.api.schema import WechatDraftSyncRequest, WechatDraftSyncResult
from app.policy.config import settings

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 "
    "Safari/537.36 Edg/141.0.0.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}
WECHAT_API_BASE = "https://api.weixin.qq.com"
_wechat_token = ""
_wechat_token_expires_at = 0.0
_wechat_token_lock = asyncio.Lock()


def _is_wechat_article(url: str) -> bool:
    return (urlparse(url).hostname or "").lower() == "mp.weixin.qq.com"


def _extract_wechat_article(raw_html: str, source_url: str) -> str:
    document = html.fromstring(raw_html)
    nodes = document.xpath('//*[@id="js_content"]')
    if not nodes:
        raise ValueError("微信公众号正文读取失败，请稍后重试或完成微信验证")
    content = nodes[0]
    for node in content.xpath(".//script|.//style|.//noscript|.//template"):
        node.drop_tree()
    for image in content.xpath(".//img[@data-src]"):
        image.set("src", image.attrib.pop("data-src"))
    for source in content.xpath(".//source[@data-srcset]"):
        source.set("srcset", source.attrib.pop("data-srcset"))
    content.make_links_absolute(source_url)
    return html.tostring(content, encoding="unicode", method="html")


def _extract_source_html(raw_html: str, source_url: str) -> str:
    if _is_wechat_article(source_url):
        return _extract_wechat_article(raw_html, source_url)
    return raw_html


async def _wechat_access_token(*, force: bool = False) -> str:
    global _wechat_token, _wechat_token_expires_at
    if not force and _wechat_token and time.monotonic() < _wechat_token_expires_at:
        return _wechat_token
    async with _wechat_token_lock:
        if not force and _wechat_token and time.monotonic() < _wechat_token_expires_at:
            return _wechat_token
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(
                    f"{WECHAT_API_BASE}/cgi-bin/token",
                    params={
                        "grant_type": "client_credential",
                        "appid": settings.wechat_app_id.strip(),
                        "secret": settings.wechat_app_secret.strip(),
                    },
                )
        except httpx.TransportError as error:
            detail = str(error) or error.__class__.__name__
            raise ValueError(f"连接微信接口失败：{detail}") from error
        response.raise_for_status()
        data = response.json()
        if code := int(data.get("errcode") or 0):
            raise ValueError(f"微信接口错误 {code}：{data.get('errmsg', '未知错误')}")
        _wechat_token = str(data.get("access_token") or "")
        if not _wechat_token:
            raise ValueError("微信接口未返回 access_token")
        _wechat_token_expires_at = time.monotonic() + max(
            60, int(data.get("expires_in") or 7200) - 300
        )
        return _wechat_token


async def _wechat_post(path: str, *, payload: dict | None = None) -> dict:
    for attempt in range(2):
        token = await _wechat_access_token(force=attempt > 0)
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                f"{WECHAT_API_BASE}{path}",
                params={"access_token": token},
                json=payload,
            )
        data = response.json() if response.content else {}
        code = int(data.get("errcode") or 0)
        if code in {40001, 40014, 42001} and attempt == 0:
            continue
        response.raise_for_status()
        if code:
            raise ValueError(f"微信接口错误 {code}：{data.get('errmsg', '未知错误')}")
        return data
    raise ValueError("微信 access_token 刷新失败")


async def sync_wechat_draft(request: WechatDraftSyncRequest) -> WechatDraftSyncResult:
    articles = []
    for index, article in enumerate(request.articles):
        thumb_media_id = article.thumb_media_id.strip()
        if not thumb_media_id:
            raise ValueError(f"第 {index + 1} 篇稿件还没有封面")
        articles.append(
            {
                "title": article.title,
                "author": article.author,
                "digest": article.digest,
                "content": article.content_html,
                "content_source_url": article.content_source_url,
                "thumb_media_id": thumb_media_id,
                "show_cover_pic": 1 if index == 0 else 0,
                "need_open_comment": 0,
                "only_fans_can_comment": 0,
            }
        )
    data = await _wechat_post("/cgi-bin/draft/add", payload={"articles": articles})
    media_id = str(data.get("media_id") or "")
    if not media_id:
        raise ValueError("微信接口未返回草稿 media_id")
    return WechatDraftSyncResult(media_id=media_id, article_count=len(articles))


async def collect_draft_html(
    notification_id: int, *, queued: bool = False
) -> tuple[dict, str, str]:
    item = database.get_notifications_by_ids([notification_id])[0]
    if not queued and item["review_status"] != "approved":
        raise database.NotificationReviewConflict("通知审核通过后才能生成稿件")
    async with httpx.AsyncClient(
        timeout=30, follow_redirects=True, headers=HEADERS
    ) as client:
        headers = (
            {
                "Referer": "https://mp.weixin.qq.com/",
                "Sec-Fetch-Site": "same-origin",
            }
            if "mp.weixin.qq.com" in item["url"]
            else None
        )
        response = await client.get(item["url"], headers=headers)
        response.raise_for_status()
    source_url = str(response.url)
    if _is_wechat_article(source_url) and "wappoc_appmsgcaptcha" in source_url:
        raise ValueError("微信公众号正文读取失败，请稍后重试或完成微信验证")
    return item, source_url, _extract_source_html(response.text, source_url)


__all__ = ["collect_draft_html", "sync_wechat_draft"]
