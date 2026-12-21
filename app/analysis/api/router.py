from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response

from app.analysis.api.schema import AnalyzeRequest, AnalyzeResponse, ReportDocument
from app.analysis.workflow.pdf_report import PDF_MEDIA_TYPE, PdfExportError, render_pdf
from app.analysis.workflow.research import analyze
from app.analysis.workflow.word_report import DOCX_MEDIA_TYPE, render_report

router = APIRouter()


@router.post("/analyze", response_model=AnalyzeResponse)
async def analyze_company(request: AnalyzeRequest):
    return await analyze(request)


@router.post(
    "/analyze/export",
    summary="将已保存报告字段渲染为 Word 或 PDF",
    response_class=Response,
    responses={
        200: {
            "content": {
                DOCX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}},
                PDF_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}},
            }
        },
        503: {"description": "PDF 转换失败或超时"},
    },
)
def export_saved_report(
    report: ReportDocument,
    file_format: Literal["docx", "pdf"] = Query(..., alias="format"),
):
    if file_format == "docx":
        return Response(
            render_report(report),
            media_type=DOCX_MEDIA_TYPE,
            headers={"Cache-Control": "no-store"},
        )
    try:
        content = render_pdf(report)
    except PdfExportError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return Response(
        content, media_type=PDF_MEDIA_TYPE, headers={"Cache-Control": "no-store"}
    )
