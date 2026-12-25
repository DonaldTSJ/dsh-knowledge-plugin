import base64
import gzip
import io
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb_adapters import parse_document, _word
from materials import base_tables, attachments
import picture_index as pictures


def archive(parts):
    buf = io.BytesIO()
    with ZipFile(buf, 'w') as z:
        for name, value in parts.items():
            z.writestr(name, value)
    return buf.getvalue()


def snapshot():
    fields = {'title': {'name': '项目', 'isPrimary': True},
              'state': {'name': '阶段', 'property': {'options':[{'id':'aa','name':'待核验'}]}}}
    data = {'table': {'meta': {'name':'园区设备'}, 'fieldMap':fields},
            'recordMap': {'rec123': {'title':{'value':[{'text':'蓝色道闸'}]}, 'state':{'value':'aa'}}}}
    raw = json.dumps([{'schema':{'data':data}}]).encode()
    return json.dumps({'gzipSnapshot':base64.b64encode(gzip.compress(raw)).decode()}).encode()


def book():
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image
    from PIL import Image as Raster
    stream = io.BytesIO()
    photo = io.BytesIO()
    Raster.new('RGB',(100,80),'blue').save(photo,format='PNG')
    wb = Workbook()
    sheet = wb.active
    sheet.title = '设备明细'
    sheet.append(['编号','数量','合计'])
    sheet.append(['测试门禁',3,'=B2*2'])
    sheet.add_image(Image(photo),'F12')
    wb.save(stream)
    wb.close()
    return stream.getvalue()


def pdf():
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject
    w = PdfWriter()
    page = w.add_blank_page(220,120)
    stream = DecodedStreamObject()
    stream.set_data(b'0 0 1 rg 22 22 144 60 re f')
    page[NameObject('/Contents')] = w._add_object(stream)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def word(items):
    return archive({'word/document.xml':'<document><body><p><t>车库手册</t></p></body></document>',
                    **{'word/embeddings/'+k:v for k,v in items.items()}})


class MaterialsTest(unittest.TestCase):
    def test_dtd(self):
        self.assertIn('<!DOCTYPE',_word(archive({'word/document.xml':
            '<document><p><t><![CDATA[<!DOCTYPE html>]]></t></p></document>'})))
        for encoding in ('utf8','utf-16'):
            with self.assertRaises(ValueError):
                _word(archive({'word/document.xml':
                    '<!DOCTYPE a [<!ENTITY x "bad">]><a>&x;</a>'.encode(encoding)}))

    def test_base(self):
        text = base_tables(snapshot())
        for v in ['项目=蓝色道闸','阶段=待核验','园区设备','rec123']:
            self.assertIn(v,text)
        with self.assertRaises(ValueError):
            base_tables(b'{"gzipSnapshot":"!"}')

    def test_nested(self):
        nested = word({'工作表.xlsx':book(), '记录.csv':'编号,位置\nA7,"一楼,二号"',
                       '内层.docx':word({'地图.pdf':pdf()})})
        pages = parse_document('a.docx',nested)
        text = '\n'.join(t for _,t in pages)
        for v in ('车库手册','测试门禁','B2[数量]=3','公式 =B2*2','位置=一楼,二号','工作表.xlsx'):
            self.assertIn(v,text)
        refs,_,skipped = pictures.extract(nested,'.docx')
        self.assertEqual(skipped,0)
        self.assertEqual(len(refs),2)
        self.assertIn('设备明细 · F12',refs[0][2])
        self.assertIn('地图.pdf',refs[1][2])
        self.assertIn('第 1 页',refs[1][2])
        with self.assertRaises(ValueError):
            list(attachments(word({'x.docx':word({'y.docx':nested})}),'.docx'))

    def test_pdf_render_cache(self):
        import numpy as np
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""PRAGMA foreign_keys=ON;
            CREATE TABLE sources(id TEXT PRIMARY KEY, library_id TEXT, status TEXT, digest TEXT);
            CREATE TABLE blobs(digest TEXT PRIMARY KEY, content BLOB);
            INSERT INTO sources VALUES('s','k','completed','d');""" + pictures.SCHEMA)
        data = pdf()
        db.execute('INSERT INTO blobs VALUES(?,?)',('d',data))
        model = Mock()
        model.runtime.return_value.encode_images.return_value = [np.ones(1024, dtype='f')]
        with patch('picture_index.recognize',return_value='[]'):
            batch = pictures.picture_batch(db,model,'m',data,'.pdf')
        pictures.write_scan(db,'s','m',batch)
        self.assertTrue(pictures.preview(db,'k','s',1,original=True)['data'])
        with self.assertRaises(ValueError):
            pictures.preview(db,'another','s',1)
        db.execute("DELETE FROM sources")
        self.assertEqual(db.execute('SELECT count(*) FROM picture_rasters').fetchone()[0],0)

    def test_broken_child_and_continuation(self):
        from search import chunk_pages
        from library_store import DEFAULT_SETTINGS
        data = word({'损坏.xlsx':b'bad','位置.csv':'设备,描述\n' + '三角灯,北区门禁设备\n'*40})
        pages = parse_document('root.docx',data)
        self.assertIn('车库手册',pages[0][1])
        self.assertIn('读取失败',pages[1][1])
        self.assertIn('北区门禁',pages[-1][1])
        self.assertEqual(pictures.extract(data,'.docx')[2],1)
        model = Mock()
        model.get_tokenizer.side_effect = ImportError()
        chunks = chunk_pages([pages[-1]],{**DEFAULT_SETTINGS,'chunkSize':100,'chunkOverlap':10},model)
        self.assertGreater(len(chunks),2)
        self.assertTrue(all('位置.csv' in chunk for _,chunk in chunks))

    def test_old_scan_and_batch_resume(self):
        import local_indexes
        import numpy as np
        from library_store import SCHEMA
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('PRAGMA foreign_keys=ON;' + SCHEMA + pictures.SCHEMA)
        db.execute("INSERT INTO libraries VALUES('k','example',NULL,0,'{}')")
        db.execute("INSERT INTO blobs VALUES('d',X'01')")
        db.execute("""INSERT INTO sources(id,library_id,name,path,kind,digest,status,updated,position)
            VALUES ('s','k','temp.pdf','temp.pdf','file','d','completed',0,0)""")
        db.execute("INSERT INTO image_scans VALUES('s','m',0)")
        self.assertFalse(local_indexes.image_gaps(db,'k','m')[0][-1])
        model = Mock()
        encode = model.runtime.return_value.encode_images
        encode.side_effect = lambda data:[np.ones(1024,dtype='f') for _ in data]
        refs = [(i+1,'@rendered',str(i),str(i),80,80) for i in range(6)]
        with patch('picture_index.extract',return_value=(refs,{str(i):b'img' for i in range(6)},0)):
            args = (db,model,'m',b'data','.pdf')
            self.assertIsNone(pictures.picture_batch(*args,source_id='s',deadline=1))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM picture_pending').fetchone()[0],4)
            batch = pictures.picture_batch(*args,source_id='s',ocr_seconds=0)
            pictures.write_scan(db,'s','m',batch)
        self.assertEqual([len(call.args[0]) for call in encode.call_args_list],[4,2])
        self.assertTrue(local_indexes.image_gaps(db,'k','m')[0][-1])
        self.assertEqual(db.execute('SELECT COUNT(*) FROM picture_pending').fetchone()[0],0)
