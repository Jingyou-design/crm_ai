import asyncio
import hashlib
import html
import ipaddress
import json
import mimetypes
import re
import shlex
import socket
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from secrets import token_hex
from urllib.parse import unquote, urljoin, urlparse

import qrcode
from lxml import html as lxml_html
from PIL import Image

from app.policy.config import settings

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_QR_TARGETS = 5
MAX_LANDING_FILES = 10
ARCHIVE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
FILE_TOKEN_RE = re.compile(r"^[a-f0-9]{16}(?:\.[A-Za-z0-9]{1,10})?$")
DOWNLOAD_SUFFIXES = {
    ".7z",
    ".csv",
    ".doc",
    ".docx",
    ".jpeg",
    ".jpg",
    ".pdf",
    ".png",
    ".ppt",
    ".pptx",
    ".rar",
    ".txt",
    ".xls",
    ".xlsx",
    ".zip",
}


@dataclass
class DownloadedAsset:
    content: bytes
    content_type: str
    final_url: str
    suggested_name: str


@dataclass
class WechatAttachmentArchive:
    article_id: int
    title: str
    source_url: str
    key: str = field(default_factory=lambda: token_hex(16))
    files: list[dict] = field(default_factory=list)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    @property
    def url(self) -> str:
        return attachment_page_url(self.key)

    @property
    def qr_code_url(self) -> str:
        return f"{self.url}/qrcode.png"

    async def add(self, asset: DownloadedAsset, name: str) -> dict:
        async with self._lock:
            item = await asyncio.to_thread(self._store, asset, name)
            if not any(file["token"] == item["token"] for file in self.files):
                self.files.append(item)
                await asyncio.to_thread(self._write_manifest)
            return item

    def _store(self, asset: DownloadedAsset, name: str) -> dict:
        if not asset.content or len(asset.content) > MAX_ATTACHMENT_BYTES:
            raise ValueError("附件为空或超过 25 MB")
        safe_name = _safe_name(name or asset.suggested_name or "附件")
        suffix = Path(safe_name).suffix.lower()
        token = hashlib.sha256(asset.content).hexdigest()[:16]
        if suffix in DOWNLOAD_SUFFIXES:
            token += suffix
        directory = _archive_directory(self.key)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / token
        if not path.exists():
            path.write_bytes(asset.content)
        return {
            "token": token,
            "name": safe_name,
            "content_type": asset.content_type
            or mimetypes.guess_type(safe_name)[0]
            or "application/octet-stream",
            "size": len(asset.content),
            "source_url": asset.final_url,
            "download_url": f"{self.url}/{token}",
        }

    def _write_manifest(self) -> None:
        directory = _archive_directory(self.key)
        payload = {
            "article_id": self.article_id,
            "title": self.title,
            "source_url": self.source_url,
            "created_at": datetime.now(UTC).isoformat(),
            "files": self.files,
        }
        temporary = directory / "manifest.json.tmp"
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
        temporary.replace(directory / "manifest.json")


def create_wechat_attachment_archive(
    article_id: int, title: str, source_url: str
) -> WechatAttachmentArchive:
    return WechatAttachmentArchive(article_id=article_id, title=title, source_url=source_url)


async def archive_wechat_asset(
    backend,
    archive: WechatAttachmentArchive,
    asset_url: str,
    name: str,
) -> dict:
    source = await _sandbox_download(backend, asset_url, archive.source_url)
    qr_urls = _qr_urls(source.content)
    if "二维码" in name and not qr_urls:
        raise ValueError("未能识别该附件二维码，请保留原图并人工核对")
    assets: list[DownloadedAsset] = []
    if qr_urls:
        for qr_url in qr_urls[:MAX_QR_TARGETS]:
            target = await _sandbox_download(backend, qr_url, asset_url)
            if _is_html(target):
                links = _download_links(target.content, target.final_url)
                markdown_url = _alternate_markdown_url(target.content, target.final_url)
                if not links and markdown_url:
                    markdown = await _sandbox_download(
                        backend, markdown_url, target.final_url
                    )
                    links = _markdown_download_links(
                        markdown.content, markdown.final_url
                    )
                if not links:
                    raise ValueError("二维码指向中转页面，但页面没有可直接下载的附件")
                assets.extend(
                    [
                        await _sandbox_download(backend, link, target.final_url)
                        for link in links[:MAX_LANDING_FILES]
                    ]
                )
            else:
                assets.append(target)
    else:
        assets.append(source)
    files = []
    for index, asset in enumerate(assets):
        file_name = _attachment_name(asset, name)
        if len(assets) > 1 and not Path(file_name).suffix:
            file_name = f"{file_name}-{index + 1}"
        files.append(await archive.add(asset, file_name))
    return {
        "files": files,
        "archive_url": archive.url,
        "qr_code_url": archive.qr_code_url,
    }


