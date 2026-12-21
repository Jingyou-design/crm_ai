import base64
import hashlib
import json
import random
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from app.policy.config import settings

_BASE_URL = "https://i.weread.qq.com"
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_REVIEW_ID = re.compile(r"^MP_WXS_[0-9]+_(?P<short_id>[A-Za-z0-9_~-]{15,})$")
_SBOX = bytes.fromhex(
    "34ca55401db693c63130293532a7b811c2b516fa8bb124a4109004e908f83b8a"
    "9c8c44f9bc5c69e2a1dad2d37589f71e2d5056d77253bf22fb200f012e45876e"
    "6648f2e0cdfe67a943f49451cea54aee13268eccaa33145d0e39bbcf912b814de"
    "a99ec1a2c85c5d936744b18e1f13d9d419fb4170dd64cbedcaf972877f062ff71"
    "c1c8278f6c68a89be6591c1b1209984e3f063700ba1f0a192fc9d5d057496ffd"
    "25e4610c42cb96645fdbad60238d9a6dc3c45e3eb9926abd5b077f7695ed4fab"
    "847a80e778c7e5eb73836bfc38467d4765b352633a05d1efa3a6de9e3c02aeb"
    "27ba0f6f32ac0ac86035a540bf582d47ee3dfb0d8dd21e87c88a2795870b715"
)


def _credentials_path() -> Path:
    return Path(settings.wechat_credentials_path)


def _load_credentials() -> tuple[list[dict], int]:
    path = _credentials_path()
    if not path.exists():
        raise ValueError(f"缺少微信读书登录凭据：{path}")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    accounts = raw if isinstance(raw, list) else raw.get("accounts", [])
    index = next(
        (
            index
            for index, account in enumerate(accounts)
            if account.get("status", "active") == "active"
            and (account.get("accessToken") or account.get("refreshToken"))
        ),
        -1,
    )
    if index < 0:
        raise ValueError("微信读书登录已失效，请更新本地登录凭据")
    return accounts, index


def _save_credentials(accounts: list[dict]) -> None:
    path = _credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(accounts, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _headers(account: dict) -> dict[str, str]:
    token = str(account.get("accessToken") or account.get("token") or "")
    skey = str(account.get("skey") or token)
    vid = str(account.get("vid") or "")
    return {
        "User-Agent": _BROWSER_UA,
        "Content-Type": "application/json; charset=UTF-8",
        "vid": vid,
        "accessToken": token,
        "skey": skey,
        "Cookie": f"wr_vid={vid}; wr_skey={skey}",
    }


def _signature(values: list[str]) -> str:
    items = [bytes(_SBOX[byte] for byte in value.encode()) for value in values]
    items.append(b"5a6f1")
    joined = b"".join(sorted(items))
    shift = 0
    for byte in joined:
        shift ^= byte
    shifted = bytearray(len(joined))
    for index, byte in enumerate(joined):
        shifted[(index + shift % 11) % len(joined)] = byte
    first = hashlib.sha256(shifted).hexdigest().encode()
    shift = 0
    for byte in first:
        shift ^= byte
    shifted = bytearray(len(first))
    for index, byte in enumerate(first):
        shifted[(index + shift % 11) % len(first)] = byte
    return hashlib.sha256(shifted).hexdigest()


async def _refresh_account(accounts: list[dict], index: int) -> dict:
    account = accounts[index]
    refresh_token = str(account.get("refreshToken") or "")
    if not refresh_token:
        raise ValueError("微信读书登录已过期且缺少刷新凭据")
    timestamp = int(time.time() * 1000)
    random_value = random.randint(0, 999)
    device_id = str(account.get("deviceId") or "410515152")
    payload = {
        "refreshToken": refresh_token,
        "deviceId": device_id,
        "wxToken": 0,
        "inBackground": 0,
        "trackId": "",
        "kickType": 1,
        "refCgi": "",
        "timestamp": timestamp,
        "random": random_value,
        "signature": _signature(
            ["", device_id, str(timestamp), str(random_value), refresh_token]
        ),
        "virtualChannelId": "",
        "deviceName": str(account.get("deviceName") or "Android"),
    }
    async with httpx.AsyncClient(
        timeout=settings.wechat_source_timeout_seconds, trust_env=False
    ) as client:
        response = await client.post(
            f"{_BASE_URL}/login",
            json=payload,
            headers={
                "User-Agent": "WeRead/7.5.0 (Android; 33; arm64-v8a)",
                "Content-Type": "application/json; charset=UTF-8",
            },
        )
    data = response.json()
    if response.status_code != 200 or not data.get("accessToken"):
        raise ValueError("微信读书登录已过期，请重新登录后更新凭据")
    account.update(
        accessToken=data["accessToken"],
        token=data["accessToken"],
        skey=data.get("skey") or data["accessToken"],
        refreshToken=data.get("refreshToken") or refresh_token,
        status="active",
    )
    _save_credentials(accounts)
    return account


async def _activate_session(account: dict) -> None:
    async with httpx.AsyncClient(
        base_url=_BASE_URL,
        headers=_headers(account),
        timeout=settings.wechat_source_timeout_seconds,
        trust_env=False,
    ) as client:
        await client.post(
            "/mobileSync",
            json={"shelf": 0, "bookInventory": 0, "inBackground": 0},
        )
        await client.get("/shelf/sync", params={"synckey": 0})
        await client.get("/mp/list", params={"listType": 0, "count": 50, "synckey": 0})


async def _request(method: str, path: str, **kwargs) -> dict:
    accounts, index = _load_credentials()
    account = accounts[index]
    if not account.get("accessToken"):
        account = await _refresh_account(accounts, index)
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(
                base_url=_BASE_URL,
                headers=_headers(account),
                timeout=settings.wechat_source_timeout_seconds,
                trust_env=False,
            ) as client:
                response = await client.request(method, path, **kwargs)
        except httpx.TransportError as error:
            raise ValueError(f"连接微信读书失败：{error}") from error
        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {}
        if response.status_code == 401 and attempt == 0:
            account = await _refresh_account(accounts, index)
            continue
        if response.status_code == 499 and "-2041" in response.text and attempt == 0:
            await _activate_session(account)
            continue
        if not response.is_success:
            raise ValueError(
                str(
                    data.get("errmsg")
                    or data.get("error")
                    or f"微信读书接口错误：{response.status_code}"
                )
            )
        return data
    raise ValueError("微信读书登录验证失败")


def _book_id_to_biz(book_id: str) -> str:
    if book_id.startswith("MP_WXS_") and book_id.removeprefix("MP_WXS_").isdigit():
        return base64.b64encode(book_id.removeprefix("MP_WXS_").encode()).decode()
    return book_id


def _biz_to_book_id(value: str) -> str:
    if value.startswith("MP_"):
        return value
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4)).decode()
        return f"MP_WXS_{decoded}" if decoded.isdigit() else value
    except (ValueError, UnicodeDecodeError):
        return value


