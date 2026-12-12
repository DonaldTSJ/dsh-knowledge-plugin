"""Fast regressions for board text matching, duplicate placements and read boundaries."""
from io import BytesIO
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from picture_index import SCHEMA, image_hits, picture_batch, write_scan
from picture_ocr import spans


class PictureTextTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
          PRAGMA foreign_keys=ON;
          CREATE TABLE sources(id TEXT PRIMARY KEY,library_id TEXT,status TEXT,path TEXT,position INTEGER);
        """ + SCHEMA)
        self.vector = np.eye(1, 1024, dtype='<f4')[0]

    def add(self, sid, score, words=(), caption='', name='', library='one', pixels=None):
        from picture_text import make_record

        data = self.vector.copy()
        data[0] = score
        self.db.execute('INSERT INTO sources VALUES (?,?,?,?,?)',
                        (sid, library, 'completed', name or sid + '.docx', self.db.total_changes))
        row = (1, 'word/media/1.png', '段落 1', pixels or sid, 1200, 800, data.tobytes())
        import json
        text = make_record(caption, json.dumps([[w, 3, 5, 200, 100] for w in words]))
        write_scan(self.db, sid, 'm', (0, [row], [(1, *text)]))

    def search(self, q=None):
        return image_hits(self.db, {'id': 'one'}, 'm', self.vector, 10, query=q, with_locations=True)

    def test_exact_id_and_bounded_ocr_variants(self):
        self.add('screen', .97, ['Plan10', 'Plan11', 'exPlan1', 'Plan1B'])
        self.add('word', .96, ['Planl', 'analogy'])
        self.add('chart', .3, ['Planl：分支', 'Plan2：下单', 'Plan3'], '2.1 主流程图')
        self.add('plain', .65, ['Plan1'])
        self.add('private', .99, ['Plan1'], library='two')
        for q in ['plan1', 'ＰＬＡＮ１', 'Plan 1', 'plan-1', '请找 Plan_1 的流程图']:
            hits = self.search(q)
            self.assertEqual([h['sourceId'] for h in hits], ['chart', 'plain', 'screen', 'word'])
            self.assertEqual(hits[0]['match']['kind'], 'ocrVariant')
            self.assertEqual(hits[0]['match']['box'], [3, 5, 200, 100])
            self.assertEqual(hits[1]['match']['kind'], 'ocr')
            self.assertNotIn('match', hits[2])
            self.assertNotIn('match', hits[3])
            self.assertAlmostEqual(hits[0]['score'], .3)
        self.assertEqual(self.search()[0]['sourceId'], 'screen')
        self.assertEqual(self.search('一个蓝色的弹窗，右下角带有白色的保存按钮'), self.search())
        self.assertEqual(self.search('plan10')[0]['sourceId'], 'screen')
        self.assertNotIn('match', self.search('plan10')[-1])

    def test_caption_selects_the_right_placement_and_cascades(self):
        self.add('other', .94)
        self.add('first', .33, ['分支'], '关系图', pixels='same')
        self.add('second', .33, ['分支'], '订单状态流转图', pixels='same')
        self.add('private', .33, ['分支'], '订单状态流转图', library='two', pixels='same')
        best, _ = self.search('订单状态流转图')
        self.assertEqual(best['sourceId'], 'second')
        self.assertEqual(best['match']['kind'], 'caption')
        self.assertNotIn('box', best['match'])
        self.assertEqual(best['occurrences'], 2)
        self.assertEqual([x['sourceId'] for x in best['otherLocations']], ['first'])
        self.db.execute("DELETE FROM sources WHERE id='second'")
        self.assertFalse(self.db.execute("SELECT 1 FROM picture_text WHERE source_id='second'").fetchone())
        self.assertFalse(any('match' in h for h in self.search('订单状态流转图')))

    def test_unsupported_ocr_retains_visual_search(self):
        from unittest.mock import Mock
        source = BytesIO()
        Image.new('RGB', (92, 48), 'red').save(source, 'PNG')
        self.db.execute("INSERT INTO sources VALUES ('x','one','completed','示例画板.png',1)")
        model = Mock()
        model.runtime.return_value.encode_images.return_value = [self.vector]
        with patch('picture_ocr.read_lines', side_effect=ImportError()):
            batch = picture_batch(self.db, model, 'm', source.getvalue(), '.png')
        write_scan(self.db, 'x', 'm', batch)
        self.assertEqual(self.search('示例画板')[0]['match']['kind'], 'filename')
        self.assertEqual(len(self.search()), 1)

    def test_mind_map_root_and_quoted_node(self):
        self.add('dashboard', .88, ['雾松园区', '开启道路巡检'])
        self.add('map', .22, ['雾松园区', '开启道路巡检'], '巡检思维导图')
        for q in ('雾松园区 思维导图', '请帮我找出“开启道路巡检”这条分支的脑图', '雾松园区的脑图'):
            self.assertEqual(self.search(q)[0]['sourceId'], 'map')
            self.assertEqual(self.search(q)[0]['match']['kind'], 'ocr')

    def test_docx_mermaid_caption_stays_local_to_the_immediately_following_picture(self):
        from zipfile import ZipFile
        from picture_index import _references
        xml = """<w:document xmlns:w="urn:word" xmlns:a="urn:drawing"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>
          <w:p><w:t>三、雾松园区巡检思维导图</w:t></w:p>
          <w:tbl><w:tr><w:tc><w:p><w:t>Plain Text</w:t><w:br/><w:t>mindmap</w:t>
          <w:br/><w:t>root((雾松园区))</w:t></w:p></w:tc></w:tr></w:tbl>
          <w:p><a:blip r:embed="fig"/></w:p>
          <w:p><a:blip r:embed="fig"/></w:p>
          </w:body></w:document>"""
        with ZipFile(BytesIO(), 'w') as z:
            z.writestr('word/document.xml', xml)
            z.writestr('word/_rels/document.xml.rels', """<Relationships>
            <Relationship Id="fig" Type="a/image" Target="media/chart.png"/></Relationships>""")
            z.writestr('word/media/chart.png', b'not decoded during caption extraction')
            first, second = _references(z, '.docx')
        self.assertEqual(first[2], '三、雾松园区巡检思维导图')
        self.assertEqual(second[2], '')

    def test_board_follow_up_inherits_only_missing_subject(self):
        from chat_retrieval import conversation_anchor

        self.assertEqual(conversation_anchor('帮我找出完整的画板流程图', ['Plan1']), 'Plan1')
        self.assertEqual(conversation_anchor('看看它的思维导图', ['巡检策略']), '巡检策略')
        self.assertEqual(conversation_anchor('帮我找 Plan5 的流程图', ['Plan1']), '')
        self.assertEqual(conversation_anchor('换个话题，帮我找流程图', ['Plan1']), '')

    def test_tree_layout_distinguishes_indented_siblings_from_tables(self):
        from picture_text import tree_layout
        # Each branch's parent sits halfway between two indented child labels.
        tree = [['根', 0, 45, 10, 55], ['北', 30, 25, 40, 35], ['南', 30, 65, 40, 75],
                ['北一', 60, 15, 80, 25], ['北二', 60, 35, 80, 45],
                ['南一', 60, 55, 80, 65], ['南二', 60, 75, 80, 85]]
        self.assertTrue(tree_layout(tree))
        self.assertTrue(tree_layout([[t, 90-x1, y0, 90-x0, y1] for t, x0, y0, x1, y1 in tree]))
        table = [[str(y), x, y, x+25, y+10] for y in range(0, 210, 18) for x in (0, 60, 130)]
        self.assertFalse(tree_layout(table))
        # A sparse header alone is insufficient evidence for a tree.
        self.assertFalse(tree_layout(tree + [[t, x, y+120, r, b+120] for t, x, y, r, b in table]))

        from picture_text import _ocr_hit, label_for, make_record
        import json
        # A query for a bare leaf on an untitled board still has a locator.
        for data, expected in ((tree, 'tree'), (table, None)):
            data[1][0] = '开启巡检'
            _, _, lines, text = make_record('', json.dumps(data))
            hit = _ocr_hit(label_for('开启巡检'), text, lines, 800, 600)
            self.assertEqual(hit.get('layout'), expected)
            self.assertEqual(hit['box'], data[1][1:])

    def test_tile_coverage(self):
        for size in (40, 2560, 2752, 2753, 8200, 32768):
            parts = spans(size)
            self.assertEqual((parts[0][0], parts[-1][1]), (0, size))
            self.assertTrue(all(0 <= a < b <= size and b - a <= 2752 for a, b in parts))
            self.assertTrue(all(a[1]-b[0] >= 150 for a, b in zip(parts, parts[1:])))


if __name__ == '__main__':
    unittest.main()
