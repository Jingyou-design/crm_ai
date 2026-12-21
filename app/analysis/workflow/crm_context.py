from app.analysis.api.schema import CrmContext, Source


def apply_crm_context(
    payload: dict, context: CrmContext, sources: list[Source]
) -> None:
    indicators = payload["diagnosis"]["indicators"]
    overview = payload["innovation_overview"]
    profile = overview["company_profile"]
    source_ids: dict[str, int] = {}
    next_id = max((source.id for source in sources), default=0) + 1

    def source_id(section: str) -> int:
        if section not in source_ids:
            index = next_id + len(source_ids)
            source_ids[section] = index
            sources.append(
                Source(
                    id=index,
                    title=f"CRM · {section}",
                    publisher="CRM",
                    published_at=None,
                    url=None,
                )
            )
        return source_ids[section]

    def fill(fact: dict, content: str, *sections: str) -> None:
        if not content:
            return
        refs = [source_id(section) for section in sections]
        previous = fact["content"]
        fact["content"] = f"CRM 记录：{content}。"
        if previous and previous.rstrip("。") != content:
            fact["content"] += f"公开资料：{previous}"
        fact["source_ids"] = list(dict.fromkeys([*refs, *fact["source_ids"]]))

    basic = context.basic
    for field, content in (
        (
            "region",
            basic.address
            or "".join(dict.fromkeys([basic.province, basic.city, basic.town])),
        ),
        ("established_at", basic.established_at),
        ("industry", "；".join(filter(None, [basic.industry, basic.business]))),
        ("legal_representative", basic.legal_representative),
    ):
        fill(profile[field], content, "基本信息")

    metric_sections = {"follow": "企业跟进 · 经营指标", "annual": "企业年度数据"}
    metrics = sorted(
        context.metrics,
        key=lambda item: (item.period, item.source == "annual"),
        reverse=True,
    )

    def latest(kind):
        return next((m for m in metrics if m.kind == kind), None)

    def amount(metric):
        return format(metric.value.normalize(), "f")

    sales = latest("sales")
    if sales:
        fill(
            indicators["sales_scale"],
            f"{sales.period} 年销售收入 {amount(sales)} 万元",
            metric_sections[sales.source],
        )
    research = latest("research")
    if research:
        revenue = next(
            (
                m
                for m in metrics
                if m.kind == "sales"
                and m.source == research.source
                and m.period == research.period
                and m.value > 0
            ),
            None,
        )
        text = f"{research.period} 年研发投入 {amount(research)} 万元"
        if revenue:
            text += f"，按同期销售收入 {amount(revenue)} 万元计算，研发投入占比 {research.value / revenue.value:.2%}"
        fill(indicators["research_ratio"], text, metric_sections[research.source])

    staff = []
    staff_sources = []
    for kind, label in (
        ("social_insurance", "社保参保"),
        ("employees", "在发工资人员"),
        ("technical_staff", "科技人员"),
    ):
        metric = latest(kind)
        if metric:
            staff.append(f"{metric.period} 年{label} {amount(metric)} 人")
            staff_sources.append(metric_sections[metric.source])
    fill(indicators["staff_size"], "；".join(staff), *staff_sources)

    education = {}
    for metric in metrics:
        if metric.kind == "education":
            education.setdefault(metric.period, amount(metric))
    if education:
        fill(
            overview["talent_qualifications"],
            "、".join(
                f"{category} {value} 人" for category, value in education.items()
            ),
            "企业跟进 · 经营指标",
        )

    technical = []
    technical_sources = []
    if basic.product or basic.technology:
        technical.extend(filter(None, [basic.product, basic.technology]))
        technical_sources.append("基本信息")
    equipment = latest("equipment")
    if equipment:
        technical.append(f"{equipment.period} 年设备原值 {amount(equipment)} 万元")
        technical_sources.append(metric_sections[equipment.source])
    fill(indicators["technology_benchmark"], "；".join(technical), *technical_sources)

    qualification_notes = []
    if context.qualifications:
        badge_source = source_id("企业资质")
        rows = overview["qualifications_and_honors"]
        for badge in context.qualifications:
            existing = next((row for row in rows if row["name"] == badge.name), None)
            text = badge.name + (f"（{badge.year} 年）" if badge.year else "")
            if existing:
                if (
                    badge.year
                    and existing["awarded_year"]
                    and existing["awarded_year"] != badge.year
                ):
                    text += f"，公开资料记录为 {existing['awarded_year']} 年，年份待核"
                else:
                    existing["awarded_year"] = existing["awarded_year"] or badge.year
                    existing["source_ids"] = list(
                        dict.fromkeys([*existing["source_ids"], badge_source])
                    )
            else:
                rows.append(
                    {
                        "department": "其他",
                        "name": badge.name,
                        "awarded_year": badge.year,
                        "source_ids": [badge_source],
                    }
                )
            qualification_notes.append(text)
    badge_sections = ["企业资质"] if qualification_notes else []
    if context.qualification_tags:
        qualification_notes.append(
            f"基本信息中的资质标签（待核验）：{context.qualification_tags}"
        )
        badge_sections.append("基本信息")
    fill(
        indicators["qualifications_and_honors"],
        "；".join(qualification_notes),
        *badge_sections,
    )