async def _sandbox_download(backend, url: str, referer: str) -> DownloadedAsset:
    await asyncio.to_thread(_validate_public_url, url)
    identifier = token_hex(8)
    body_path = f"/workspace/{identifier}.body"
    header_path = f"/workspace/{identifier}.headers"
    command = " ".join(
        [
            "curl -fsSL",
            "--max-time 90",
            f"--max-filesize {MAX_ATTACHMENT_BYTES}",
            "--proto '=http,https'",
            "--proto-redir '=http,https'",
            "-A 'Mozilla/5.0'",
            f"-e {shlex.quote(referer)}",
            f"-D {shlex.quote(header_path)}",
            f"-o {shlex.quote(body_path)}",
            "-w '%{content_type}\\n%{url_effective}'",
            shlex.quote(url),
        ]
    )
    result = await backend.aexecute(command, timeout=100)
    if result.exit_code != 0:
        raise ValueError(f"附件下载失败：{result.output.strip() or result.exit_code}")
    responses = await backend.adownload_files([body_path, header_path])
    if len(responses) != 2 or responses[0].error or responses[0].content is None:
        raise ValueError("附件未能从沙箱取回")
    content = responses[0].content
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise ValueError("附件超过 25 MB")
    headers = (
        responses[1].content.decode("utf-8", "replace")
        if not responses[1].error and responses[1].content
        else ""
    )
    output_lines = result.output.strip().splitlines()
    content_type = _last_header(headers, "content-type")
    if not content_type and output_lines:
        content_type = output_lines[0]
    final_url = output_lines[-1] if len(output_lines) > 1 else url
    await asyncio.to_thread(_validate_public_url, final_url)
    return DownloadedAsset(
        content=content,
        content_type=content_type.split(";", 1)[0].strip().lower(),
        final_url=final_url,
        suggested_name=_content_disposition_name(headers)
        or unquote(Path(urlparse(final_url).path).name),
    )


def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("附件地址必须是公网 HTTP/HTTPS URL")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443)
    except OSError as error:
        raise ValueError("附件地址无法解析") from error
    for info in addresses:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValueError("附件地址不能指向本机或内网")


def _qr_urls(content: bytes) -> list[str]:
    try:
        from pyzbar.pyzbar import decode

        image = Image.open(BytesIO(content))
        results = decode(image)
    except (ImportError, OSError, ValueError):
        return []
    values = [result.data.decode("utf-8", "replace") for result in results]
    return [value for value in values if urlparse(value).scheme in {"http", "https"}]


def _is_html(asset: DownloadedAsset) -> bool:
    return asset.content_type in {"text/html", "application/xhtml+xml"}


def _download_links(content: bytes, base_url: str) -> list[str]:
    try:
        document = lxml_html.fromstring(content)
    except (ValueError, lxml_html.ParserError):
        return []
    links = []
    for node in document.xpath("//a[@href]"):
        href = node.get("href")
        url = urljoin(base_url, href)
        text = unquote(urlparse(url).path).lower()
        label = "".join(node.text_content().split())
        if (
            Path(text).suffix in DOWNLOAD_SUFFIXES
            or node.get("download") is not None
            or "下载" in label
        ) and url not in links:
            links.append(url)
    return links


def _alternate_markdown_url(content: bytes, base_url: str) -> str:
    try:
        document = lxml_html.fromstring(content)
    except (ValueError, lxml_html.ParserError):
        return ""
    node = document.xpath(
        '//link[contains(concat(" ", normalize-space(@rel), " "), " alternate ") '
        'and translate(@type, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")='
        '"text/markdown"]/@href'
    )
    return urljoin(base_url, node[0]) if node else ""


def _markdown_download_links(content: bytes, base_url: str) -> list[str]:
    text = content.decode("utf-8", "replace")
    links = []
    for href in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
        url = urljoin(base_url, html.unescape(href.strip().strip("<>")))
        if (
            Path(unquote(urlparse(url).path)).suffix.lower() in DOWNLOAD_SUFFIXES
            and url not in links
        ):
            links.append(url)
    return links


