import json
import re
from asyncio import to_thread
from calendar import monthrange
from contextlib import closing
from datetime import date, timedelta
from http.client import HTTPException, HTTPSConnection
from typing import Annotated
from urllib.parse import urlencode

from langchain_core.tools import tool
from pydantic import Field, StringConstraints

from app.analysis.config.settings import settings

PATENT_FIELDS = (
    "id",
    "title",
    "type",
    "applicant",
    "currentAssignee",
    "inventor",
    "applicationNumber",
    "applicationDate",
    "documentNumber",
    "documentDate",
    "legalStatus",
    "currentStatus",
)
PATENT_CATEGORIES = {
    "发明公开": "发明专利",
    "发明授权": "发明专利",
    "实用新型": "实用新型",
    "实用新型授权": "实用新型",
    "外观设计": "外观设计",
    "外观设计授权": "外观设计",
}
GRANT_SUFFIXES = {"发明专利": "BC", "实用新型": "UY", "外观设计": "SD"}
AUTHORIZED_STATUSES = {"授权", "已授权"}


def _search(query: str, page: int, page_size: int, token: str) -> dict[str, object]:
    params = urlencode(
        {
            "ds": "cn",
            "q": query,
            "p": page,
            "ps": page_size,
            "s": "!documentDate",
            "v": 1,
            "t": token,
        }
    )
    try:
        # The API requires its token in the URL. This client does not log request URLs.
        with closing(HTTPSConnection("www.patenthub.cn", timeout=20)) as connection:
            connection.request("GET", f"/api/s?{params}")
            with connection.getresponse() as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"PatentHub 搜索请求失败（HTTP {response.status}）"
                    )
                data = json.load(response)
    except (OSError, HTTPException, ValueError):
        raise RuntimeError("PatentHub 搜索服务连接失败或响应无法解析") from None

    if not isinstance(data, dict) or "code" not in data:
        raise RuntimeError("PatentHub 搜索响应格式有误")
    code = data.get("code")
    if code == 206:
        return {"total": 0, "page": page, "next_page": None, "patents": []}
    if code != 200:
        status = code if isinstance(code, int) else "未知"
        raise RuntimeError(f"PatentHub 搜索失败（接口代码 {status}）")

    total = data.get("total")
    patents = data.get("patents", [] if total == 0 else None)
    if not isinstance(total, int) or total < 0 or not isinstance(patents, list):
        raise RuntimeError("PatentHub 搜索响应缺少有效的命中数或专利列表")
    return {
        "total": total,
        "page": page,
        "next_page": page + 1
        if page < 100 and page * page_size < min(total, 1000)
        else None,
        "patents": [
            {key: patent.get(key) for key in PATENT_FIELDS} for patent in patents
        ],
    }


@tool
async def patenthub_search(
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)],
    page: Annotated[int, Field(ge=1, le=100)] = 1,
    page_size: Annotated[int, Field(ge=1, le=50)] = 10,
) -> dict[str, object]:
    """用 PatentHub 检索中国专利，按文献公告日倒序返回明细、命中数和下一页。

    query 为 PatentHub 检索式，例如 applicant:"企业全称" AND type:发明授权。
    按申请日筛选用 applicationDate:[2024-01-01 TO 2024-12-31]，按文献公告日用 documentDate。
    命中数按文献计，统计专利件数时需按 applicationNumber 去重。最多可读取前 1000 条文献。
    """
    if (page - 1) * page_size >= 1000:
        raise ValueError("PatentHub 搜索最多可读取前 1000 条文献")

    token = settings.patenthub_token
    if not token or not token.get_secret_value():
        raise RuntimeError("请配置 PATENTHUB_TOKEN 后使用专利检索")
    return await to_thread(_search, query, page, page_size, token.get_secret_value())


