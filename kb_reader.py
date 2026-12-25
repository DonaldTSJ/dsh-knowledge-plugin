"""Offline, data-only previews and versioned evidence resolution for the desktop reader."""
import base64
from contextlib import closing
import csv
import io
import json
from pathlib import PurePosixPath
import re

from kb_adapters import _checked_archive, _member, _xml, _local, _decode
from kb_privacy import redact_callbacks
from picture_index import _relationships, rgb_image, RASTERS, REL, placement_version
from source_ops import version


CHUNKS_PER_PAGE = 16
TEXT_PAGE = 80000
HIGHLIGHTS = {'yellow':'#fff392', 'green':'#adf1aa', 'cyan':'#a3f5fc', 'magenta':'#ffbdea',
              'red':'#ff8386', 'blue':'#b9cfff', 'lightGray':'#e1e3e6', 'darkYellow':'#eed677'}


def attr(node, key='val'):
    return next((v for k,v in node.attrib.items() if _local(k)==key), '') if node is not None else ''


def child(node, tag):
    return next((n for n in node if _local(n.tag)==tag),None) if node is not None else None


def color(value):
    return '#'+value if re.fullmatch('[a-fA-F0-9]{6}',value) else None


def properties(node):
    props = {}
    if node is None:
        return props
    for key in ('b','i','u','strike'):
        if (style := child(node,key)) is not None and attr(style) not in ('false','none','0'):
            props[key] = True
    ink = color(attr(child(node,'color')))
    shade = HIGHLIGHTS.get(attr(child(node,'highlight'))) or color(attr(child(node,'shd'),'fill'))
    if ink:
        props['color'] = ink
    if shade:
        props['background'] = shade
    size = attr(child(node,'sz'))
    if re.fullmatch('[0-9]{1,3}',size) and 12 <= int(size) <= 96:
        props['size'] = int(size)/2
    return props


def paragraph(element, targets, links, styles):
    fmt = child(element,'pPr')
    style = attr(child(fmt,'pStyle'))
    heading = re.search(r'(?:heading|标题)\s*([1-6])$', styles.get(style,style), re.I)
    level = int(heading[1]) if heading else 1 if style in ('Title','标题') else 0
    align = attr(child(fmt,'jc'))
    row = {'type':'p','runs':[]}
    if level:
        row['level'] = level
    if align in ('center','right','both'):
        row['align'] = 'justify' if align=='both' else align
    if child(fmt,'numPr') is not None:
        row['list'] = True

    def scan(element, props, depth):
        if depth>45:
            raise ValueError('段落嵌套过深。')
        for item in element:
            tag = _local(item.tag)
            if tag in ('rPr','pPr','del','moveFrom','instrText','fallback','Fallback'):
                continue
            if tag in ('blip','imagedata'):
                member = targets.get(item.get(REL+'embed') or item.get(REL+'id'))
                if member:
                    row['runs'].append({'image':member})
            elif tag in ('t','tab','br','cr'):
                text = item.text or '' if tag=='t' else '\t' if tag=='tab' else '\n'
                if text:
                    row['runs'].append({'text':text,**props})
            elif tag=='r':
                scan(item,{**props,**properties(child(item,'rPr'))},depth+1)
            elif tag=='hyperlink':
                link = links.get(item.get(REL+'id'))
                scan(item,{**props,'href':link} if link else props,depth+1)
            else:
                scan(item,props,depth+1)
    scan(element,{},0)
    return row


