import re
from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from app.analysis.api.schema import ReportDocument
from app.analysis.workflow.ip_plan import merge_application_plans

DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "innovation-report.docx"
DOCUMENT = "word/document.xml"
SETTINGS = "word/settings.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
XML = "{http://www.w3.org/XML/1998/namespace}"


def plain(value):
    return "" if value is None else str(value)


def joined(*parts):
    return "。".join(plain(part).rstrip("。") for part in parts if part)


def first(parent, name):
    tag = W + name
    element = parent.find(tag)
    if element is None:
        element = etree.Element(tag)
        parent.insert(0, element)
    return element


def text_run(run, text):
    for index, line in enumerate(text.split("\n")):
        if index:
            etree.SubElement(run, W + "br")
        if line:
            etree.SubElement(run, W + "t", {XML + "space": "preserve"}).text = line


def fill(paragraph, value):
    runs = paragraph.findall(W + "r")
    props = next(
        (run.find(W + "rPr") for run in runs if run.find(W + "rPr") is not None), None
    )
    if props is None:
        props = paragraph.find(f"{W}pPr/{W}rPr")
    props = deepcopy(props) if props is not None else etree.Element(W + "rPr")
    color = props.find(W + "color")
    if color is not None and color.get(W + "val") in {"FF0000", "EE0000"}:
        color.set(W + "val", "000000")
    for run in runs:
        for child in list(run):
            if child.tag in {W + "t", W + "br"}:
                run.remove(child)
    if value is None or value == "":
        return
    run = etree.SubElement(paragraph, W + "r")
    run.append(props)
    text_run(run, plain(value))


def row_cells(row):
    return row.findall(W + "tc")


def row_text(row):
    return "".join(text.text or "" for text in row.iter(W + "t"))


def template_slots(document):
    slots = {}
    for paragraph in document.iter(W + "p"):
        marker = re.fullmatch(r"\[\[([A-Z0-9_]+)\]\]", row_text(paragraph).strip())
        if marker is None:
            continue
        name = marker[1]
        if name in slots:
            raise ValueError(f"Word 模板字段重复：{name}")
        slots[name] = paragraph
    return slots


def table_slot(slots, name):
    marker = slots[name]
    table = next(marker.iterancestors(W + "tbl"))
    marker.getparent().remove(marker)
    return table


def repeat_paragraphs(anchor, values):
    for value in values:
        paragraph = deepcopy(anchor)
        paragraph.attrib.pop(W14 + "paraId", None)
        paragraph.attrib.pop(W14 + "textId", None)
        anchor.addprevious(paragraph)
        fill(paragraph, value)
    anchor.getparent().remove(anchor)


def populate_cells(row, values):
    for cell, value in zip(row_cells(row), values, strict=True):
        p, *extra = cell.findall(W + "p")
        fill(p, value)
        for paragraph in extra:
            fill(paragraph, None)


def body_rows(table, original, occupied):
    last = original[-1]
    template = deepcopy(last)
    if not occupied:
        occupied = [[None] * len(row_cells(template))]
    for index, value in enumerate(occupied):
        if index < len(original):
            row = original[index]
        else:
            row = deepcopy(template)
            for element in row.iter():
                element.attrib.pop(W14 + "paraId", None)
                element.attrib.pop(W14 + "textId", None)
            last.addnext(row)
        populate_cells(row, value)
        height = row.find(f"{W}trPr/{W}trHeight")
        if height is not None and height.get(W + "hRule") == "exact":
            height.set(W + "hRule", "atLeast")
        last = row
    for extra in original[len(occupied) :]:
        table.remove(extra)


def populate_table(table, values):
    header, *rows = table.findall(W + "tr")
    props = first(header, "trPr")
    if props.find(W + "tblHeader") is None:
        etree.SubElement(props, W + "tblHeader")
    body_rows(table, rows, values)


def populate_groups(table, groups, header_count):
    rows = table.findall(W + "tr")
    starts = [idx for idx, row in enumerate(rows) if len(row_cells(row)) == 1]
    for start, end in zip(starts, starts[1:] + [len(rows)], strict=True):
        title = row_text(rows[start])
        body_rows(table, rows[start + header_count : end], groups[title])


def document_xml(element):
    return etree.tostring(
        element, encoding="UTF-8", xml_declaration=True, standalone=True
    )


def apply_body_typography(document):
    in_body = False
    for paragraph in document.find(W + "body").findall(W + "p"):
        text = row_text(paragraph).strip()
        if text == "科创全景诊断":
            in_body = True
            continue
        if not in_body or not text or re.match(r"^表\s*\d+", text):
            continue
        properties = first(paragraph, "pPr")
        style = properties.find(W + "pStyle")
        if style is not None and style.get(W + "val") in {"1", "21"}:
            continue
        if text in {"综合判定：", "效能透视：", "价值短板：", "赋能路径："}:
            continue
        if properties.find(W + "jc") is None:
            alignment = etree.Element(W + "jc", {W + "val": "left"})
            ending = properties.find(W + "rPr")
            if ending is None:
                properties.append(alignment)
            else:
                ending.addprevious(alignment)
        for run in paragraph.findall(W + "r"):
            if run.find(W + "t") is None:
                continue
            font_properties = first(run, "rPr")
            fonts = first(font_properties, "rFonts")
            fonts.attrib.clear()
            for script in ("eastAsia", "ascii", "hAnsi", "cs"):
                fonts.set(W + script, "Noto Serif CJK SC")
            for tag, value in (("color", "2C2C2A"), ("sz", "22"), ("szCs", "22")):
                field = font_properties.find(W + tag)
                if field is None:
                    field = etree.SubElement(font_properties, W + tag)
                field.attrib.clear()
                field.set(W + "val", value)