def _last_header(headers: str, name: str) -> str:
    prefix = f"{name.lower()}:"
    for line in reversed(headers.splitlines()):
        if line.lower().startswith(prefix):
            return line.split(":", 1)[1].strip()
    return ""


def _content_disposition_name(headers: str) -> str:
    value = _last_header(headers, "content-disposition")
    encoded = re.search(r"filename\*=UTF-8''([^;]+)", value, re.IGNORECASE)
    if encoded:
        return unquote(encoded.group(1).strip())
    plain = re.search(r'filename="?([^";]+)', value, re.IGNORECASE)
    return unquote(plain.group(1).strip()) if plain else ""


def _attachment_name(asset: DownloadedAsset, requested_name: str) -> str:
    suggested = _safe_name(asset.suggested_name) if asset.suggested_name else ""
    name = suggested if Path(suggested).suffix.lower() in DOWNLOAD_SUFFIXES else requested_name or suggested
    if Path(name).suffix:
        return name
    extension = mimetypes.guess_extension(asset.content_type) or ""
    return f"{name or '附件'}{extension if extension in DOWNLOAD_SUFFIXES else ''}"


def _safe_name(name: str) -> str:
    name = Path(unquote(name)).name.strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    return name[:180] or "附件"


def _storage_root() -> Path:
    return Path(settings.attachment_storage_path).resolve()


def _archive_directory(key: str) -> Path:
    if not ARCHIVE_KEY_RE.fullmatch(key):
        raise FileNotFoundError("附件归档不存在")
    return _storage_root() / key


def attachment_page_url(key: str) -> str:
    return f"{settings.attachment_public_base_url.rstrip('/')}/attachments/{key}"


def load_manifest(key: str) -> dict:
    path = _archive_directory(key) / "manifest.json"
    if not path.is_file():
        raise FileNotFoundError("附件归档不存在")
    return json.loads(path.read_text("utf-8"))


def attachment_file(key: str, token: str) -> tuple[Path, str, str]:
    if not FILE_TOKEN_RE.fullmatch(token):
        raise FileNotFoundError("附件不存在")
    manifest = load_manifest(key)
    item = next((file for file in manifest["files"] if file["token"] == token), None)
    path = _archive_directory(key) / token
    if item is None or not path.is_file():
        raise FileNotFoundError("附件不存在")
    return path, item["name"], item["content_type"]


def render_attachment_page(key: str) -> str:
    manifest = load_manifest(key)
    base_url = attachment_page_url(key)
    items = "".join(
        f'<li><a href="{html.escape(base_url + "/" + file["token"], quote=True)}">'
        f'{html.escape(file["name"])}</a> '
        f'<small>{file["size"] / 1024:.1f} KB</small></li>'
        for file in manifest["files"]
    )
    return (
        "<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(manifest['title'])} - 附件下载</title>"
        "<style>body{max-width:760px;margin:40px auto;padding:0 20px;font:16px/1.7 "
        "system-ui;color:#172033}h1{font-size:24px}li{margin:14px 0}a{color:#1677ff}" 
        "small{color:#778399}</style>"
        f"<h1>{html.escape(manifest['title'])}</h1><p>本页共 {len(manifest['files'])} 个附件</p>"
        f"<ol>{items}</ol></html>"
    )


def render_attachment_qr(key: str) -> bytes:
    load_manifest(key)
    image = qrcode.make(attachment_page_url(key))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def render_archive_block(archive: WechatAttachmentArchive) -> str:
    if not archive.files:
        return ""
    url = html.escape(archive.url, quote=True)
    qr_url = html.escape(archive.qr_code_url, quote=True)
    return (
        '<section style="margin:24px 0;text-align:center;">'
        '<p style="font-size:18px;font-weight:700;">附件下载</p>'
        f'<p><a href="{url}">查看并下载本篇全部附件</a></p>'
        f'<img src="{qr_url}" alt="本篇附件下载二维码" '
        'style="display:block;width:180px;height:180px;margin:12px auto;">'
        "</section>"
    )


__all__ = [
    "WechatAttachmentArchive",
    "archive_wechat_asset",
    "attachment_file",
    "create_wechat_attachment_archive",
    "render_archive_block",
    "render_attachment_page",
    "render_attachment_qr",
]
