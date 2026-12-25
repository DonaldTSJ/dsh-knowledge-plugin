"""Read local Feishu snapshots and Office/PDF attachments. Never dereference URLs."""
import base64
import csv
from datetime import datetime, timedelta, timezone
import gzip
import io
import json
from pathlib import PurePosixPath
import posixpath
import re
import struct

from kb_adapters import (_checked_archive, _member, _xml, _local, _decode,
                         MAX_ENTRY_BYTES, MAX_ARCHIVE_BYTES, MAX_TEXT, MAX_PDF_PAGES)

OFFICE = {'.docx', '.pptx', '.xlsx'}
CONTAINERS = OFFICE | {'.pdf'}
IMAGES = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}
MAX_DEPTH = 3
MAX_FILES = 128


def _display(value, choices, users):
    if isinstance(value, list):
        return ' '.join(filter(None, (_display(x, choices, users) for x in value)))
    if isinstance(value, dict):
        if 'users' in value:
            return _display(value['users'], choices, users)
        return ' '.join(str(value[k]) for k in ('name', 'text', 'link') if value.get(k)) or users.get(
            str(value.get('id', '')), '')
    if value is None:
        return ''
    return choices.get(str(value), str(value))


def base_tables(data):
    raw = json.loads(data, parse_float=str)
    payload = base64.b64decode(raw['gzipSnapshot'], validate=True)
    with gzip.GzipFile(fileobj=io.BytesIO(payload)) as stream:
        content = stream.read(MAX_ENTRY_BYTES + 1)
    if len(content) > MAX_ENTRY_BYTES:
        raise ValueError('多维表格快照解压后过大。')
    snapshots = json.loads(content, parse_float=str)
    result = []
    labels = {}
    for entry in snapshots:
        block = entry['schema']['data']
        fields = block['table']['fieldMap']
        primary = next((k for k, v in fields.items() if v.get('isPrimary')), None)
        for ident, record in block['recordMap'].items():
            title = _display((record.get(primary) or {}).get('value'), {}, {})
            if title:
                labels[ident] = title[:150]
    used = 0
    for entry in snapshots:
        block = entry['schema']['data']
        table = block['table']
        name = table['meta']['name']
        users = {k: v.get('name', '') for k,v in (table.get('userMap') or {}).items() if isinstance(v, dict)}
        fields = table['fieldMap']
        choices = {k: {str(o['id']): str(o['name']) for o in (f.get('property') or {}).get('options') or []
                       if isinstance(o, dict) and 'id' in o and 'name' in o} for k,f in fields.items()}
        lines = [f'## 多维表格 {name} | ' + ' | '.join(f['name'] for f in fields.values())]
        used += len(lines[0])
        for i, (rid, record) in enumerate(block['recordMap'].items(), 1):
            row = []
            for key, cell in record.items():
                if not cell or key not in fields or cell.get('value') is None:
                    continue
                field = fields[key]
                value = cell['value']
                kind = field.get('fieldUIType')
                if kind in ('DateTime', 'CreatedTime', 'ModifiedTime') and isinstance(value, int):
                    value = datetime.fromtimestamp(value / 1000, timezone(timedelta(hours=8))).isoformat()
                text = _display(value, labels if kind in ('SingleLink','DuplexLink') else choices[key], users)
                if text:
                    row.append(field['name'] + '=' + text)
            line = f'{name} · 记录 {i} ({rid}) | ' + ' | '.join(row)
            used += len(line)+1
            if used > MAX_TEXT:
                raise ValueError('多维表格正文过长。')
            lines.append(line)
        result.append('\n'.join(lines))
    if not result:
        raise ValueError('多维表格快照为空。')
    return '\n\n'.join(result)


def csv_table(data):
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=',;\t|')
    except csv.Error:
        dialect = csv.excel
    rows = csv.reader(io.StringIO(text, newline=''), dialect)
    header = next(rows, [])
    if not header:
        return text
    out = ['CSV · 行 1 | ' + ' | '.join(header)]
    used = len(out[0])
    for number, row in enumerate(rows, 2):
        values = []
        for i, value in enumerate(row):
            if not value:
                continue
            key = header[i] if i < len(header) and header[i] else f'列{i+1}'
            used += len(value)+len(key)+4
            if used > MAX_TEXT:
                raise ValueError('CSV 展开后过长。')
            values.append(key + '=' + value)
        if values:
            out.append(f'行 {number} | ' + ' | '.join(values))
    return '\n'.join(out)


