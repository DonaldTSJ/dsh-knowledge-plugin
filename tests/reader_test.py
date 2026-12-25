"""No real documents or model downloads. Office fixtures are data-only ZIPs."""
import base64
import hashlib
from io import BytesIO
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from library_store import LibraryStore
from kb_reader import TEXT_PAGE, CHUNKS_PER_PAGE, office_blocks
from chat_retrieval import referenced_chunks
from picture_index import write_scan, placement_version


def sample_word():
    from PIL import Image, ImageDraw
    img = Image.new('RGB',(700,115),'white')
    draw = ImageDraw.Draw(img)
    for i,label in enumerate(['01   INPUT','02   REVIEW','03   DONE']):
        left = 10+i*238
        draw.rounded_rectangle([left,18,left+185,95],12,fill='#e6f2ff',outline='#6385ae',width=2)
        draw.text((left+35,48),label,fill='#173750',font_size=18)
        if i<2:
            draw.line((left+185,56,left+238,56),fill='#6385ae',width=3)
            draw.polygon([(left+226,49),(left+238,56),(left+226,63)],fill='#6385ae')
    buffer = BytesIO()
    img.save(buffer,'PNG')
    doc = BytesIO()
    with ZipFile(doc,'w') as z:
        z.writestr('word/document.xml','''<w:document xmlns:w="word" xmlns:a="drawing" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
        <w:body>
        <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>演练手册 · 交接与复核</w:t></w:r></w:p>
        <w:p><w:r><w:t>每批资料由经办人与复核人分别记录。</w:t></w:r>
        <w:r><w:rPr><w:b/><w:color w:val="AC3348"/><w:highlight w:val="yellow"/></w:rPr><w:t>仅供演练</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/><w:shd w:fill="EAF1FB"/></w:tcPr><w:p><w:r><w:t>资料交接清单</w:t></w:r></w:p></w:tc></w:tr>
        <w:tr><w:tc><w:p><w:r><w:t>第一步</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>核对编号 DP-734</w:t></w:r></w:p></w:tc></w:tr>
        <w:tr><w:tc><w:p><w:r><w:t>第二步</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>登记复核结果</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>处理流程</w:t></w:r></w:p>
        <w:p><w:r><a:blip r:embed="rId1"/><a:blip r:embed="rId2"/></w:r></w:p>
        <w:p><w:hyperlink r:id="rId3"><w:r><w:t>完成后归档。</w:t></w:r></w:hyperlink></w:p>
        </w:body></w:document>''')
        z.writestr('word/_rels/document.xml.rels','''<Relationships>
          <Relationship Type="office/image" Id="rId1" Target="media/chart.png" />
          <Relationship Type="office/image" Id="rId2" TargetMode="External" Target="https://example.invalid/tracking" />
          <Relationship Type="office/hyperlink" Id="rId3" TargetMode="External" Target="javascript:alert(1)" />
        </Relationships>''')
        z.writestr('word/media/chart.png',buffer.getvalue())
    return doc.getvalue()


class ReaderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        self.store = LibraryStore(db,self.root,Path(':memory:'),self.root/'unused')
        self.store.model.get_tokenizer = lambda: None
        self.store.initialize()
        self.rpc('library_update',settings={'embedding':{'kind':'none'},'chunkSize':16,'chunkOverlap':1})

    def rpc(self,action,**params):
        return self.store.dispatch({'action':action,'libraryId':'default',**params})

    def add(self,name,data):
        (self.root/name).write_bytes(data)
        return self.rpc('import',path=name)['source']

    def test_word_reader_preserves_styles_table_drawing_no_external_content(self):
        source = self.add('演练.docx',sample_word())
        view = self.rpc('source_view',sourceId=source['id'])
        body = view['blocks']
        self.assertEqual(body[0]['level'],1)
        self.assertEqual(body[1]['runs'][-1],{'b':True,'color':'#AC3348','background':'#fff392','text':'仅供演练'})
        self.assertEqual(body[2]['rows'][0][0]['span'],2)
        self.assertEqual(body[4]['runs'],[{'image':'word/media/chart.png'}])
        self.assertNotIn('href',body[5]['runs'][0])
        args = dict(sourceId=source['id'],version=source['version'],member='word/media/chart.png')
        image = self.rpc('source_image',**args)
        self.assertTrue(base64.b64decode(image['data']).startswith(b'\xff\xd8'))
        for change in [dict(version='old'),dict(libraryId='other'),dict(member='word/document.xml'),
                       dict(member='word/media/../../secrets')]:
            with self.assertRaises(ValueError):
                self.rpc('source_image',**{**args,**change})

    def test_pdf_raster_and_sheets(self):
        from PIL import Image
        from openpyxl import Workbook
        pdf = BytesIO()
        Image.new('RGB',(80,90),'green').save(pdf,'PDF',save_all=True,append_images=[Image.new('RGB',(90,90),'red')])
        row = self.add('说明.pdf',pdf.getvalue())
        self.assertEqual(self.rpc('source_view',sourceId=row['id'])['pages'],2)
        self.assertEqual(base64.b64decode(self.rpc('source_download',sourceId=row['id'],version=row['version'])['data']),pdf.getvalue())
        with self.assertRaisesRegex(ValueError,'原件已更新'):
            self.rpc('source_download',sourceId=row['id'],version='obsolete')
        self.assertTrue(self.rpc('source_image',sourceId=row['id'],page=2,version=row['version'])['data'])
        book = Workbook()
        book.active.append(['列标题','计算'])
        book.active.append([23,'=A2+5'])
        raw = BytesIO()
        book.save(raw)
        body = list(office_blocks(raw.getvalue(),'.xlsx'))
        self.assertEqual(body[1]['rows'][1][1]['body'][0]['runs'][0]['text'],'=A2+5')
        csv = list(office_blocks(b'name,value\nsample,zero','.csv'))
        self.assertEqual(len(csv[0]['rows']),2)

    def test_chunk_32_legacy_snapshot_reindexed_removed(self):
        source = self.add('手册.md',''.join('条目%d。请核对标记。\n'%i for i in range(120)).encode())
        sid = source['id']
        chunk = self.rpc('source_get',sourceId=sid)['chunks'][31]
        args = dict(sourceId=sid,locate=True,hit={**chunk,'version':source['version']})
        result = self.rpc('source_view',**args)
        self.assertEqual((result['tab'],result['page'],result['anchor']['chunk']),('chunks',1+31//CHUNKS_PER_PAGE,32))
        self.assertEqual(result['chunks'][-1]['text'],chunk['text'])
        self.assertTrue(self.rpc('source_view',sourceId=sid,hit=chunk)['anchor']['legacy'])
        self.assertTrue(self.rpc('source_view',sourceId=sid,hit={**chunk,'text':'假引用'})['anchor']['stale'])
        self.rpc('source_reindex',sourceId=sid)
        self.assertEqual(self.rpc('source_view',**args),{'anchor':{'stale':True}})
        self.rpc('source_delete',sourceId=sid)
        self.assertEqual(self.rpc('source_view',**args),{'anchor':{'stale':True}})

    def test_rescan_different_picture_same_ordinal_prevents_replay_and_preview(self):
        from PIL import Image
        row = self.add('素材.docx',sample_word())
        sid = row['id']
        def scan(ink):
            buffer = BytesIO()
            Image.new('RGB',(128,88),ink).save(buffer,'PNG')
            data = buffer.getvalue()
            digest = hashlib.sha256(data).hexdigest()
            with self.store.db:
                write_scan(self.store.db,sid,'wemm',(0,[(1,'@rendered','图一',digest,128,88,b'fake')],[],[(1,data)]))
            return placement_version('default',sid,1,digest,'图一')
        first = scan('blue')
        pin = {'picture':1,'sourceId':sid,'libraryId':'default','pictureVersion':first,'version':row['version'],
               'ref':'K1','text':'第一张图'}
        args = dict(sourceId=sid,hit=pin,locate=True)
        self.assertEqual(self.rpc('source_view',**args)['anchor']['picture'],1)
        self.assertTrue(self.rpc('picture_preview',sourceId=sid,picture=1,pictureVersion=first)['data'])
        lib = [self.store.library('default')]
        self.assertEqual(len(list(referenced_chunks(self.store.db,lib,[pin]))),1)
        self.assertNotEqual(first,scan('red'))
        self.assertTrue(self.rpc('source_view',**args)['anchor']['stale'])
        self.assertFalse(list(referenced_chunks(self.store.db,lib,[pin])))
        with self.assertRaisesRegex(ValueError,'图片版本'):
            self.rpc('picture_preview',sourceId=sid,picture=1,pictureVersion=first)

    def test_read_span_across_page_and_unicode(self):
        row = self.add('跨页.txt',('🦉'*(TEXT_PAGE-3)+'ABC澳门交接XYZ最后一行').encode())
        sid = row['id']
        hit = {'offset':TEXT_PAGE-3,'text':'ABC澳门交接XYZ','version':row['version']}
        first = self.rpc('source_view',sourceId=sid,locate=True,hit=hit)
        second = self.rpc('source_view',sourceId=sid,tab='text',page=2,hit=hit)
        self.assertTrue(first['text'].endswith(hit['text']))
        self.assertEqual(second['text'],'最后一行')
        pins = list(referenced_chunks(self.store.db,[self.store.library('default')],
                   [{**hit,'sourceId':sid,'ref':'K3','libraryId':'default'}]))
        self.assertEqual(pins[0]['text'],hit['text'])
        self.assertTrue(self.rpc('source_view',sourceId=sid,hit={**hit,'offset':1})['anchor']['stale'])


if __name__=='__main__':
    unittest.main()
