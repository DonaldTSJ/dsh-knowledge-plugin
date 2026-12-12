"""Bounded, local document readers and the knowledge worker's adapter interface."""

import io
from importlib.util import find_spec
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from kb_providers import fetch_web, parse_pdf_remote, probe_pdf_remote, remote_embed, rerank

DOCUMENT_EXTENSIONS = frozenset(
    ".pdf .docx .doc .pptx .xlsx .xls .odt .odp .ods .rtf .md .markdown .txt .csv .html .htm .epub".split()
)
MAX_ENTRY_BYTES = 24 * 1024 * 1024
MAX_ARCHIVE_BYTES = 160 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_TEXT = 2_000_000
LOCAL_PDF_PROCESSORS = {None, "", "none", "default", "local", "local-doc", "local-document"}


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _decode(data):
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return data.decode("utf-32")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    if len(data) >= 4 and 2 * data.count(b"\x00") > len(data) // 2:
        for encoding in ("utf-16-le", "utf-16-be"):
            try:
                text = data.decode(encoding)
                if "\x00" not in text:
                    return text
            except UnicodeDecodeError:
                continue
    try:
        from charset_normalizer import from_bytes

        # These formats are commonly supplied by Chinese Windows installations.
        detected = from_bytes(data, cp_isolation=["gb18030", "big5", "cp1252", "shift_jis", "utf_8"]).best()
        if detected and detected.encoding not in {"cp1252", "latin_1"}:
            return str(detected)
    except ImportError:
        pass
    for encoding in ("gb18030", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别文档编码。请使用 UTF-8、UTF-16、GB18030 或常见 Windows 文本编码。")


def _checked_archive(data):
    archive = ZipFile(io.BytesIO(data))
    members = archive.infolist()
    if len(members) > 12_000 or sum(member.file_size for member in members) > MAX_ARCHIVE_BYTES:
        archive.close()
        raise ValueError("解压后的文档内容过大。")
    return archive


def _member(archive, path):
    info = archive.getinfo(path)
    if info.file_size > MAX_ENTRY_BYTES:
        raise ValueError("文档中的单个组件过大。")
    with archive.open(info) as stream:
        data = stream.read(MAX_ENTRY_BYTES + 1)
    if len(data) > MAX_ENTRY_BYTES:
        raise ValueError("文档中的单个组件过大。")
    return data


def _xml(archive, path):
    data = _member(archive, path)
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", data, re.I):
        raise ValueError("文档包含不支持的 XML 声明。")
    return ElementTree.fromstring(data)


def _text_node(element):
    parts = []
    for child in element.iter():
        tag = _local(child.tag)
        if tag == "t":
            parts.append(child.text or "")
        elif tag == "tab":
            parts.append("\t")
        elif tag in {"br", "cr"}:
            parts.append("\n")
    return "".join(parts).strip()


def _word(data):
    with _checked_archive(data) as archive:
        root = _xml(archive, "word/document.xml")
    body = next((item for item in root if _local(item.tag) == "body"), root)
    blocks = []
    for element in body:
        tag = _local(element.tag)
        if tag == "tbl":
            rows = []
            for row in (item for item in element if _local(item.tag) == "tr"):
                cells = []
                for cell in (item for item in row if _local(item.tag) == "tc"):
                    cells.append(" / ".join(filter(None, (_text_node(p) for p in cell if _local(p.tag) == "p"))))
                if any(cells):
                    rows.append(" | ".join(cells))
            blocks.append("\n".join(rows))
        elif tag == "p":
            blocks.append(_text_node(element))
        else:
            blocks.extend(_text_node(p) for p in element.iter() if _local(p.tag) == "p")
    return "\n\n".join(filter(None, blocks))


def _workbook(data):
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise ValueError("读取 XLSX 需要 openpyxl。") from error
    with _checked_archive(data) as archive:
        for entry in archive.infolist():
            if entry.filename.endswith(".xml") and entry.file_size > MAX_ENTRY_BYTES:
                raise ValueError("Excel 表格中的单个组件过大。")
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    sections, length = [], 0
    try:
        for sheet in book:
            rows = [f"## {sheet.title}"]
            # Ignore the file's declared dimension; malformed workbooks often claim A1:XFD1048576.
            sheet.reset_dimensions()
            for row in sheet.values:
                if not any(value is not None for value in row):
                    continue
                cells = [str(value) if value is not None else "" for value in row]
                while cells and not cells[-1]:
                    cells.pop()
                text = " | ".join(cells)
                length += len(text)
                if length > MAX_TEXT:
                    raise ValueError("Excel 提取文本过长。")
                rows.append(text)
            if len(rows) > 1:
                sections.append("\n".join(rows))
    finally:
        book.close()
    return "\n\n".join(sections)


def _slides(data):
    with _checked_archive(data) as archive:
        names = [name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)]
        names.sort(key=lambda name: int(re.search(r"\d+", name).group()))
        sections = []
        for number, name in enumerate(names, start=1):
            paragraphs = (_text_node(node) for node in _xml(archive, name).iter() if _local(node.tag) == "p")
            text = "\n".join(filter(None, paragraphs))
            if text:
                sections.append(f"## 幻灯片 {number}\n{text}")
    return "\n\n".join(sections)