def workbook(data):
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    from contextlib import closing
    with _checked_archive(data) as z:
        for item in z.infolist():
            if item.filename.endswith('.xml') and item.file_size > MAX_ENTRY_BYTES:
                raise ValueError('工作簿组件过大。')
    def open_book(cached):
        return closing(load_workbook(io.BytesIO(data), read_only=True, data_only=cached, keep_links=False))
    out = []
    used = 0
    with open_book(False) as formulas, open_book(True) as values:
        for sheet, cached in zip(formulas, values, strict=True):
            sheet.reset_dimensions()
            cached.reset_dimensions()
            out.append('## 工作表 ' + sheet.title)
            labels = {}
            for n, (cells, results) in enumerate(zip(sheet.rows, cached.rows, strict=True), 1):
                if n > 200000:
                    raise ValueError('工作表行数超过限制。')
                fields = []
                for col, cell in enumerate(cells, 1):
                    if cell.value is None:
                        continue
                    key = get_column_letter(col)
                    value = str(getattr(cell.value, 'text', cell.value))
                    if cell.data_type == 'f':
                        value = '公式 ' + value
                        if col <= len(results) and results[col-1].value is not None:
                            value += ' (缓存值 ' + str(results[col-1].value) + ')'
                    elif col not in labels and isinstance(cell.value, str) and len(value) <= 60:
                        labels[col] = (n, value)
                    header = labels.get(col)
                    title = f'[{header[1]}]' if header and header[0] == 1 and n > 1 else ''
                    fields.append(f'{key}{n}{title}={value}')
                if fields:
                    line = f'{sheet.title} · 行 {n} | ' + ' | '.join(fields)
                    used += len(line)+1
                    if used > MAX_TEXT:
                        raise ValueError('Excel 提取文本过长。')
                    out.append(line)
    return '\n'.join(out)


def drawings(z):
    """Map worksheet drawing parts to sheet names, not drawing ordinals."""
    if 'xl/workbook.xml' not in z.NameToInfo:
        return {}
    def targets(path):
        parent, name = posixpath.split(path)
        rels = parent + '/_rels/' + name + '.rels'
        if rels not in z.NameToInfo:
            return {}
        return {el.get('Id'): posixpath.normpath(posixpath.join(parent, el.get('Target',''))).lstrip('/')
                for el in _xml(z, rels) if el.get('TargetMode','Internal') == 'Internal'}
    sheets = targets('xl/workbook.xml')
    out = {}
    for node in _xml(z,'xl/workbook.xml').iter():
        if _local(node.tag) != 'sheet':
            continue
        ident = next((v for k,v in node.attrib.items() if k.endswith('}id')), None)
        if ident in sheets:
            for path in targets(sheets[ident]).values():
                if path.startswith('xl/drawings/'):
                    out[path] = node.get('name', '')
    return out


def _ole(data):
    import olefile
    with olefile.OleFileIO(io.BytesIO(data)) as obj:
        if obj.exists('Package'):
            buf = obj.openstream('Package').read(MAX_ENTRY_BYTES+1)
            with _checked_archive(buf) as z:
                for prefix, ext in [('xl/', '.xlsx'),('word/', '.docx'),('ppt/', '.pptx')]:
                    if any(k.startswith(prefix) for k in z.namelist()):
                        return 'Package'+ext, buf
        if obj.exists('\x01Ole10Native'):
            buf = obj.openstream('\x01Ole10Native').read(MAX_ENTRY_BYTES+1)
            end = buf.index(b'\0',6)
            name = _decode(buf[6:end])
            pos = buf.index(b'\0',end+1)+9
            pos = buf.index(b'\0',pos)+1
            size, = struct.unpack_from('<I',buf,pos)
            payload = buf[pos+4:pos+4+size]
            if size <= MAX_ENTRY_BYTES and len(payload) == size:
                return name, payload
        if obj.exists('Workbook'):
            return '工作簿.xls',data
        if obj.exists('WordDocument'):
            return '文档.doc',data
        if obj.exists('PowerPoint Document'):
            return '演示.ppt',data
        raise ValueError('无法安全识别嵌入的 OLE 文件。')


