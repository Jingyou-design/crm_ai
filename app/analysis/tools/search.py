import asyncio
import logging
from datetime import date

import httpx
from langchain_core.tools import tool

from app.analysis.config.settings import settings
from app.analysis.tools.patenthub import company_patents

logger = logging.getLogger("uvicorn.error")


def make_search_tools(evidence: list[dict], company_name: str, as_of: date):
    lock = asyncio.Lock()
    patent_summary = None
    search_attempts = 0

    def register(query: str, provider: str, documents: list[dict]) -> dict:
        offset = sum(len(item["documents"]) for item in evidence)
        for index, document in enumerate(documents, offset + 1):
            document["id"] = index
        result = {"query": query, "provider": provider, "documents": documents}
        evidence.append(result)
        return result

    async def search(query: str, provider: str) -> dict:
        nonlocal search_attempts
        async with lock:
            if search_attempts >= 6:
                return {"error": "已达到六次搜索上限，请根据已有证据完成报告"}
            search_attempts += 1
            try:
                async with httpx.AsyncClient(timeout=45) as client:
                    if provider == "doubao":
                        response = await client.post(
                            settings.doubao_search_url,
                            headers={
                                "Authorization": f"Bearer {settings.infinity_api_key.get_secret_value()}"
                            },
                            json={
                                "Query": query,
                                "DocCount": 5,
                                "MaxSnippetLength": 1800,
                                "MaxImageCountPerDoc": 1,
                            },
                        )
                    else:
                        response = await client.post(
                            "https://api.exa.ai/search",
                            headers={
                                "x-api-key": settings.exa_api_key.get_secret_value()
                            },
                            json={
                                "query": query,
                                "type": "deep",
                                "numResults": 5,
                                "contents": {"highlights": True},
                            },
                        )
                    response.raise_for_status()
                    data = response.json()
                if (
                    not isinstance(data, dict)
                    or data.get("ResponseMetadata", {}).get("Error")
                    or data.get("Result", {}).get("ErrorCode")
                ):
                    raise ValueError("搜索服务返回错误")
            except (httpx.HTTPError, ValueError) as error:
                http_status = (
                    error.response.status_code
                    if isinstance(error, httpx.HTTPStatusError)
                    else None
                )
                logger.warning(
                    "Report search failed: provider=%s error=%s status=%s",
                    provider,
                    type(error).__name__,
                    http_status,
                )
                alternate = (
                    "exa_market_search" if provider == "doubao" else "doubao_search"
                )
                return {"error": f"{provider} 搜索失败，请改用 {alternate}"}
            docs = (
                [
                    {
                        "title": doc["Title"],
                        "url": doc["Url"],
                        "snippets": doc.get("Snippet", []),
                    }
                    for doc in data.get("Result", {}).get("Documents", [])
                ]
                if provider == "doubao"
                else [
                    {
                        "title": doc.get("title", doc["url"]),
                        "url": doc["url"],
                        "snippets": doc.get("highlights", []),
                    }
                    for doc in data.get("results", [])
                ]
            )
            docs = [
                doc for doc in docs if doc["url"].startswith(("http://", "https://"))
            ]
            return register(query, provider, docs)

    @tool
    async def doubao_search(query: str) -> dict:
        """用豆包搜索企业公开信息，返回有编号的标题、链接和正文片段。"""
        return await search(query, "doubao")

    @tool
    async def exa_market_search(query: str) -> dict:
        """用 Exa 深度检索企业、市场与公告，返回有编号的来源和摘要。"""
        return await search(query, "exa")

    @tool
    async def patenthub_search(former_names: list[str] | None = None) -> dict:
        """核验本企业的中国专利并分页统计。former_names 只填公开来源已证实的曾用全称。"""
        nonlocal patent_summary
        async with lock:
            if patent_summary is not None:
                return patent_summary
            names = list(
                dict.fromkeys(
                    name.strip()
                    for name in [company_name, *(former_names or [])]
                    if name.strip()
                )
            )
            result = await company_patents(names, as_of)
            if not result["searched"]:
                patent_summary = {"error": "PatentHub 暂不可用，专利统计留空"}
                return patent_summary
            patent_summary = {
                key: result[key]
                for key in ("complete", "documents", "from_date", "as_of", "inventory")
            }
            patent_summary["invention_examples"] = result["inventions"][:4]
            query = "、".join(names)
            citation = register(
                query,
                "patenthub",
                [
                    {
                        "title": f"PatentHub 中国专利检索（{query}，截至 {as_of}）",
                        "url": "https://www.patenthub.cn/",
                        "snippets": patent_summary,
                    }
                ],
            )
            citation["inventions"] = result["inventions"]
            patent_summary["source_id"] = citation["documents"][0]["id"]
            return patent_summary

    tools = [doubao_search, exa_market_search]
    if settings.patenthub_token:
        tools.append(patenthub_search)
    return tools
