"""微信读书扫码登录：申请二维码 → 后台轮询 → auth_code 换票 → 写入本地凭据文件。

凭据文件与 app.tools.wechat_source 共用（settings.wechat_credentials_path），
扫码成功后新凭据立即覆盖旧账号，抓取侧下一轮自动生效，无需重启。
协议对齐微信读书 App 扫码登录（wxab9b71ad2b90ff34），纯 httpx 实现，无浏览器依赖。
"""

import asyncio
import hashlib
import logging
import random
import time
import uuid as uuidlib
from typing import Any

import httpx

from app.policy.config import settings

logger = logging.getLogger(__name__)

_WX_APPID = "wxab9b71ad2b90ff34"
_WX_SCOPE = "snsapi_userinfo,snsapi_timeline,snsapi_friend,snsapi_favorites"
_APP_UA = "WeRead/7.5.0 (Android; 33; arm64-v8a)"
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_DEVICE_NAMES = ("Pixel 8", "Xiaomi 14", "OnePlus 12", "HUAWEI Mate 60", "vivo X100")
_POLL_TIMEOUT_SECONDS = 300.0

_state: dict[str, Any] = {
    "status": "idle",  # idle / scanning / scanned / success / failed / expired
    "message": "",
    "qrcode_url": "",
    "uuid": "",
    "nickname": "",
}
_login_task: asyncio.Task | None = None


def get_login_state() -> dict[str, Any]:
    return dict(_state)


def _set_state(**updates) -> None:
    _state.update(updates)


async def _get(url: str, *, headers: dict, timeout: float) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        return await client.get(url, headers=headers)


async def _post(url: str, *, json_body: dict, headers: dict, timeout: float) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        return await client.post(url, json=json_body, headers=headers)


def _device_profile() -> dict[str, str]:
    return {
        "deviceId": hashlib.md5(uuidlib.uuid4().bytes).hexdigest(),
        "deviceName": random.choice(_DEVICE_NAMES),
        "installId": str(uuidlib.uuid4()),
        "userAgent": _APP_UA,
    }


async def _fetch_qrcode() -> dict[str, str]:
    """申请登录二维码：wxticket → sdk/qrconnect，返回 {uuid, qrcode_url}。"""
    ticket_response = await _get(
        "https://i.weread.qq.com/wxticket?nonceStr=weread",
        headers={"User-Agent": _APP_UA},
        timeout=settings.wechat_source_timeout_seconds,
    )
    ticket = ticket_response.json()
    query = httpx.QueryParams(
        {
            "appid": _WX_APPID,
            "noncestr": "weread",
            "timestamp": ticket["timeStamp"],
            "scope": _WX_SCOPE,
            "signature": ticket["signature"],
        }
    )
    qr_response = await _get(
        f"https://open.weixin.qq.com/connect/sdk/qrconnect?{query}",
        headers={"User-Agent": _APP_UA},
        timeout=settings.wechat_source_timeout_seconds,
    )
    data = qr_response.json()
    uuid_val = str(data.get("uuid") or "")
    if not uuid_val:
        raise ValueError("生成二维码失败：微信未返回 uuid")
    b64 = (data.get("qrcode") or {}).get("qrcodebase64") or ""
    qrcode_url = (
        f"data:image/jpeg;base64,{b64}"
        if b64
        else f"https://open.weixin.qq.com/connect/qrcode/{uuid_val}"
    )
    return {"uuid": uuid_val, "qrcode_url": qrcode_url}


def _anti_replay_signature(device_id: str, timestamp: int, rand_val: int) -> str:
    return hashlib.sha256(f"{timestamp}{device_id}{rand_val}".encode()).hexdigest()


async def _exchange_token(auth_code: str, profile: dict[str, str]) -> dict[str, Any]:
    """用扫码回调的 auth_code 换取微信读书 accessToken/refreshToken。"""
    timestamp = int(time.time() * 1000)
    rand_val = random.randint(0, 999)
    payload = {
        "code": auth_code,
        "deviceId": profile["deviceId"],
        "trackId": "",
        "timestamp": timestamp,
        "random": rand_val,
        "signature": _anti_replay_signature(profile["deviceId"], timestamp, rand_val),
        "wxToken": 1,
        "appFirstInstall": 0,
        "virtualChannelId": "",
        "installId": profile["installId"],
        "isFromQrcode": 1,
        "isAutoLogout": 0,
        "deviceName": "Android",
        "deviceType": 1,
    }
    response = await _post(
        "https://i.weread.qq.com/login",
        json_body=payload,
        headers={"User-Agent": profile["userAgent"], "Content-Type": "application/json; charset=UTF-8"},
        timeout=settings.wechat_source_timeout_seconds,
    )
    data = response.json()
    if not data.get("vid") or not data.get("accessToken"):
        raise ValueError(f"换取微信读书凭据失败：{data.get('errmsg') or data}")
    return data