def _direct(data, ext):
    if ext in OFFICE:
        with _checked_archive(data) as z:
            for path in z.namelist():
                if '/embeddings/' not in path.lower() or path.endswith('/'):
                    continue
                buf = _member(z,path)
                if buf.startswith(bytes.fromhex('d0cf11e0a1b11ae1')):
                    try:
                        item = _ole(buf)
                    except (ValueError, OSError, KeyError, struct.error):
                        item = (path,buf)
                    yield item
                else:
                    yield path,buf
    elif ext == '.pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        for item in reader.attachment_list:
            if item.size and int(item.size) > MAX_ENTRY_BYTES:
                raise ValueError('PDF 附件过大。')
            yield item.name, item.content


class AttachmentLimit(ValueError):
    pass


def attachments(data, ext, prefix='', depth=0, budget=None):
    if ext not in CONTAINERS:
        return
    if budget is None:
        budget = [MAX_FILES, MAX_ARCHIVE_BYTES]
    for i, (path, buf) in enumerate(_direct(data, ext), 1):
        budget[0] -= 1
        budget[1] -= len(buf)
        if depth >= MAX_DEPTH or min(budget) < 0 or len(buf) > MAX_ENTRY_BYTES:
            raise AttachmentLimit('附件超出层数、数量或总大小限制。')
        name = PurePosixPath(str(path).replace('\\','/')).name
        name = re.sub(r'[\x00-\x1f]', '_', name)[-160:]
        suffix = PurePosixPath(name).suffix.lower()
        label = f'{prefix}附件 {i} · {name}'
        yield label, suffix, buf
        try:
            yield from attachments(buf, suffix, label+' / ', depth+1, budget)
        except (AttachmentLimit, MemoryError):
            raise
        except Exception:
            # A broken child archive must not hide the next sibling.
            yield label + ' / 子附件读取失败', '.invalid', b''


def attachment_pages(data, ext):
    from kb_adapters import DOCUMENT_EXTENSIONS, parse_document
    used = 0
    for label, suffix, buf in attachments(data, ext):
        if suffix in IMAGES:
            continue
        if suffix not in DOCUMENT_EXTENSIONS:
            yield None, f'【{label}】未解析此附件，暂不支持该文件格式。'
            continue
        try:
            pages = parse_document('part'+suffix, buf, {'kind':'none'}, nested=True)
        except MemoryError:
            raise
        except Exception:
            yield None, f'【{label}】附件读取失败，原件已保留。'
            continue
        for page, text in pages:
            if text.strip():
                segment = f'【{label}】' + (f' 第 {page} 页' if page else '') + '\n' + text
                used += len(segment)
                if used > MAX_TEXT:
                    raise ValueError('附件提取文本过长。')
                yield page, segment


def render_pages(data, ext):
    """Render every page, including pages with native text. No Office automation."""
    from pathlib import Path
    import pypdfium2 as pdfium
    from kb_adapters import _office_convert
    if ext in {'.pptx', '.ppt'}:
        if ext == '.pptx':
            # Keep clickable URLs as text, but disable any external asset loads.
            from zipfile import ZipFile, ZIP_DEFLATED
            from xml.etree import ElementTree as ET
            cleaned = io.BytesIO()
            with _checked_archive(data) as z, ZipFile(cleaned, 'w', ZIP_DEFLATED) as dest:
                for name in z.namelist():
                    payload = _member(z, name)
                    if name.endswith('.rels'):
                        node = _xml(z, name)
                        external = [el for el in node if el.get('TargetMode','Internal') != 'Internal']
                        if external:
                            for el in external:
                                node.remove(el)
                            # Office readers may reject a prefixed root for .rels parts.
                            for element in node.iter():
                                element.tag = _local(element.tag)
                            node.set('xmlns','http://schemas.openxmlformats.org/package/2006/relationships')
                            payload = ET.tostring(node, encoding='utf-8', xml_declaration=True)
                    dest.writestr(name,payload)
            data = cleaned.getvalue()
        data = _office_convert(Path('slides'+ext), data)
    with pdfium.PdfDocument(data) as doc:
        if not 1 <= len(doc) <= MAX_PDF_PAGES:
            raise ValueError('整页索引只支持 1 到 300 页。')
        for i in range(len(doc)):
            page = doc[i]
            try:
                w,h = page.get_size()
                if min(w,h) <= 0:
                    raise ValueError('无效页面尺寸。')
                bmp = page.render(scale=min(3, 1920/max(w,h)))
                try:
                    out = io.BytesIO()
                    bmp.to_pil().convert('RGB').save(out, 'PNG', compress_level=2)
                    yield i+1, out.getvalue()
                finally:
                    bmp.close()
            finally:
                page.close()