def _odf_text(node):
    text = [node.text or ""]
    for child in node:
        tag = _local(child.tag)
        text.append("\t" if tag == "tab" else "\n" if tag == "line-break" else " " if tag == "s" else _odf_text(child))
        text.append(child.tail or "")
    return "".join(text)


def _odf(data, extension):
    with _checked_archive(data) as archive:
        root = _xml(archive, "content.xml")
    body = next((item for item in root if _local(item.tag) == "body"), root)
    if extension != ".ods":
        return "\n\n".join(
            text for node in body.iter() if _local(node.tag) in {"p", "h"}
            if (text := _odf_text(node).strip())
        )
    sections = []
    for table in (node for node in body.iter() if _local(node.tag) == "table"):
        name = next((value for attr, value in table.attrib.items() if _local(attr) == "name"), "")
        rows = []
        for row in (node for node in table.iter() if _local(node.tag) == "table-row"):
            cells = []
            for cell in row:
                if _local(cell.tag) not in {"table-cell", "covered-table-cell"}:
                    continue
                text = "\n".join(_odf_text(p).strip() for p in cell if _local(p.tag) == "p")
                if not text:
                    values = {"value", "string-value", "date-value", "time-value", "boolean-value"}
                    text = next((value for attr, value in cell.attrib.items() if _local(attr) in values), "")
                cells.append(text)
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            sections.append("\n".join(([f"## {name}"] if name else []) + rows))
    return "\n\n".join(sections)


class _HtmlText(HTMLParser):
    BLOCKS = frozenset("p div section article main header footer h1 h2 h3 h4 h5 h6 ul ol li br pre blockquote tr table hr".split())
    IGNORED = frozenset("script style noscript template svg head".split())

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.title = []
        self.ignored = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.IGNORED:
            self.ignored.append(tag)
        if tag == "title":
            self.in_title = True
        if not self.ignored and (tag in self.BLOCKS or tag in {"td", "th"}):
            self.parts.append(" | " if tag in {"td", "th"} else "\n")

    def handle_endtag(self, tag):
        if self.ignored and tag == self.ignored[-1]:
            self.ignored.pop()
        if tag == "title":
            self.in_title = False
        if not self.ignored and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.ignored:
            self.parts.append(data)


def html_text(html):
    parser = _HtmlText()
    parser.feed(html)
    text = "".join(parser.parts)
    text = "\n".join(" ".join(line.split()) for line in text.splitlines())
    return " ".join("".join(parser.title).split()), re.sub(r"\n{3,}", "\n\n", text).strip()


def _epub(data):
    with _checked_archive(data) as archive:
        manifest = _xml(archive, "META-INF/container.xml")
        rootfile = next((node.get("full-path") for node in manifest.iter() if _local(node.tag) == "rootfile"), "")
        if not rootfile:
            raise ValueError("EPUB 缺少内容目录。")
        package = _xml(archive, rootfile)
        package_dir = str(PurePosixPath(rootfile).parent)
        from urllib.parse import unquote, urlsplit

        documents = {
            node.get("id"): posixpath.normpath(posixpath.join(package_dir, unquote(urlsplit(node.get("href", "")).path)))
            for node in package.iter()
            if _local(node.tag) == "item" and node.get("media-type") in {"application/xhtml+xml", "text/html"}
        }
        order = [documents[node.get("idref")] for node in package.iter()
                 if _local(node.tag) == "itemref" and node.get("idref") in documents]
        chapters = [html_text(_decode(_member(archive, name)))[1] for name in (order or documents.values())]
    return "\n\n".join(filter(None, chapters))


