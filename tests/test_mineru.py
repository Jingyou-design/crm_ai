import asyncio
import json
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import httpx
import pytest

from app.policy.config import settings
from app.policy.tools.mineru import handle_mineru_error, parse_document_with_mineru


def _result_zip() -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("result/full.md", "# 解析结果\n\n正文")
    return output.getvalue()


async def _run(source: str, handler) -> str:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with (
        patch.object(settings, "mineru_api_url", "https://mineru.example/api/v4"),
        patch.object(settings, "mineru_api_token", "test-token"),
        patch("app.policy.tools.mineru.httpx.AsyncClient", return_value=client),
    ):
        return await parse_document_with_mineru.coroutine(source)


def test_parse_document_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert json.loads(request.content) == {
                "url": "https://example.gov.cn/policy.pdf",
                "model_version": "vlm",
            }
            return httpx.Response(200, json={"data": {"task_id": "task-1"}})
        if request.url.host == "mineru.example":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "state": "done",
                        "full_zip_url": "https://cdn.example/result.zip",
                    }
                },
            )
        assert "authorization" not in request.headers
        return httpx.Response(200, content=_result_zip())

    assert asyncio.run(_run("https://example.gov.cn/policy.pdf", handler)).startswith(
        "# 解析结果"
    )


def test_html_article_is_rejected_before_calling_mineru() -> None:
    with (
        patch("app.policy.tools.mineru.httpx.AsyncClient") as client,
        pytest.raises(ValueError, match="普通网页而不是附件"),
    ):
        asyncio.run(
            parse_document_with_mineru.coroutine(
                "https://example.gov.cn/article/notice.html?id=1"
            )
        )
    client.assert_not_called()
    assert "禁止传入普通 HTML 文章页" in parse_document_with_mineru.description


def test_parse_local_document() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert json.loads(request.content) == {
                "files": [{"name": "policy.pdf"}],
                "model_version": "vlm",
            }
            return httpx.Response(
                200,
                json={
                    "data": {
                        "batch_id": "batch-1",
                        "file_urls": ["https://upload.example/policy.pdf"],
                    }
                },
            )
        if request.method == "PUT":
            assert "authorization" not in request.headers
            assert request.content == b"pdf"
            return httpx.Response(200)
        if request.url.host == "mineru.example":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "extract_result": [
                            {
                                "state": "done",
                                "full_zip_url": "https://cdn.example/result.zip",
                            }
                        ]
                    }
                },
            )
        assert "authorization" not in request.headers
        return httpx.Response(200, content=_result_zip())

    with TemporaryDirectory() as directory:
        path = f"{directory}/policy.pdf"
        with open(path, "wb") as file:
            file.write(b"pdf")
        assert asyncio.run(_run(path, handler)).startswith("# 解析结果")


def test_mineru_parse_failure_is_recoverable() -> None:
    message = handle_mineru_error(ValueError("unsupported file type"), None)
    assert message is not None
    assert "继续使用网页正文或其他附件" in message
    assert handle_mineru_error(RuntimeError("programming error"), None) is None


def test_mineru_api_error_includes_response_details() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": -60005,
                "msg": "文件类型不支持",
                "trace_id": "trace-1",
            },
        )

    with pytest.raises(ValueError) as raised:
        asyncio.run(_run("https://example.gov.cn/not-a-document", handler))

    message = str(raised.value)
    assert "code=-60005" in message
    assert "msg=文件类型不支持" in message
    assert "trace_id=trace-1" in message


if __name__ == "__main__":
    test_parse_document_url()
    test_parse_local_document()
    print("MinerU URL and local file contract self-check passed")
