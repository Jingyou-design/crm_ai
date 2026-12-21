import logging
import os
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.errors import PdfReadError

from app.analysis.api.schema import ReportDocument
from app.analysis.workflow.word_report import render_report

PDF_MEDIA_TYPE = "application/pdf"
WATERMARK = Path(__file__).resolve().parents[1] / "templates" / "report-watermark.pdf"
logger = logging.getLogger(__name__)


class PdfExportError(Exception):
    pass


def render_pdf(report: ReportDocument) -> bytes:
    with TemporaryDirectory(prefix="crm-report-") as temporary:
        directory = Path(temporary)
        source = directory / "report.docx"
        source.write_bytes(render_report(report, uniform_body=True))
        try:
            subprocess.run(
                [
                    os.environ.get("SOFFICE_PATH", "soffice"),
                    f"-env:UserInstallation={(directory / 'profile').as_uri()}",
                    "--headless",
                    "--convert-to",
                    "pdf:writer_pdf_Export",
                    "--outdir",
                    str(directory),
                    str(source),
                ],
                check=True,
                capture_output=True,
                timeout=25,
            )
            pdf = PdfWriter(clone_from=source.with_suffix(".pdf"))
            watermark = PdfReader(WATERMARK).pages[0]
            for page in pdf.pages:
                bounds = page.cropbox
                position = (
                    Transformation()
                    .scale(
                        bounds.width / watermark.mediabox.width,
                        bounds.height / watermark.mediabox.height,
                    )
                    .translate(float(bounds.left), float(bounds.bottom))
                )
                page.merge_transformed_page(watermark, position)
                page.compress_content_streams()
            output = BytesIO()
            pdf.write(output)
            return output.getvalue()
        except (OSError, PdfReadError, subprocess.SubprocessError) as error:
            logger.warning("Report PDF conversion failed: %s", type(error).__name__)
            raise PdfExportError("PDF 暂时无法生成，请稍后重试") from error
