import asyncio
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

import httpx
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.tools import tool

from app.policy.config import settings


def _response_data(response: httpx.Response, *required: str) -> dict:
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as error:
        raise ValueError(
            f"MinerU API 返回非 JSON 响应（HTTP {response.status_code}）"
        ) from error
    data = payload.get("data")
    missing = [
        field for field in required if not isinstance(data, dict) or field not in data
    ]
    if payload.get("code", 0) != 0 or not isinstance(data, dict) or missing:
        details = [f"code={payload.get('code', 'unknown')}"]
        if payload.get("msg"):
            details.append(f"msg={payload['msg']}")
        if payload.get("trace_id"):
            details.append(f"trace_id={payload['trace_id']}")
        if missing:
            details.append(f"缺少字段={','.join(missing)}")
        raise ValueError(f"MinerU API 返回错误（{', '.join(details)}）")
    return data


def handle_mineru_error(error: Exception, _: ToolCallRequest) -> str | None:
    if isinstance(error, ValueError):
        return (
            f"MinerU 未能解析该附件：{error}。"
            "请跳过此附件，继续使用网页正文或其他附件完成任务。"
        )
    return None


@tool
async def parse_document_with_mineru(source: str) -> str:
    """解析 PDF、Office 附件或正文图片；禁止传入普通 HTML 文章页。"""
    if source.startswith(("http://", "https://")) and urlsplit(
        source
    ).path.lower().endswith(
        (".html", ".htm", ".jsp", ".jspx", ".asp", ".aspx", ".php")
    ):
        raise ValueError("传入的是普通网页而不是附件，请直接使用已有网页正文")
    base_url = settings.mineru_api_url.rstrip("/")
    headers = {"Authorization": f"Bearer {settings.mineru_api_token.strip()}"}
    async with httpx.AsyncClient(
        timeout=60, follow_redirects=True, trust_env=False
    ) as client:
        if source.startswith(("http://", "https://")):
            response = await client.post(
                f"{base_url}/extract/task",
                headers=headers,
                json={"url": source, "model_version": "vlm"},
            )
            task_id = _response_data(response, "task_id")["task_id"]
            while True:
                response = await client.get(
                    f"{base_url}/extract/task/{task_id}", headers=headers
                )
                result = _response_data(response, "state")
                if result["state"] == "done":
                    break
                if result["state"] == "failed":
                    raise ValueError(result.get("err_msg") or "MinerU 解析失败")
                await asyncio.sleep(3)
        else:
            path = Path(source)
            response = await client.post(
                f"{base_url}/file-urls/batch",
                headers=headers,
                json={"files": [{"name": path.name}], "model_version": "vlm"},
            )
            data = _response_data(response, "batch_id", "file_urls")
            content = await asyncio.to_thread(path.read_bytes)
            response = await client.put(data["file_urls"][0], content=content)
            response.raise_for_status()
            while True:
                response = await client.get(
                    f"{base_url}/extract-results/batch/{data['batch_id']}",
                    headers=headers,
                )
                items = _response_data(response).get("extract_result") or []
                if items and items[0]["state"] == "done":
                    result = items[0]
                    break
                if items and items[0]["state"] == "failed":
                    raise ValueError(items[0].get("err_msg") or "MinerU 解析失败")
                await asyncio.sleep(3)

        response = await client.get(result["full_zip_url"])
        response.raise_for_status()
        with ZipFile(BytesIO(response.content)) as archive:
            path = next(name for name in archive.namelist() if name.endswith("full.md"))
            return archive.read(path).decode("utf-8-sig")


__all__ = ["handle_mineru_error", "parse_document_with_mineru"]