def word_blocks(archive):
    part = 'word/document.xml'
    root = _xml(archive,part)
    targets = _relationships(archive,part)
    styles, links = {}, {}
    if 'word/styles.xml' in archive.NameToInfo:
        styles = {attr(s,'styleId'):attr(child(s,'name')) for s in _xml(archive,'word/styles.xml')
                  if _local(s.tag)=='style'}
    if 'word/_rels/document.xml.rels' in archive.NameToInfo:
        links = {r.get('Id'):r.get('Target') for r in _xml(archive,'word/_rels/document.xml.rels')
                 if r.get('Type','').endswith('/hyperlink') and
                 re.fullmatch(r'https?://[^\s<>]{1,2048}',r.get('Target',''),re.I)}

    def walk(element, depth=0):
        if depth>12:
            raise ValueError('嵌套表格过深。')
        for block in element:
            tag = _local(block.tag)
            if tag=='p':
                p = paragraph(block,targets,links,styles)
                if p['runs']:
                    yield p
            elif tag in ('sdt','sdtContent','customXml','ins'):
                yield from walk(block,depth+1)
            elif tag=='tbl':
                rows, above = [], {}
                for tr in (node for node in block if _local(node.tag)=='tr'):
                    cells, column, current = [], 0, {}
                    for tc in (node for node in tr if _local(node.tag)=='tc'):
                        fmt = child(tc,'tcPr')
                        width = attr(child(fmt,'gridSpan'))
                        span = min(int(width),128) if re.fullmatch('[1-9][0-9]{0,2}',width) else 1
                        merge = child(fmt,'vMerge')
                        if merge is not None and attr(merge)!='restart' and column in above:
                            above[column]['down'] = above[column].get('down',1)+1
                            current[column] = above[column]
                        else:
                            cell = {'body':list(walk(tc,depth+1))}
                            if shade := color(attr(child(fmt,'shd'),'fill')):
                                cell['shade'] = shade
                            if span>1:
                                cell['span'] = span
                            if merge is not None:
                                current[column] = cell
                            cells.append(cell)
                        column += span
                    above = current
                    rows.append(cells)
                    if len(rows)>=60 and not above:
                        yield {'type':'table','rows':rows}
                        rows = []
                if rows:
                    yield {'type':'table','rows':rows}
    body = child(root,'body')
    yield from walk(body if body is not None else root)


def text_block(text, level=0):
    return {'type':'p','runs':[{'text':text}],'level':level}


def grid(rows):
    pending = []
    for n,row in enumerate(rows,1):
        if n>200000 or len(row)>256:
            raise ValueError('表格超出预览范围。')
        pending.append([{'body':[text_block(str(v))] if v is not None else []} for v in row])
        if len(pending)==60:
            yield {'type':'table','rows':pending}
            pending = []
    if pending:
        yield {'type':'table','rows':pending}


def office_blocks(data, ext):
    if ext=='.csv':
        text = _decode(data)
        try:
            dialect = csv.Sniffer().sniff(text[:4096],delimiters=',;\t|')
        except csv.Error:
            dialect = csv.excel
        yield from grid(csv.reader(io.StringIO(text,newline=''),dialect))
        return
    with _checked_archive(data) as archive:
        if ext=='.docx':
            yield from word_blocks(archive)
        elif ext=='.pptx':
            parts = [n for n in archive.NameToInfo if re.fullmatch(r'ppt/slides/slide\d+\.xml',n)]
            for number,part in enumerate(sorted(parts,key=lambda n:int(re.search(r'\d+',n)[0])),1):
                yield text_block(f'幻灯片 {number}',2)
                rels = _relationships(archive,part)
                for item in _xml(archive,part).iter():
                    tag = _local(item.tag)
                    if tag=='p':
                        yield paragraph(item,{}, {}, {})
                    elif tag=='blip' and item.get(REL+'embed') in rels:
                        yield {'type':'p','runs':[{'image':rels[item.get(REL+'embed')]}]}
        elif ext=='.xlsx':
            from openpyxl import load_workbook
            from kb_adapters import MAX_ENTRY_BYTES
            if any(m.file_size>MAX_ENTRY_BYTES for m in archive.infolist() if m.filename.endswith('.xml')):
                raise ValueError('工作簿组件过大。')
            with closing(load_workbook(io.BytesIO(data),read_only=True,keep_links=False)) as book:
                for sheet in book:
                    yield text_block('工作表 '+sheet.title,2)
                    sheet.reset_dimensions()
                    yield from grid(sheet.values)


def block_page(data, ext, page):
    # Limit both per-response size and DOM nodes, including near-empty spreadsheet cells.
    result = []
    size, start, index = 0, 1, 0
    for block in office_blocks(data,ext):
        weight = len(json.dumps(block,ensure_ascii=False))
        if weight>1_000_000:
            raise ValueError('此表格过大，请使用解析正文或下载原件。')
        if index and (index>=500 or size+weight>300_000):
            start += 1
            size = index = 0
        if start==page:
            result.append(block)
        elif start>page:
            return {'blocks':result,'more':True}
        size += weight
        index += 1
    if not result:
        raise ValueError('没有可预览的正文。')
    return {'blocks':result,'more':False}


