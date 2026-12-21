from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class CrmBasic(BaseModel):
    address: str = ""
    province: str = ""
    city: str = ""
    town: str = ""
    established_at: str = ""
    industry: str = ""
    legal_representative: str = ""
    business: str = ""
    product: str = ""
    technology: str = ""


class CrmMetric(BaseModel):
    kind: Literal[
        "sales",
        "research",
        "social_insurance",
        "education",
        "equipment",
        "employees",
        "technical_staff",
    ]
    period: str
    value: Decimal = Field(ge=0)
    source: Literal["follow", "annual"]


class CrmQualification(BaseModel):
    name: str
    year: int | None = None


class CrmContext(BaseModel):
    basic: CrmBasic = Field(default_factory=CrmBasic)
    metrics: list[CrmMetric] = Field(default_factory=list)
    qualifications: list[CrmQualification] = Field(default_factory=list)
    qualification_tags: str = ""


class AnalyzeRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    address: str = Field(default="", max_length=500)
    industry: str = Field(default="", max_length=200)
    code: str = Field(default="", max_length=80)
    crm_context: CrmContext | None = None


class ReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Fact(ReportModel):
    content: str | None = Field(description="基于公开证据的概述；没有资料使用 null")
    source_ids: list[int]


class CitedItem(ReportModel):
    source_ids: list[int] = Field(description="生成内容的公开来源编号")


Department = Literal["经信", "科技", "市监", "发改", "人社", "其他"]
IpCategory = Literal[
    "发明专利", "实用新型", "外观设计", "软件著作权", "商标", "主持或参与标准"
]


class ReportCover(ReportModel):
    company_name: str
    report_number: str | None = None
    prepared_by: str | None = None
    prepared_on: str
    classification: str | None = None


class DiagnosticIndicators(ReportModel):
    sales_scale: Fact
    technology_benchmark: Fact
    intellectual_property: Fact
    qualifications_and_honors: Fact
    research_ratio: Fact
    staff_size: Fact


class Diagnosis(ReportModel):
    indicators: DiagnosticIndicators
    overall_assessment: Fact
    effectiveness: Fact
    gaps: Fact
    empowerment_path: Fact
    summary: Fact


class CompanyProfile(ReportModel):
    region: Fact
    established_at: Fact
    industry: Fact
    legal_representative: Fact
    major_shareholders: Fact


class RelatedCompany(CitedItem):
    name: str = Field(description="企业主体全称；不得填写自然人股东、实控人或董事姓名")
    relationship: str = Field(
        description="关系及依据、对应时点，不从相同法人或名称推定控制关系"
    )
    innovation_activity: str | None


class IpInventory(CitedItem):
    category: IpCategory
    total_grants: int | None = Field(ge=0)
    applications_last_three_years: int | None = Field(ge=0)
    grants_last_three_years: int | None = Field(ge=0)
    partial: bool = False


class InventionPatent(CitedItem):
    name: str
    number: str | None
    inventors: list[str]
    status: str | None = Field(default=None, description="有来源的专利法律状态")


class TenderAward(CitedItem):
    awarded_on: str | None
    tenderer: str | None
    awarded_content: str


class QualificationHonor(CitedItem):
    department: Department
    name: str
    awarded_year: int | None


class PeerComparison(CitedItem):
    company: str
    qualifications: str | None
    intellectual_property: str | None
    other: str | None


class InnovationOverview(ReportModel):
    company_profile: CompanyProfile
    related_innovative_companies: list[RelatedCompany]
    ip_inventory: list[IpInventory]
    invention_patents: list[InventionPatent]
    talent_qualifications: Fact
    talent_programs: Fact
    talent_development: Fact
    tender_awards: list[TenderAward] = Field(max_length=10)
    qualifications_and_honors: list[QualificationHonor]
    peer_comparisons: list[PeerComparison] = Field(max_length=5)
    peer_summary: Fact


class ResearchUpdate(CitedItem):
    name: str
    occurred_on: str | None
    details: str
    fit_with_315: str | None
    fit_with_415x: str | None
    disclosed_projects: str | None


class ResearchCollaboration(CitedItem):
    institution: str
    model: str | None
    outcomes: str | None


class TechnologyTracking(ReportModel):
    recent_research: list[ResearchUpdate]
    research_summary: Fact
    collaborations: list[ResearchCollaboration]


class IpApplicationPlan(CitedItem):
    year: int | None
    category: IpCategory
    application_count: int | None = Field(ge=0)
    direction: str | None


class QualificationPlan(CitedItem):
    department: Department
    project_name: str
    subsidy: str | None
    application_year: int | None
    key_conditions: str | None


class ResearchManagementRequirement(CitedItem):
    item: str
    requirement: str


class CommercializationMaterial(CitedItem):
    material_type: str
    purpose: str | None
    current_status: str | None
    required_supplement: str | None


class QualificationMaintenance(CitedItem):
    qualification: str
    validity_period: str | None
    annual_actions: str | None
    key_deadlines: str | None


class EmpowermentMatrix(ReportModel):
    ip_application_plan: list[IpApplicationPlan]
    qualification_plan: list[QualificationPlan]
    research_management: list[ResearchManagementRequirement]
    commercialization_materials: list[CommercializationMaterial]
    qualification_maintenance: list[QualificationMaintenance]


class SourceNote(ReportModel):
    id: int
    publisher: str | None
    published_at: str | None = Field(description="来源明确披露的发布时间，未知 null")


class Source(SourceNote):
    title: str
    url: HttpUrl | None

    @model_validator(mode="after")
    def public_source_has_url(self):
        if self.url is None and self.publisher != "CRM":
            raise ValueError("公开来源必须提供链接")
        return self


class ReportContent(ReportModel):
    diagnosis: Diagnosis
    innovation_overview: InnovationOverview
    technology_tracking: TechnologyTracking
    empowerment_matrix: EmpowermentMatrix


class DraftReport(ReportContent):
    sources: list[SourceNote] = Field(min_length=1)

    @model_validator(mode="after")
    def require_generated_evidence(self):
        def check(value):
            if isinstance(value, Fact):
                if value.content and not value.source_ids:
                    raise ValueError("非空概述必须关联公开来源")
            elif isinstance(value, CitedItem):
                if not value.source_ids:
                    raise ValueError("报告明细必须关联公开来源")
            elif isinstance(value, BaseModel):
                for _, field in value:
                    check(field)
            elif isinstance(value, list):
                for item in value:
                    check(item)

        check(self)
        return self


class ReportDocument(ReportContent):
    cover: ReportCover


class AnalyzeResponse(ReportDocument):
    sources: list[Source] = Field(min_length=1)
    generated_at: str
    search_count: int
    search_providers: list[str]
