import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends.utils import create_file_data
from langchain.agents.structured_output import ToolStrategy
from pydantic import ValidationError

from app.analysis.api.schema import (
    AnalyzeRequest,
    AnalyzeResponse,
    DraftReport,
    ReportCover,
    Source,
    SourceNote,
)
from app.analysis.config.llm import research_model
from app.analysis.prompt.company import FORMAT_PROMPT, SYSTEM_PROMPT
from app.analysis.tools.patenthub import PATENT_CATEGORIES
from app.analysis.tools.search import make_search_tools
from app.analysis.workflow.crm_context import apply_crm_context
from app.analysis.workflow.ip_plan import merge_application_plans

SKILL_DIR = Path(__file__).resolve().parents[1] / "skills" / "crm-innovation-report"
SKILL_PATH = "/skills/crm-innovation-report"


def cited_ids(value):
    if isinstance(value, dict):
        return set(value.get("source_ids", [])) | set().union(
            *(cited_ids(item) for item in value.values())
        )
    if isinstance(value, list):
        return set().union(*(cited_ids(item) for item in value))
    return set()


async def analyze(request: AnalyzeRequest) -> AnalyzeResponse:
    evidence: list[dict] = []
    identity = request.model_dump(exclude={"crm_context"})
    as_of = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    search_tools = make_search_tools(evidence, request.name, as_of)
    patent_tool = next(
        (tool for tool in search_tools if tool.name == "patenthub_search"), None
    )
    model = research_model()
    field_rules = (SKILL_DIR / "references/report-fields.md").read_text(
        encoding="utf-8"
    )
    agent = create_deep_agent(
        model=model,
        tools=search_tools,
        skills=["/skills/"],
        permissions=[
            FilesystemPermission(
                operations=["write"], paths=["/skills/**"], mode="deny"
            )
        ],
        system_prompt=SYSTEM_PROMPT,
        response_format=ToolStrategy(DraftReport),
        name="crm-company-research",
    )
    async with asyncio.timeout(220):
        state = await agent.ainvoke(
            {
                "files": {
                    f"{SKILL_PATH}/SKILL.md": create_file_data(
                        (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
                    ),
                    f"{SKILL_PATH}/references/report-fields.md": create_file_data(
                        field_rules
                    ),
                },
                "messages": [
                    {
                        "role": "user",
                        "content": "调研日期："
                        + as_of.isoformat()
                        + "\n企业身份："
                        + json.dumps(identity, ensure_ascii=False),
                    }
                ],
            },
            config={"recursion_limit": 30},
        )
        if patent_tool and not any(
            item["provider"] == "patenthub" for item in evidence
        ):
            await patent_tool.ainvoke({})
        result = state.get("structured_response")
        if result is None:
            formatter = model.with_structured_output(
                DraftReport, method="json_mode", include_raw=True
            )
            messages = [
                (
                    "system",
                    FORMAT_PROMPT
                    + "\n仅用以下逐表规则判断证据口径和字段填写。\n"
                    + field_rules,
                ),
                (
                    "user",
                    json.dumps(
                        {
                            "schema": DraftReport.model_json_schema(),
                            "company": identity,
                            "evidence": [
                                {
                                    "provider": item["provider"],
                                    "documents": item["documents"],
                                }
                                for item in evidence
                            ],
                        },
                        ensure_ascii=False,
                    ),
                ),
            ]
            formatted = await formatter.ainvoke(messages)
            if error := formatted["parsing_error"]:
                cause = error.__cause__
                issues = "检查 JSON 语法、必填字段和来源编号"
                if isinstance(cause, ValidationError):
                    issues = str(
                        cause.errors(
                            include_input=False,
                            include_context=False,
                            include_url=False,
                        )[:8]
                    )
                formatted = await formatter.ainvoke(
                    [
                        *messages,
                        formatted["raw"],
                        (
                            "user",
                            "上一版未通过校验。按原始证据修复以下问题并返回完整 JSON。\n"
                            + issues,
                        ),
                    ]
                )
            if error := formatted["parsing_error"]:
                raise error
            result = formatted["parsed"]
        report = DraftReport.model_validate(result)
    documents = {doc["id"]: doc for item in evidence for doc in item["documents"]}
    matrix = report.empowerment_matrix
    matrix.ip_application_plan = merge_application_plans(matrix.ip_application_plan)
    payload = report.model_dump()
    notes = {note.id: note for note in report.sources}
    patent_evidence = next(
        (item for item in evidence if item["provider"] == "patenthub"), None
    )
    verified_inventions = patent_evidence["inventions"] if patent_evidence else []
    if patent_tool:
        overview = payload["innovation_overview"]
        overview["ip_inventory"] = [
            row
            for row in overview["ip_inventory"]
            if row["category"] not in PATENT_CATEGORIES.values()
        ]
        verified_grants = {
            row["number"][:-1]
            for row in verified_inventions
            if row["document_kind"] == "授权公告"
        }
        overview["invention_patents"] = [
            {**row, "status": row["status"] or "已授权"}
            for row in overview["invention_patents"]
            if re.fullmatch(r"CN\d+[BC]", number := row["number"] or "")
            and number[:-1] not in verified_grants
            and any(
                number in documents.get(ref, {}).get("url", "").upper()
                for ref in row["source_ids"]
            )
        ]
        if patent_evidence:
            summary = patent_evidence["documents"][0]["snippets"]
            source_id = summary["source_id"]
            notes[source_id] = SourceNote(
                id=source_id, publisher="PatentHub", published_at=None
            )
            overview["ip_inventory"][:0] = [
                {**row, "source_ids": [source_id]} for row in summary["inventory"]
            ]
        else:
            overview["ip_inventory"][:0] = [
                {
                    "category": category,
                    "total_grants": None,
                    "applications_last_three_years": None,
                    "grants_last_three_years": None,
                    "source_ids": [],
                }
                for category in dict.fromkeys(PATENT_CATEGORIES.values())
            ]
    ids = cited_ids(payload)
    if (
        len(evidence) < 2
        or not ids
        or not ids.issubset(documents)
        or not ids.issubset(notes)
    ):
        raise ValueError(
            f"报告引用未通过搜索证据校验：检索{len(evidence)}次，"
            f"未知来源{sorted(ids - documents.keys())}，缺少来源描述{sorted(ids - notes.keys())}"
        )
    if verified_inventions:
        patents = payload["innovation_overview"]["invention_patents"]
        existing_numbers = {patent["number"][:-1] for patent in patents}
        for source_id, invention in enumerate(verified_inventions, max(documents) + 1):
            number = invention["number"]
            if number[:-1] in existing_numbers:
                continue
            existing_numbers.add(number[:-1])
            documents[source_id] = {
                "title": f"{invention['name']}（{number} {invention['document_kind']}）",
                "url": f"https://patents.google.com/patent/{number}/zh",
            }
            notes[source_id] = SourceNote(
                id=source_id,
                publisher="PatentHub",
                published_at=invention["published_on"],
            )
            ids.add(source_id)
            patents.append(
                {
                    "name": invention["name"],
                    "number": number,
                    "inventors": invention["inventors"],
                    "status": invention["status"],
                    "source_ids": [source_id],
                }
            )
    sources = [
        Source(
            **notes[source_id].model_dump(),
            title=documents[source_id]["title"],
            url=documents[source_id]["url"],
        )
        for source_id in sorted(ids)
    ]
    if request.crm_context:
        apply_crm_context(payload, request.crm_context, sources)
    payload["sources"] = sources
    generated_at = datetime.now(ZoneInfo("Asia/Shanghai"))
    return AnalyzeResponse(
        **payload,
        cover=ReportCover(company_name=request.name, prepared_on=as_of.isoformat()),
        generated_at=generated_at.isoformat(),
        search_count=len(evidence),
        search_providers=sorted({item["provider"] for item in evidence}),
    )