def invention_detail(record: dict, publication: str, published_on: date) -> dict:
    granted = record["type"] == "发明授权"
    status = (record.get("currentStatus") or record.get("legalStatus") or "").strip()
    if status in AUTHORIZED_STATUSES:
        status = "已授权" if granted else "授权公告待核"
    inventors = record.get("inventor") or []
    return {
        "name": record["title"],
        "number": publication,
        "inventors": re.split(r"[;；,，、|\x01]+", inventors)
        if isinstance(inventors, str)
        else inventors,
        "status": status or ("已授权" if granted else "已公开"),
        "document_kind": "授权公告" if granted else "申请公开",
        "published_on": published_on.isoformat(),
    }


async def company_patents(names: list[str], as_of: date) -> dict:
    documents = {}
    complete = True
    searched = False
    query = " OR ".join(
        f"applicant:{json.dumps(name, ensure_ascii=False)}" for name in names
    )
    page = 1
    expected = None
    while page is not None:
        try:
            result = await patenthub_search.ainvoke(
                {"query": query, "page": page, "page_size": 50}
            )
        except RuntimeError:
            complete = False
            break
        searched = True
        if expected is not None and expected != result["total"]:
            complete = False
        expected = result["total"]
        documents.update({doc["id"]: doc for doc in result["patents"] if doc["id"]})
        page = result["next_page"]
    complete &= len(documents) == expected

    prior_year = as_of.year - 3
    prior_day = min(as_of.day, monthrange(prior_year, as_of.month)[1])
    start = as_of.replace(year=prior_year, day=prior_day) + timedelta(days=1)
    applications = {category: set() for category in PATENT_CATEGORIES.values()}
    grants = {category: set() for category in applications}
    recent_grants = {category: set() for category in applications}
    announced_grants = set()
    inventions = {}
    for record in documents.values():
        applicant = record["applicant"]
        if not applicant:
            complete = False
            continue
        applicants = (
            re.split(r"[;；,，、|\s\x01]+", applicant)
            if isinstance(applicant, str)
            else applicant
        )
        if not any(name.strip() in names for name in applicants):
            continue
        kind = record["type"]
        category = PATENT_CATEGORIES.get(kind)
        number = (record["applicationNumber"] or "").strip().upper()
        if not category or not number:
            complete = False
            continue
        try:
            applied = date.fromisoformat(record["applicationDate"] or "")
        except ValueError:
            complete = False
        else:
            if start <= applied <= as_of:
                applications[category].add(number)
        publication = (record.get("documentNumber") or "").strip().upper()
        if kind == "发明公开":
            if (record.get("currentStatus") or "").strip() in AUTHORIZED_STATUSES:
                announced_grants.add(number)
            if record["title"] and re.fullmatch(r"CN\d+A", publication):
                try:
                    published_on = date.fromisoformat(record["documentDate"] or "")
                except ValueError:
                    continue
                if published_on <= as_of:
                    inventions.setdefault(
                        number, invention_detail(record, publication, published_on)
                    )
            continue
        try:
            granted = date.fromisoformat(record["documentDate"] or "")
        except ValueError:
            complete = False
            continue
        if not re.fullmatch(rf"CN\d+[{GRANT_SUFFIXES[category]}]", publication):
            complete = False
            continue
        if granted > as_of:
            continue
        grants[category].add(number)
        if start <= granted:
            recent_grants[category].add(number)
        if kind == "发明授权" and record["title"]:
            existing = inventions.get(number)
            if existing is None or existing["document_kind"] == "申请公开":
                inventions[number] = invention_detail(record, publication, granted)

    complete &= announced_grants.issubset(grants["发明专利"])
    return {
        "searched": searched,
        "complete": complete,
        "documents": len(documents),
        "from_date": start.isoformat(),
        "as_of": as_of.isoformat(),
        "inventory": [
            {
                "category": category,
                "total_grants": len(grants[category]) or (0 if complete else None),
                "applications_last_three_years": len(applications[category])
                or (0 if complete else None),
                "grants_last_three_years": len(recent_grants[category])
                or (0 if complete else None),
                "partial": not complete,
            }
            for category in applications
        ],
        "inventions": sorted(
            inventions.values(), key=lambda row: row["published_on"], reverse=True
        ),
    }
