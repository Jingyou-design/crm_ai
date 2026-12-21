import unittest
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from httpx import ASGITransport, AsyncClient, Request, Response
from lxml import etree
from pydantic import SecretStr, ValidationError
from pypdf import PdfReader, PdfWriter

from app.analysis.api.schema import AnalyzeRequest, DraftReport
from app.analysis.tools.patenthub import company_patents
from app.analysis.tools.search import make_search_tools
from app.analysis.workflow.pdf_report import PDF_MEDIA_TYPE
from app.analysis.workflow.research import analyze
from app.analysis.workflow.word_report import (
    DOCUMENT,
    DOCX_MEDIA_TYPE,
    SETTINGS,
    TEMPLATE,
    W,
)
from app.main import app


class ResearchTest(unittest.IsolatedAsyncioTestCase):
    async def test_search_failure_allows_other_provider_and_counts_attempts(self):
        evidence = []
        registry = {
            tool.name: tool
            for tool in make_search_tools(evidence, "演示企业", date(2026, 12, 11))
        }
        exa = registry["exa_market_search"]
        doubao = registry["doubao_search"]
        unavailable = Response(
            503, request=Request("POST", "https://api.exa.ai/search")
        )
        found = Response(
            200,
            request=Request("POST", "https://example.com/search"),
            json={
                "Result": {
                    "Documents": [{"Title": "官网", "Url": "https://example.com/"}]
                }
            },
        )
        with patch.object(
            AsyncClient, "post", side_effect=[unavailable, found] * 3
        ) as send:
            for _ in range(3):
                failed = await exa.ainvoke({"query": "演示企业"})
                self.assertIn("doubao_search", failed["error"])
                await doubao.ainvoke({"query": "演示企业"})
            capped = await doubao.ainvoke({"query": "演示企业"})
        self.assertEqual(send.await_count, 6)
        self.assertIn("六次搜索上限", capped["error"])
        self.assertEqual([item["provider"] for item in evidence], ["doubao"] * 3)
        self.assertEqual([item["documents"][0]["id"] for item in evidence], [1, 2, 3])

    async def run_case(self, structured, formatted, *, patent_pages=None, request=None):
        model = Mock()
        formatter = AsyncMock()
        formatter.ainvoke.return_value = {"parsed": formatted, "parsing_error": None}
        model.with_structured_output.return_value = formatter
        agent = AsyncMock()
        agent.ainvoke.return_value = {"structured_response": structured}

        def tools(evidence, company_name, as_of):
            evidence.extend(
                [
                    {
                        "provider": "doubao",
                        "documents": [
                            {"id": 1, "title": "官网", "url": "https://example.com/"}
                        ],
                    },
                    {"provider": "exa", "documents": []},
                ]
            )
            return (
                make_search_tools(evidence, company_name, as_of) if patent_pages else []
            )

        with (
            patch("app.analysis.workflow.research.research_model", return_value=model),
            patch("app.analysis.workflow.research.create_deep_agent", return_value=agent),
            patch("app.analysis.workflow.research.make_search_tools", side_effect=tools),
            patch("app.analysis.tools.search.settings.patenthub_token", SecretStr("test")),
            patch(
                "app.analysis.tools.patenthub.patenthub_search",
                Mock(ainvoke=AsyncMock(side_effect=patent_pages)),
            ),
        ):
            result = await analyze(request or AnalyzeRequest(name="演示企业"))
        return result, model, formatter

    def report(self, source=1):
        missing = {"content": None, "source_ids": []}
        return DraftReport(
            diagnosis={
                "indicators": dict.fromkeys(
                    (
                        "sales_scale",
                        "technology_benchmark",
                        "intellectual_property",
                        "qualifications_and_honors",
                        "research_ratio",
                        "staff_size",
                    ),
                    missing,
                ),
                "overall_assessment": {
                    "content": "公开科创信息",
                    "source_ids": [source],
                },
                "effectiveness": missing,
                "gaps": missing,
                "empowerment_path": missing,
                "summary": missing,
            },
            innovation_overview={
                "company_profile": dict.fromkeys(
                    (
                        "region",
                        "established_at",
                        "industry",
                        "legal_representative",
                        "major_shareholders",
                    ),
                    missing,
                ),
                "related_innovative_companies": [],
                "ip_inventory": [],
                "invention_patents": [],
                "talent_qualifications": missing,
                "talent_programs": missing,
                "talent_development": missing,
                "tender_awards": [],
                "qualifications_and_honors": [],
                "peer_comparisons": [],
                "peer_summary": missing,
            },
            technology_tracking={
                "recent_research": [],
                "research_summary": missing,
                "collaborations": [],
            },
            empowerment_matrix={
                "ip_application_plan": [],
                "qualification_plan": [],
                "research_management": [],
                "commercialization_materials": [],
                "qualification_maintenance": [],
            },
            sources=[{"id": source, "publisher": None, "published_at": None}],
        )

    async def test_missing_structured_result_is_formatted_from_evidence(self):
        report, model, formatter = await self.run_case(None, self.report())
        self.assertEqual(report.cover.company_name, "演示企业")
        self.assertEqual(report.cover.prepared_on, report.generated_at[:10])
        self.assertIsNone(report.cover.report_number)
        self.assertEqual(report.innovation_overview.ip_inventory, [])
        self.assertEqual(report.empowerment_matrix.qualification_plan, [])
        self.assertEqual([s.id for s in report.sources], [1])
        model.with_structured_output.assert_called_once_with(
            DraftReport, method="json_mode", include_raw=True
        )
        formatter.ainvoke.assert_awaited_once()
        self.assertIn('"evidence"', formatter.ainvoke.call_args.args[0][1][1])

    async def test_valid_structured_result_needs_no_extra_model_call(self):
        _, model, _ = await self.run_case(self.report(), None)
        model.with_structured_output.assert_not_called()

    async def test_unverified_references_still_fail(self):
        with self.assertRaisesRegex(ValueError, "搜索证据校验"):
            await self.run_case(None, self.report(99))

    async def test_nested_reference_must_match_evidence(self):
        payload = self.report().model_dump()
        payload["technology_tracking"]["recent_research"] = [
            {
                "name": "技术",
                "occurred_on": None,
                "details": "研发内容",
                "fit_with_315": None,
                "fit_with_415x": None,
                "disclosed_projects": None,
                "source_ids": [99],
            }
        ]
        with self.assertRaisesRegex(ValueError, "搜索证据校验"):
            await self.run_case(DraftReport.model_validate(payload), None)

    async def test_source_links_are_assembled_from_search(self):
        report, _, _ = await self.run_case(self.report(), None)
        self.assertEqual(str(report.sources[0].url), "https://example.com/")
        self.assertEqual(report.sources[0].title, "官网")

    async def test_optional_crm_records_fill_fields_with_local_sources(self):
        request = AnalyzeRequest.model_validate(
            {
                "name": "演示企业",
                "crm_context": {
                    "basic": {"address": "CRM 示例地址", "industry": "制造业"},
                    "metrics": [
                        {
                            "kind": "sales",
                            "period": "2025",
                            "value": 800,
                            "source": "annual",
                        },
                        {
                            "kind": "research",
                            "period": "2025",
                            "value": 40,
                            "source": "annual",
                        },
                        {
                            "kind": "social_insurance",
                            "period": "2025",
                            "value": 0,
                            "source": "follow",
                        },
                    ],
                    "qualifications": [{"name": "CRM 示例资质", "year": 2025}],
                },
            }
        )
        report, _, formatter = await self.run_case(None, self.report(), request=request)
        facts = report.diagnosis.indicators
        self.assertIn("800 万元", facts.sales_scale.content)
        self.assertIn("5.00%", facts.research_ratio.content)
        self.assertIn("0 人", facts.staff_size.content)
        self.assertIn(
            "CRM 示例地址", report.innovation_overview.company_profile.region.content
        )
        self.assertEqual(
            report.innovation_overview.qualifications_and_honors[0].name, "CRM 示例资质"
        )
        crm = [source for source in report.sources if source.publisher == "CRM"]
        self.assertEqual(len(crm), 4)
        self.assertTrue(all(source.url is None for source in crm))
        self.assertNotIn("CRM 示例地址", formatter.ainvoke.call_args.args[0][1][1])

    def patent_pages(self, as_of):
        grant = {
            "id": "CN121809527B",
            "type": "发明授权",
            "title": "伴学系统",
            "applicationNumber": "CN202610276344.8",
            "applicationDate": as_of,
            "documentNumber": "CN121809527B",
            "documentDate": as_of,
            "applicant": "演示企业；合作企业",
            "inventor": "张岩;陈颖",
        }
        notice = {
            **grant,
            "id": "CN121809527A",
            "type": "发明公开",
            "documentNumber": "CN121809527A",
            "currentStatus": "授权",
        }
        return [
            {"total": 2, "next_page": 2, "patents": [notice]},
            {"total": 2, "next_page": None, "patents": [grant]},
        ]

    async def test_report_populates_patent_counts_and_authorization_citations(self):
        as_of = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        model_report = self.report().model_dump()
        model_report["innovation_overview"]["ip_inventory"] = [
            {
                "category": "发明专利",
                "total_grants": 99,
                "applications_last_three_years": 99,
                "grants_last_three_years": 99,
                "source_ids": [1],
            }
        ]
        report, _, _ = await self.run_case(
            DraftReport.model_validate(model_report),
            None,
            patent_pages=self.patent_pages(as_of),
        )
        inventory = report.innovation_overview.ip_inventory[0]
        self.assertEqual(inventory.total_grants, 1)
        self.assertEqual(inventory.applications_last_three_years, 1)
        self.assertEqual(inventory.grants_last_three_years, 1)
        (grant,) = report.innovation_overview.invention_patents
        self.assertEqual(grant.number, "CN121809527B")
        self.assertEqual(grant.inventors, ["张岩", "陈颖"])
        self.assertEqual(grant.status, "已授权")
        source = next(
            source for source in report.sources if source.id in grant.source_ids
        )
        self.assertIn("CN121809527B", str(source.url))
        self.assertEqual(source.published_at, as_of)

    async def test_report_includes_public_applications_and_status(self):
        as_of = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        notice = self.patent_pages(as_of)[0]["patents"][0]
        pending = {**notice, "currentStatus": "实质审查"}
        withdrawn = {
            **notice,
            "id": "CN115281453A",
            "documentNumber": "CN115281453A",
            "applicationNumber": "CN202210965339.X",
            "applicationDate": "2022-08-12",
            "documentDate": "2022-11-04",
            "currentStatus": "撤回",
        }
        report, _, _ = await self.run_case(
            self.report(),
            None,
            patent_pages=[
                {"total": 2, "next_page": None, "patents": [pending, withdrawn]}
            ],
        )
        inventory = report.innovation_overview.ip_inventory[0]
        self.assertEqual(inventory.total_grants, 0)
        self.assertEqual(inventory.applications_last_three_years, 1)
        self.assertEqual(inventory.grants_last_three_years, 0)
        rows = report.innovation_overview.invention_patents
        self.assertEqual(
            [(row.number, row.status) for row in rows],
            [("CN121809527A", "实质审查"), ("CN115281453A", "撤回")],
        )
        source = next(
            source for source in report.sources if source.id in rows[0].source_ids
        )
        self.assertIn("申请公开", source.title)

    async def test_quota_error_preserves_verified_counts_with_partial_results(self):
        first, second = self.patent_pages("2026-06-12")
        first["patents"] = second["patents"]
        with patch(
            "app.analysis.tools.patenthub.patenthub_search",
            Mock(ainvoke=AsyncMock(side_effect=[first, RuntimeError("207")])),
        ):
            result = await company_patents(["演示企业"], date(2026, 12, 11))
        self.assertFalse(result["complete"])
        first_category, second_category, _ = result["inventory"]
        self.assertTrue(first_category["partial"])
        self.assertEqual(first_category["total_grants"], 1)
        self.assertEqual(first_category["applications_last_three_years"], 1)
        self.assertEqual(first_category["grants_last_three_years"], 1)
        self.assertIsNone(second_category["total_grants"])
        self.assertEqual(result["inventions"][0]["number"], "CN121809527B")

    async def test_duplicate_application_plans_preserve_directions_and_estimates(self):
        payload = self.report().model_dump()
        proposal = {
            "year": 2027,
            "category": "发明专利",
            "application_count": 2,
            "direction": "电子签名验真",
            "source_ids": [1],
        }
        payload["empowerment_matrix"]["ip_application_plan"] = [
            proposal,
            proposal,
            {**proposal, "application_count": 3, "direction": "合同审核"},
            {**proposal, "year": 2028},
        ]
        report, _, _ = await self.run_case(DraftReport.model_validate(payload), None)
        combined, separate_year = report.empowerment_matrix.ip_application_plan
        self.assertEqual(combined.year, 2027)
        self.assertIsNone(combined.application_count)
        self.assertEqual(combined.direction, "电子签名验真（建议 2 件）\n合同审核（建议 3 件）")
        self.assertEqual(combined.source_ids, [1])
        self.assertEqual(separate_year.application_count, 2)

    async def test_unused_source_notes_are_not_rendered(self):
        payload = self.report().model_dump()
        payload["sources"].append({"id": 99, "publisher": None, "published_at": None})
        report, _, _ = await self.run_case(DraftReport.model_validate(payload), None)
        self.assertEqual([s.id for s in report.sources], [1])

    async def test_saved_report_renders_edited_fields_without_sources(self):
        payload = self.report().model_dump()
        payload["diagnosis"]["overall_assessment"]["content"] = (
            "综合判定：自定义诊断文本"
        )
        payload["innovation_overview"]["invention_patents"] = [
            {"name": f"样例专利{i}", "number": None, "inventors": [], "source_ids": [1]}
            for i in range(1, 5)
        ]
        report, _, _ = await self.run_case(DraftReport.model_validate(payload), None)
        saved = report.model_dump(
            mode="json",
            exclude={"sources", "generated_at", "search_count", "search_providers"},
        )
        saved["diagnosis"]["overall_assessment"]["content"] = (
            "综合判定：CRM 保存后的诊断文本"
        )
        saved["diagnosis"]["overall_assessment"]["source_ids"] = []
        saved["empowerment_matrix"]["commercialization_materials"] = [
            {
                "material_type": "检测报告",
                "purpose": None,
                "current_status": "企业已补充检测报告",
                "required_supplement": None,
                "source_ids": [],
            }
        ]
        with TemporaryDirectory() as temp, patch("app.analysis.api.router.analyze") as run:
            edited_template = Path(temp) / "reordered.docx"
            with ZipFile(TEMPLATE) as original, ZipFile(edited_template, "w") as edited:
                template_xml = etree.fromstring(original.read(DOCUMENT))
                body = template_xml.find(W + "body")
                inserted = etree.Element(W + "p")
                etree.SubElement(
                    etree.SubElement(inserted, W + "r"), W + "t"
                ).text = "模板新增段落"
                body.insert(0, inserted)
                for entry in original.infolist():
                    content = (
                        etree.tostring(template_xml)
                        if entry.filename == DOCUMENT
                        else original.read(entry)
                    )
                    edited.writestr(entry, content)
            async with AsyncClient(
                transport=ASGITransport(app), base_url="http://test"
            ) as client:
                with patch("app.analysis.workflow.word_report.TEMPLATE", edited_template):
                    response = await client.post(
                        "/analyze/export?format=docx", json=saved
                    )
        run.assert_not_awaited()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], DOCX_MEDIA_TYPE)
        with ZipFile(BytesIO(response.content)) as docx:
            self.assertIsNone(docx.testzip())
            document = etree.fromstring(docx.read("word/document.xml"))
            relationships = docx.read("word/_rels/document.xml.rels")
        text = "".join(node.text or "" for node in document.iter(W + "t"))
        diagnosis_heading = next(
            paragraph
            for paragraph in document.findall(f"{W}body/{W}p")
            if "".join(node.text or "" for node in paragraph.iter(W + "t"))
            == "科创全景诊断"
        )
        self.assertIsNotNone(diagnosis_heading.find(f"{W}pPr/{W}pageBreakBefore"))
        self.assertIn("演示企业", text)
        self.assertIn("模板新增段落", text)
        self.assertIn("样例专利4", text)
        self.assertIn("CRM 保存后的诊断文本", text)
        self.assertIn("企业已补充检测报告", text)
        self.assertEqual(text.count("综合判定："), 1)
        self.assertNotIn("[[", text)
        self.assertNotIn("KCLP-2027-001", text)
        self.assertNotIn("请施会计", text)
        self.assertNotIn("20××", text)
        self.assertNotIn(b"rIdSource", relationships)
        self.assertNotIn("〔1〕", text)

    async def test_pdf_uses_saved_text_and_uniform_diagnosis_font(self):
        report, _, _ = await self.run_case(self.report(), None)
        saved = report.model_dump(
            mode="json",
            exclude={"sources", "generated_at", "search_count", "search_providers"},
        )
        saved["diagnosis"]["empowerment_path"]["content"] = "CRM 编辑后的赋能路径"
        saved["diagnosis"]["summary"]["content"] = "CRM 编辑后的总结\n末行自然收尾。"
        saved["diagnosis"]["indicators"]["sales_scale"]["content"] = "已保存的销售收入"
        saved["innovation_overview"]["invention_patents"] = [
            {
                "name": "样例发明申请",
                "number": "CN119924663A",
                "inventors": [],
                "status": "实质审查",
                "source_ids": [],
            }
        ]

        def convert(command, **_kwargs):
            source = Path(command[-1])
            with ZipFile(source) as document:
                xml = etree.fromstring(document.read(DOCUMENT))
                settings = etree.fromstring(document.read(SETTINGS))
                radar = etree.fromstring(
                    document.read("word/charts/diagnosis-radar.xml")
                )
                self.assertIn(
                    "word/embeddings/diagnosis-scores.xlsx", document.namelist()
                )
            soft_break = settings.find(f"{W}compat/{W}doNotExpandShiftReturn")
            assert soft_break is not None
            self.assertEqual(soft_break.get(W + "val"), "true")
            wp = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
            chart = xml.find(f".//{wp}inline/{wp}docPr[@id='2']")
            self.assertIsNotNone(chart)
            self.assertIsNone(xml.find(f".//{wp}anchor/{wp}docPr[@id='2']"))
            chart_paragraph = next(chart.iterancestors(W + "p"))
            self.assertEqual(
                chart_paragraph.find(f"{W}pPr/{W}jc").get(W + "val"), "center"
            )
            c = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
            self.assertIsNotNone(chart_paragraph.find(f".//{c}chart"))
            self.assertIsNotNone(radar.find(f".//{c}radarChart"))
            blanks = radar.find(f".//{c}dispBlanksAs")
            assert blanks is not None
            self.assertEqual(blanks.get("val"), "gap")
            self.assertEqual(
                radar.findall(f".//{c}val/{c}numRef/{c}numCache/{c}pt"), []
            )
            status = next(node for node in xml.iter(W + "t") if node.text == "实质审查")
            patent_row = next(status.iterancestors(W + "tr"))
            self.assertEqual(len(patent_row.findall(W + "tc")), 5)
            self.assertIn(
                "CN119924663A", [node.text for node in patent_row.iter(W + "t")]
            )
            for text in (
                "CRM 编辑后的赋能路径",
                "CRM 编辑后的总结",
                "末行自然收尾。",
                "销售规模：已保存的销售收入",
            ):
                run = next(
                    node.getparent() for node in xml.iter(W + "t") if node.text == text
                )
                self.assertEqual(run.find(f"{W}rPr/{W}sz").get(W + "val"), "22")
                self.assertEqual(run.find(f"{W}rPr/{W}color").get(W + "val"), "2C2C2A")
                self.assertEqual(
                    run.getparent().find(f"{W}pPr/{W}jc").get(W + "val"), "both"
                )
                self.assertEqual(
                    [part.text for part in run.getparent().iter(W + "t")], [text]
                )
            pdf = PdfWriter()
            pdf.add_blank_page(width=595, height=842)
            pdf.add_blank_page(width=612, height=792)
            pdf.write(source.with_suffix(".pdf"))

        async with AsyncClient(
            transport=ASGITransport(app), base_url="http://test"
        ) as client:
            with patch("app.analysis.workflow.pdf_report.subprocess.run", side_effect=convert):
                response = await client.post(
                    "/analyze/export?format=pdf", json=saved
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], PDF_MEDIA_TYPE)
            pdf = PdfReader(BytesIO(response.content))
            self.assertEqual(
                [(page.mediabox.width, page.mediabox.height) for page in pdf.pages],
                [(595, 842), (612, 792)],
            )
            for page in pdf.pages:
                contents = page.get_contents()
                assert contents is not None
                self.assertEqual(sum(op == b"Do" for _, op in contents.operations), 10)
            with patch(
                "app.analysis.workflow.pdf_report.subprocess.run", side_effect=FileNotFoundError
            ):
                unavailable = await client.post(
                    "/analyze/export?format=pdf", json=saved
                )
            self.assertEqual(unavailable.status_code, 503)

    def test_removed_fields_rejected_at_top_and_nested_levels(self):
        for field in (
            "opportunities",
            "opening_script",
            "verification_items",
            "sections",
            "summary",
            "business",
            "cover",
        ):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                DraftReport.model_validate({**self.report().model_dump(), field: []})
        payload = self.report().model_dump()
        payload["innovation_overview"]["company_profile"]["production_bases"] = []
        with self.assertRaises(ValidationError):
            DraftReport.model_validate(payload)

    def test_nonempty_fact_requires_source(self):
        payload = self.report().model_dump()
        payload["diagnosis"]["overall_assessment"]["source_ids"] = []
        with self.assertRaises(ValidationError):
            DraftReport.model_validate(payload)