def original(db, row):
    blob = db.execute('SELECT content FROM blobs WHERE digest=?',(row['digest'],)).fetchone()
    if not blob:
        raise ValueError('未保留该资料原件。')
    return blob[0]


def image(store, request):
    from library_store import integer_input, text_input
    lib = text_input(request.get('libraryId'),'知识库',128)
    row = store.source(text_input(request.get('sourceId'),'资料',128),lib)
    if row['kind']!='file' or request.get('version')!=version(row):
        raise ValueError('原件已更新，请重新打开。')
    ext = PurePosixPath(row['name']).suffix.lower()
    data = original(store.db,row)
    if ext=='.pdf':
        import pypdfium2 as pdf
        with closing(pdf.PdfDocument(data)) as document:
            index = integer_input(request.get('page',1),'页码',1,len(document))-1
            with closing(document[index]) as page:
                width,height = page.get_size()
                scale = min(2.4,2600/max(1,width,height))
                if min(width,height)<=0 or scale<=0:
                    raise ValueError('PDF 页面尺寸无效。')
                with closing(page.render(scale=scale)) as bitmap:
                    raster = bitmap.to_pil().convert('RGB')
    elif ext in ('.docx','.pptx'):
        member = text_input(request.get('member'),'文档内图片',600)
        prefix = 'word' if ext=='.docx' else 'ppt'
        if not re.fullmatch(prefix+r'/media/[^/\\:]+',member):
            raise ValueError('无效的文档图片。')
        with _checked_archive(data) as archive:
            raster = rgb_image(_member(archive,member))
    elif ext in RASTERS:
        raster = rgb_image(data)
    else:
        raise ValueError('此资料不支持图片预览。')
    raster.thumbnail((3000,3000))
    output = io.BytesIO()
    raster.save(output,'JPEG',quality=91)
    return {'data':base64.b64encode(output.getvalue()).decode('ascii')}


def resolve_hit(db, row, hit):
    """Prove the saved passage against this generation or keep only the old excerpt."""
    if not hit:
        return None
    if (row['status']!='completed' or hit.get('version') and hit['version']!=version(row)
            or hit.get('sourceId',row['id'])!=row['id'] or hit.get('libraryId',row['library_id'])!=row['library_id']):
        return {'stale':True}
    current = {'legacy':not hit.get('version')}
    if hit.get('picture'):
        picture = db.execute('SELECT digest,location FROM pictures WHERE source_id=? AND ordinal=?',
                             (row['id'],hit['picture'])).fetchone()
        if (not current['legacy'] and picture and hit.get('pictureVersion')==
                placement_version(row['library_id'],row['id'],hit['picture'],*picture)):
            return {**current,'picture':hit['picture']}
        return {'stale':True}
    text = hit.get('text')
    if not isinstance(text,str) or not text or len(text)>50000:
        return {'stale':True}
    offset = hit.get('offset')
    if type(offset) is int and offset>=0:
        if redact_callbacks(row['preview'])[offset:offset+len(text)]==text:
            return {**current,'offset':offset,'length':len(text),'chunk':hit.get('chunk')}
        return {'stale':True}
    chunk = hit.get('chunk')
    if type(chunk) is int and chunk>0:
        item = db.execute('SELECT text FROM chunks WHERE source_id=? AND number=?',(row['id'],chunk)).fetchone()
        if item:
            raw, filtered = item[0], redact_callbacks(item[0])
            start = hit.get('textOffset')
            if start is None:
                start = filtered.find(text)
                if start < 0:
                    start = raw.find(text)
            if type(start) is int and start>=0 and text in (raw[start:start+len(text)],filtered[start:start+len(text)]):
                return {**current,'chunk':chunk,'textOffset':start,'length':len(text)}
    return {'stale':True}