def render_report(report: ReportDocument, *, uniform_body: bool = False) -> bytes:
    with ZipFile(TEMPLATE) as template:
        doc = etree.fromstring(template.read(DOCUMENT))
        settings = etree.fromstring(template.read(SETTINGS))
        slots = template_slots(doc)
        inv = report.innovation_overview
        tech = report.technology_tracking
        matrix = report.empowerment_matrix

        for name, value in {
            "COMPANY_NAME": report.cover.company_name,
            "REPORT_NUMBER": report.cover.report_number,
            "PREPARED_BY": report.cover.prepared_by or "创然集团",
            "PREPARED_ON": report.cover.prepared_on,
            "CLASSIFICATION": report.cover.classification or "内部资料｜限甲方阅",
        }.items():
            fill(slots[name], value)

        diagnosis = report.diagnosis
        indicators = diagnosis.indicators
        indicator_text = [
            f"{label}：{fact.content}"
            for label, fact in (
                ("销售规模", indicators.sales_scale),
                ("技术对标", indicators.technology_benchmark),
                ("知识产权", indicators.intellectual_property),
                ("资质荣誉", indicators.qualifications_and_honors),
                ("研发比例", indicators.research_ratio),
                ("人员规模", indicators.staff_size),
            )
            if fact.content
        ]
        for name, label, fact in (
            ("OVERALL_ASSESSMENT", "综合判定", diagnosis.overall_assessment),
            ("EFFECTIVENESS", "效能透视", diagnosis.effectiveness),
            ("GAPS", "价值短板", diagnosis.gaps),
            ("EMPOWERMENT_PATH", "赋能路径", diagnosis.empowerment_path),
            ("DIAGNOSIS_SUMMARY", "科创全景诊断", diagnosis.summary),
        ):
            content = re.sub(
                rf"^\s*{label}(?:建议)?(?:（[^）]*）)?\s*[：:]\s*",
                "",
                fact.content or "",
            )
            if name == "DIAGNOSIS_SUMMARY":
                content = "\n".join(filter(None, [content, *indicator_text]))
            repeat_paragraphs(slots[name], content.splitlines() or [""])
        profile = inv.company_profile
        facts = [
            ("所属地区", profile.region),
            ("成立时间", profile.established_at),
            ("所属行业", profile.industry),
            ("法定代表人", profile.legal_representative),
            ("主要股东", profile.major_shareholders),
        ]
        intro = [report.cover.company_name]
        for label, fact in facts:
            if fact.content:
                intro.append(f"{label}为{fact.content.rstrip('。')}")
        fill(slots["COMPANY_PROFILE"], joined(*intro) + "。")
        repeat_paragraphs(
            slots["RELATED_COMPANIES"],
            [
                joined(item.name, item.relationship, item.innovation_activity)
                for item in inv.related_innovative_companies
            ],
        )

        inventory = {item.category: item for item in inv.ip_inventory}
        ip_inventory_table = table_slot(slots, "IP_INVENTORY_TABLE")
        if any(item.partial for item in inventory.values()):
            caption = ip_inventory_table.getprevious()
            fill(caption, row_text(caption) + "（按已核实记录统计）")
        stats = []
        for row in ip_inventory_table.findall(W + "tr")[1:]:
            category = row_text(row).strip()
            item = inventory.get(category)
            stats.append(
                [
                    category,
                    item.total_grants,
                    item.applications_last_three_years,
                    item.grants_last_three_years,
                ]
                if item
                else [category, None, None, None]
            )
        populate_table(ip_inventory_table, stats)
        populate_table(
            table_slot(slots, "INVENTION_PATENTS_TABLE"),
            [
                [i, p.name, p.number, "、".join(p.inventors), p.status]
                for i, p in enumerate(inv.invention_patents, 1)
            ],
        )
        talents = [
            inv.talent_qualifications,
            inv.talent_programs,
            inv.talent_development,
        ]
        fill(
            slots["TALENT_DEVELOPMENT"],
            joined(*(x.content for x in talents)),
        )
        populate_table(
            table_slot(slots, "TENDER_AWARDS_TABLE"),
            [[x.awarded_on, x.tenderer, x.awarded_content] for x in inv.tender_awards],
        )
        departments = ["经信", "科技", "市监", "发改", "人社", "其他"]
        group_names = {
            key: f"{key}归口" if key != "其他" else key for key in departments
        }
        honors = {group: [] for group in group_names.values()}
        plans = {group: [] for group in group_names.values()}
        for item in inv.qualifications_and_honors:
            label = (
                f"{item.awarded_year}年 {item.name}"
                if item.awarded_year is not None
                else item.name
            )
            honors[group_names[item.department]].append(label)
        populate_groups(
            table_slot(slots, "QUALIFICATIONS_TABLE"),
            {
                name: [
                    (rows[i : i + 3] + [None] * 3)[:3] for i in range(0, len(rows), 3)
                ]
                for name, rows in honors.items()
            },
            1,
        )
        populate_table(
            table_slot(slots, "PEER_COMPARISONS_TABLE"),
            [
                [
                    x.company,
                    x.qualifications,
                    x.intellectual_property,
                    x.other,
                ]
                for x in inv.peer_comparisons
            ],
        )
        fill(
            slots["PEER_SUMMARY"],
            inv.peer_summary.content,
        )
        repeat_paragraphs(
            slots["RECENT_RESEARCH"],
            [
                f"{i}. "
                + joined(
                    item.occurred_on,
                    item.name,
                    item.details,
                    item.fit_with_315,
                    item.fit_with_415x,
                    item.disclosed_projects,
                )
                for i, item in enumerate(tech.recent_research, 1)
            ],
        )
        fill(
            slots["RESEARCH_SUMMARY"],
            tech.research_summary.content,
        )
        repeat_paragraphs(
            slots["RESEARCH_COLLABORATIONS"],
            [
                joined(item.institution, item.model, item.outcomes)
                for item in tech.collaborations
            ],
        )

        first_year = date.fromisoformat(report.cover.prepared_on).year + 1
        application_plans = merge_application_plans(matrix.ip_application_plan)
        by_category = {(x.year, x.category): x for x in application_plans}
        other_categories = {"外观设计", "商标", "主持或参与标准"}
        plan_table = table_slot(slots, "IP_APPLICATION_PLAN_TABLE")
        for index, row in enumerate(plan_table.findall(W + "tr")[1:]):
            year = first_year + index // 4
            row_data = row_cells(row)
            if index % 4 == 0:
                fill(row_data[0].find(W + "p"), f"{year}年")
            category = row_text(row_data[1]).strip()
            if category == "其他":
                items = [
                    x
                    for x in application_plans
                    if x.year == year and x.category in other_categories
                ]
                quantity = joined(
                    *(
                        f"{x.category} {x.application_count}件"
                        for x in items
                        if x.application_count is not None
                    )
                )
                direction = joined(
                    *(f"{x.category}：{x.direction}" for x in items if x.direction)
                )
            else:
                item = by_category.get((year, category))
                quantity = (
                    f"{item.application_count}件"
                    if item and item.application_count is not None
                    else ""
                )
                direction = item.direction if item else None
            fill(row_data[2].find(W + "p"), quantity)
            fill(row_data[3].find(W + "p"), direction)
        for index, item in enumerate(matrix.qualification_plan, 1):
            plans[group_names[item.department]].append(
                [
                    index,
                    item.project_name,
                    item.subsidy,
                    item.application_year,
                    item.key_conditions,
                ]
            )
        populate_groups(table_slot(slots, "QUALIFICATION_PLAN_TABLE"), plans, 2)
        research_management = table_slot(slots, "RESEARCH_MANAGEMENT_TABLE")
        requirements = {
            item.item: item.requirement for item in matrix.research_management
        }
        management_rows = [
            [row_text(row_cells(row)[0]).strip(), None]
            for row in research_management.findall(W + "tr")[1:]
        ]
        for row in management_rows:
            row[1] = requirements.pop(row[0], None)
        populate_table(research_management, [*management_rows, *requirements.items()])

        commercialization = table_slot(slots, "COMMERCIALIZATION_TABLE")
        materials = {
            item.material_type: item for item in matrix.commercialization_materials
        }
        material_rows = []
        for row in commercialization.findall(W + "tr")[1:]:
            name, purpose, *_ = (row_text(cell).strip() for cell in row_cells(row))
            item = materials.pop(name, None)
            material_rows.append(
                [
                    name,
                    item.purpose if item and item.purpose is not None else purpose,
                    item.current_status if item else None,
                    item.required_supplement if item else None,
                ]
            )
        material_rows.extend(
            [
                item.material_type,
                item.purpose,
                item.current_status,
                item.required_supplement,
            ]
            for item in materials.values()
        )
        populate_table(commercialization, material_rows)
        populate_table(
            table_slot(slots, "QUALIFICATION_MAINTENANCE_TABLE"),
            [
                [
                    x.qualification,
                    x.validity_period,
                    x.annual_actions,
                    x.key_deadlines,
                ]
                for x in matrix.qualification_maintenance
            ],
        )

        if uniform_body:
            apply_body_typography(doc)
        update = first(settings, "updateFields")
        update.set(W + "val", "true")
        edits = {
            DOCUMENT: document_xml(doc),
            SETTINGS: document_xml(settings),
        }
        output = BytesIO()
        with ZipFile(output, "w") as generated:
            for item in template.infolist():
                generated.writestr(
                    item,
                    edits[item.filename]
                    if item.filename in edits
                    else template.read(item.filename),
                )
        return output.getvalue()