def _save_account(login_info: dict[str, Any], profile: dict[str, str]) -> str:
    """凭据写入本地文件：同 vid 覆盖，保留其他账号；容器格式沿用原文件（list）。"""
    from app.policy.tools.wechat_source import (
        _credentials_path,
        _load_credentials,
        _save_credentials,
    )

    try:
        accounts, _ = _load_credentials()
    except ValueError:
        accounts = []
    vid = str(login_info["vid"])
    nickname = str((login_info.get("user") or {}).get("name") or f"微信读书用户_{vid}")
    account = {
        "id": f"acc_weread_{vid}",
        "vid": vid,
        "accessToken": login_info.get("accessToken"),
        "token": login_info.get("accessToken"),
        "skey": login_info.get("skey") or login_info.get("accessToken"),
        "refreshToken": login_info.get("refreshToken"),
        "deviceId": profile["deviceId"],
        "deviceName": profile["deviceName"],
        "installId": profile["installId"],
        "userAgent": profile["userAgent"],
        "nickname": nickname,
        "avatar": str((login_info.get("user") or {}).get("avatar") or ""),
        "status": "active",
        "failures": 0,
        "last_error": None,
        "save_time": time.time(),
    }
    accounts = [acc for acc in accounts if str(acc.get("vid")) != vid]
    accounts.insert(0, account)
    _save_credentials(accounts)
    logger.info("微信读书扫码登录凭据已写入 %s（vid=%s）", _credentials_path(), vid)
    return nickname


async def _activate_new_account(account: dict[str, Any]) -> None:
    """模拟真机在线同步，激活新设备会话，避免随后抓取命中 -2041。"""
    from app.policy.tools.wechat_source import _activate_session

    try:
        await _activate_session(account)
    except Exception as error:  # noqa: BLE001 - 激活失败不阻断登录结果
        logger.warning("登录后激活终端会话异常：%s", error)


async def _poll_login(uuid_val: str, profile: dict[str, str]) -> None:
    poll_url = f"https://long.open.weixin.qq.com/connect/l/qrconnect?f=json&uuid={uuid_val}"
    deadline = time.monotonic() + _POLL_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            response = await _get(
                poll_url,
                headers={"User-Agent": _BROWSER_UA},
                timeout=settings.wechat_source_timeout_seconds,
            )
            data = response.json()
        except (httpx.HTTPError, ValueError):
            await asyncio.sleep(1)
            continue
        errcode = data.get("wx_errcode", data.get("errcode"))
        if errcode == 405:  # 授权成功
            _set_state(status="scanning", message="授权成功，正在换取微信读书凭据…")
            try:
                login_info = await _exchange_token(str(data.get("wx_code") or ""), profile)
                nickname = _save_account(login_info, profile)
                await _activate_new_account(
                    {
                        "vid": str(login_info["vid"]),
                        "accessToken": login_info.get("accessToken"),
                        "skey": login_info.get("skey") or login_info.get("accessToken"),
                        "deviceId": profile["deviceId"],
                    }
                )
                _set_state(
                    status="success",
                    message=f"登录成功，欢迎 {nickname}",
                    nickname=nickname,
                )
            except Exception as error:
                logger.exception("扫码登录换票失败", exc_info=error)
                _set_state(status="failed", message=f"登录失败：{error}")
            return
        if errcode == 404:
            _set_state(status="scanned", message="已扫码，请在手机微信上点击确认")
        elif errcode in (402, 403):
            _set_state(status="expired", message="二维码已过期，请重新获取")
            return
        # 408 / 其他：继续等待扫码
    _set_state(status="expired", message="扫码超时，请重新获取二维码")


async def start_qr_login() -> dict[str, Any]:
    """获取二维码并启动后台轮询；重复调用会取消上一次未完成的登录。"""
    global _login_task
    await cancel_qr_login()
    try:
        qr = await _fetch_qrcode()
    except httpx.HTTPError as error:
        _set_state(status="failed", message=f"连接微信/微信读书失败：{error}", qrcode_url="")
        raise ValueError(f"获取二维码失败：{error}") from error
    profile = _device_profile()
    _set_state(
        status="scanning",
        message="请使用微信扫描二维码授权登录",
        qrcode_url=qr["qrcode_url"],
        uuid=qr["uuid"],
    )
    _login_task = asyncio.create_task(_poll_login(qr["uuid"], profile))
    return get_login_state()


async def cancel_qr_login() -> None:
    global _login_task
    if _login_task is not None and not _login_task.done():
        _login_task.cancel()
    _login_task = None
    if _state.get("status") in ("scanning", "scanned"):
        _set_state(status="idle", message="已取消登录", qrcode_url="")


def account_status() -> dict[str, Any]:
    """当前本地凭据的登录态，供前端展示。"""
    from app.policy.tools.wechat_source import _load_credentials

    try:
        accounts, index = _load_credentials()
    except ValueError as error:
        return {"logged_in": False, "message": str(error), "nickname": ""}
    account = accounts[index]
    return {
        "logged_in": True,
        "message": "登录有效",
        "nickname": str(account.get("nickname") or account.get("vid") or ""),
    }


__all__ = [
    "account_status",
    "cancel_qr_login",
    "get_login_state",
    "start_qr_login",
]