def paged_text(text, page, anchor):
    total = max(1,(len(text)+TEXT_PAGE-1)//TEXT_PAGE)
    page = min(page,total)
    start, stop = (page-1)*TEXT_PAGE, page*TEXT_PAGE
    # Do not split a citation at a page boundary.
    if anchor and 'offset' in anchor:
        left,right = anchor['offset'],anchor['offset']+anchor['length']
        if left<stop<right:
            stop = right
        if left<start<right:
            start = right
    return {'page':page,'pages':total,'text':text[start:stop],'start':start}


def view(store, request):
    from library_store import source_output, text_input, integer_input
    db = store.db
    lib = text_input(request.get('libraryId'),'知识库',128)
    sid = text_input(request.get('sourceId'),'资料',128)
    tab = request.get('tab','preview')
    page = integer_input(request.get('page',1),'页码',1,100000)
    hit = request.get('hit')
    if hit is not None and not isinstance(hit,dict):
        raise ValueError('引用参数无效。')
    with db:
        db.execute('BEGIN')
        if not db.execute('SELECT 1 FROM sources WHERE id=? AND library_id=?',(sid,lib)).fetchone():
            if hit:
                return {'anchor':{'stale':True}}
            raise ValueError('资料已移除或不在当前知识库中。')
        row = store.source(sid,lib)
        source = source_output(row)
        anchor = resolve_hit(db,row,hit)
        if anchor and anchor.get('stale'):
            return {'anchor':anchor}
        if request.get('version') and source['version']!=request['version']:
            raise ValueError('资料已更新，请关闭后重新打开。')
        pictures = []
        if row['status']=='completed':
            for r in db.execute('''SELECT ordinal AS picture,location,width,height,digest FROM pictures
                    WHERE source_id=? ORDER BY ordinal''',(sid,)):
                item = dict(r)
                item['pictureVersion'] = placement_version(lib,sid,r['picture'],item.pop('digest'),r['location'])
                pictures.append(item)
        if anchor and request.get('locate'):
            if anchor.get('picture'):
                tab = 'pictures'
            elif 'offset' in anchor:
                page,tab = 1+anchor['offset']//TEXT_PAGE,'text'
            else:
                page,tab = 1+(anchor['chunk']-1)//CHUNKS_PER_PAGE,'chunks'
        result = {'source':source,'tab':tab,'anchor':anchor,'pictures':pictures,'page':page}
        if tab=='chunks':
            pages = max(1,(row['chunk_count']+CHUNKS_PER_PAGE-1)//CHUNKS_PER_PAGE)
            page = min(pages,page)
            chunks = [dict(r) for r in db.execute('''SELECT number AS chunk,page,text FROM chunks
                WHERE source_id=? ORDER BY number LIMIT ? OFFSET ?''',(sid,CHUNKS_PER_PAGE,(page-1)*CHUNKS_PER_PAGE))]
            return {**result,'chunks':chunks,'page':page,'pages':pages}
        if tab=='pictures':
            return result
        if tab not in ('text','preview'):
            raise ValueError('请选择有效的阅读视图。')
        ext = PurePosixPath(row['name']).suffix.lower() if row['kind']=='file' else ''
        if tab=='preview' and row['digest']:
            try:
                if ext in ('.docx','.pptx','.xlsx','.csv'):
                    return {**result,'format':'blocks',**block_page(original(db,row),ext,page)}
                if ext in RASTERS:
                    return {**result,'format':'image'}
                if ext=='.pdf':
                    import pypdfium2 as pdf
                    with closing(pdf.PdfDocument(original(db,row))) as document:
                        return {**result,'format':'image','pages':len(document),'page':min(page,len(document))}
                if ext in ('.md','.txt'):
                    return {**result,'format':'plain' if ext=='.txt' else 'markdown',
                            **paged_text(_decode(original(db,row)),page,None)}
            except Exception:
                result['notice'] = '原件版式预览失败，已切换到解析正文。可下载原件核对。'
        if tab=='preview' and 'notice' not in result and row['kind']!='note':
            result['notice'] = '当前显示提取的正文，原始排版请下载原件查看。' if row['digest'] else '当前仅保留了解析正文。'
        return {**result,'format':'markdown',**paged_text(row['preview'],page,anchor if tab=='text' else None)}