def _account_result(info: dict, book_id: str, fakeid: str = "") -> dict:
    biz = fakeid or _book_id_to_biz(book_id)
    return {
        "fakeid": biz,
        "bookId": book_id,
        "nickname": str(info.get("title") or "微信公众号"),
        "alias": biz,
        "round_head_img": str(info.get("cover") or ""),
        "signature": str(info.get("intro") or ""),
    }


async def search_accounts(keyword: str) -> dict:
    keyword = keyword.strip()
    if keyword.startswith(("http://", "https://")):
        query = parse_qs(urlparse(keyword).query)
        fakeid = str((query.get("__biz") or [""])[0])
        book_id = _biz_to_book_id(fakeid) if fakeid else ""
        if not book_id:
            data = await _request("POST", "/mp/getreviewid", json={"urls": [keyword]})
            book_id = str(data.get("bookId") or "")
            if not book_id and data.get("reviewIds"):
                book_id = str(data["reviewIds"][0].get("bookId") or "")
        if not book_id:
            raise ValueError("未能从该链接解析出微信公众号信息")
        info = await _request("GET", "/book/info", params={"bookId": book_id})
        results = [_account_result(info, book_id, fakeid)]
        return {"results": results, "total": 1}

    data = await _request(
        "GET",
        "/store/search",
        params={"keyword": keyword, "scope": 2, "v": 2, "count": 20},
    )
    books = data.get("books", [])
    if not books:
        data = await _request(
            "GET",
            "/store/search",
            params={"keyword": keyword, "v": 2, "count": 20},
        )
        books = [
            item
            for item in data.get("books", [])
            if str(item.get("bookInfo", {}).get("bookId") or "").startswith("MP_")
        ]
    results = []
    for item in books:
        info = item.get("bookInfo", {})
        book_id = str(info.get("bookId") or "")
        if book_id:
            results.append(_account_result(info, book_id))
    return {"results": results, "total": len(results)}


async def fetch_articles(fakeid: str) -> list[dict]:
    book_id = _biz_to_book_id(fakeid)
    data = await _request(
        "GET",
        "/mp/chapters",
        params={
            "bookId": book_id,
            "count": 20,
            "offset": 0,
            "pf": "android",
            "synckey": 0,
        },
    )
    items = data.get("data") or data.get("chapters") or data.get("list") or []
    articles = []
    for item in items[:20]:
        info = item.get("mpInfo", {})
        match = _REVIEW_ID.fullmatch(str(item.get("reviewId") or ""))
        title = str(info.get("title") or item.get("title") or "").strip()
        if not title or not match:
            continue
        articles.append(
            {
                "section": "公众号文章",
                "title": title,
                "url": f"https://mp.weixin.qq.com/s/{match.group('short_id').replace('~', '_')}",
                "date": _article_date(item.get("createTime") or info.get("time")),
            }
        )
    return articles


def _article_date(value) -> str | None:
    try:
        return (
            datetime.fromtimestamp(int(value), UTC).date().isoformat()
            if value
            else None
        )
    except (TypeError, ValueError, OSError):
        return None


__all__ = ["fetch_articles", "search_accounts"]