def _office_convert(path, data):
    requested = os.environ.get("DSH_KB_SOFFICE")
    executable = requested or shutil.which("soffice") or shutil.which("libreoffice")
    if not executable and os.name == "nt":
        candidate = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "LibreOffice" / "program" / "soffice.com"
        if candidate.is_file():
            executable = str(candidate)
    if not executable:
        raise ValueError("导入旧版 DOC、XLS 或 RTF 需要本机 LibreOffice，可用 DSH_KB_SOFFICE 指定路径。")

    extension = path.suffix.lower()
    output_format = {".doc": "docx", ".xls": "xlsx", ".rtf": "txt:Text (encoded):UTF8"}[extension]
    with tempfile.TemporaryDirectory(prefix="dsh-kb-office-", ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        profile = root / "profile" / "user"
        profile.mkdir(parents=True)
        (profile / "registrymodifications.xcu").write_text(
            '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
            '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
            '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>'
            '<item oor:path="/org.openoffice.Office.Writer/Content/Update">'
            '<prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>'
            '<item oor:path="/org.openoffice.Office.Calc/Content/Update">'
            '<prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>'
            '<item oor:path="/org.openoffice.Office.Update/Update">'
            '<prop oor:name="Enabled" oor:op="fuse"><value>false</value></prop></item>'
            '<item oor:path="/org.openoffice.Office.Jobs/Jobs/org.openoffice.Office.Jobs:Job[&apos;UpdateCheck&apos;]/Arguments">'
            '<prop oor:name="AutoCheckEnabled" oor:op="fuse"><value>false</value></prop></item>'
            '</oor:items>', encoding="utf-8",
        )
        source = root / ("document" + extension)
        source.write_bytes(data)
        args = [
            executable, "-env:UserInstallation=" + profile.parent.as_uri(), "--headless", "--invisible",
            "--nodefault", "--nofirststartwizard", "--norestore", "--convert-to", output_format,
            "--outdir", directory, str(source),
        ]
        try:
            result = subprocess.run(
                args, capture_output=True, timeout=55,
                env={**os.environ, "LIBO_UPDATER_URL": (root / "disabled-update").as_uri()},
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired as error:
            raise ValueError("LibreOffice 转换文档超时。") from error
        converted = source.with_suffix("." + output_format.split(":", 1)[0])
        if result.returncode or not converted.is_file():
            raise ValueError(f"LibreOffice 无法转换 {extension.upper()} 文档。")
        if converted.stat().st_size > MAX_ENTRY_BYTES:
            raise ValueError("转换后的文档过大。")
        output = converted.read_bytes()
    if extension == ".doc":
        return _word(output)
    if extension == ".xls":
        return _workbook(output)
    return _decode(output)


def _pdf_pages(content, use_ocr):
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise ValueError("PDF 已加密，请使用可读取的副本。")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ValueError(f"PDF 最多支持 {MAX_PDF_PAGES} 页。")
        pages = [(index, page.extract_text() or "") for index, page in enumerate(reader.pages, 1)]
    except PyPdfError as error:
        raise ValueError("无法读取 PDF 文字层。") from error
    if not use_ocr or all(text.strip() for _, text in pages):
        return pages
    try:
        import pypdfium2
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as error:
        raise ValueError("本地 OCR 需要 pypdfium2 和 rapidocr-onnxruntime。") from error

    result = []
    with pypdfium2.PdfDocument(content) as document:
        ocr = RapidOCR(intra_op_num_threads=4, inter_op_num_threads=1)
        for index, text in pages:
            if text.strip():
                result.append((index, text))
                continue
            page = document[index - 1]
            try:
                width, height = page.get_size()
                scale = min(2.6, 2400 / max(1, width, height))
                bitmap = page.render(scale=scale)
                try:
                    import numpy as np

                    rgb = np.asarray(bitmap.to_pil().convert("RGB"))
                    lines, _ = ocr(rgb[:, :, ::-1].copy())
                    result.append((index, "\n".join(str(item[1]) for item in lines or [])))
                finally:
                    bitmap.close()
            finally:
                page.close()
    return result


def parse_document(path, content, processor=None):
    """Return the parsed text segments, with 1-based PDF page numbers where available."""
    path = Path(path)
    extension = path.suffix.lower()
    if extension not in DOCUMENT_EXTENSIONS:
        raise ValueError("这份资料的扩展名不在支持列表中。")
    if not content:
        raise ValueError("文件为空。")
    processor = processor or {}
    kind = processor.get("kind")
    try:
        if extension == ".pdf":
            if kind in LOCAL_PDF_PROCESSORS:
                return _pdf_pages(content, kind in {"local", "local-doc", "local-document"})
            return parse_pdf_remote(path, content, processor)
        if extension == ".docx":
            text = _word(content)
        elif extension == ".xlsx":
            text = _workbook(content)
        elif extension == ".pptx":
            text = _slides(content)
        elif extension in {".odt", ".odp", ".ods"}:
            text = _odf(content, extension)
        elif extension == ".epub":
            text = _epub(content)
        elif extension in {".doc", ".xls", ".rtf"}:
            text = _office_convert(path, content)
        elif extension in {".html", ".htm"}:
            text = html_text(_decode(content))[1]
        else:
            text = _decode(content)
    except (BadZipFile, ElementTree.ParseError, KeyError) as error:
        raise ValueError(f"{extension.upper()} 文档结构无效或受损。") from error
    if len(text) > MAX_TEXT:
        raise ValueError("文档提取文本过长。")
    return [(None, text)]


def probe_processor(provider):
    kind = (provider or {}).get("kind") or "none"
    if kind not in LOCAL_PDF_PROCESSORS:
        return probe_pdf_remote(provider)
    needs_ocr = kind in {"local", "local-doc", "local-document"}
    modules = ["pypdf"] + (["pypdfium2", "rapidocr_onnxruntime"] if needs_ocr else [])
    missing = [module for module in modules if find_spec(module) is None]
    if missing:
        raise ValueError("缺少本地解析依赖：" + "、".join(missing))
    return {
        "ready": True,
        "kind": kind,
        "verified": "local",
        "details": "本地 OCR 依赖可用。" if needs_ocr else "本地文档读取器可用。",
    }
