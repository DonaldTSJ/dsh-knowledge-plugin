"""Real ONNX and both GGUF backends in an isolated installed DSH profile."""

from contextlib import closing
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from urllib.parse import urlencode
from zipfile import ZipFile

from PIL import Image

from chat_smoke import write_patch, send
from smoke import APP, Harness


def raster(color):
    buf = BytesIO()
    Image.new('RGB', (288, 160), color).save(buf, 'PNG')
    return buf.getvalue()


def office(image):
    buf = BytesIO()
    with ZipFile(buf, 'w') as archive:
        archive.writestr('word/document.xml', """<w:document xmlns:w="urn:word" xmlns:a="urn:drawing"
        xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>青石园区的门牌为蓝色，巡检安排在每周四。</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><a:blip r:embed="pic"/><a:blip r:embed="external"/></w:p></w:tc></w:tr></w:tbl>
        <w:p><a:blip r:embed="pic"/></w:p></w:body></w:document>""")
        archive.writestr('word/_rels/document.xml.rels', """<Relationships>
        <Relationship Id="pic" Type="office/image" Target="media/fixture.png"/>
        <Relationship Id="external" Type="office/image" TargetMode="External" Target="https://invalid.example/x.png"/>
        </Relationships>""")
        archive.writestr('word/media/fixture.png', image)
        archive.writestr('word/media/unreferenced.png', raster('green'))
    return buf.getvalue()


def add(host, library, name, data):
    return host.request('/upload?' + urlencode({'libraryId': library, 'name': name}), data,
                        content_type='application/octet-stream')


def run(profile):
    with tempfile.TemporaryDirectory(prefix='kb-models-') as tmp:
        root = Path(tmp)
        patch = write_patch(root)
        db = root / '.dsh-knowledge/v2/index.sqlite'
        with Harness(patch, profile) as host:
            blue, red = raster('blue'), raster('red')
            document = office(blue)
            first = add(host, 'default', '青石园区.docx', document)
            primary = first['sourceId']
            def call(action, **kwargs):
                return host.rpc(action, libraryId='default', **kwargs)

            def model():
                return next(item for item in host.rpc('catalog')['libraries']
                            if item['id'] == 'default')['settings']['embedding']['kind']

            def vector_bytes():
                connection = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)
                try:
                    return hashlib.sha256(connection.execute(
                        'SELECT embedding FROM chunks WHERE source_id=?', (primary,)).fetchone()[0]).digest()
                finally:
                    connection.close()

            original = vector_bytes()
            for kind, dimensions in [('qwen4', 2560), ('wemm', 1024)]:
                prior = model()
                assert not call('model_status', kind=kind)['ready']
                call('library_update', settings={'embedding': kind}, expected=422)
                assert model() == prior
                for _ in range(3):
                    state = call('model_prepare', kind=kind)
                    if state['ready']:
                        break
                assert state['ready'] and state['dimensions'] == dimensions and state['embedded'] == 1
                assert model() == prior and vector_bytes() == original
                hits = call('recall', query='园区巡查', recordHistory=False, testModel=kind)['results']
                assert hits[0]['sourceId'] == primary and model() == prior
                if kind == 'wemm':
                    assert state['pictures'] == 1 and state['placements'] == 2
                    assert state['ocrScanned'] == 2 and state['ocrPending'] == 0
                    by_text = call('picture_recall', query='青石园区', testModel=kind)['results'][0]
                    assert by_text['picture'] == 1 and by_text['match']['kind'] == 'caption'
                    # A genuine pre-0.4.1 index has no auxiliary table. The next worker
                    # initializes it and model_prepare should not touch existing vectors.
                    with closing(sqlite3.connect(db)) as upgrade:
                        original_pictures = upgrade.execute('SELECT * FROM pictures ORDER BY ordinal').fetchall()
                        upgrade.execute('DROP TABLE picture_text')
                    status = call('model_status', kind=kind)
                    assert status['ready'] and status['ocrPending'] == 2
                    assert call('picture_recall', testModel=kind, query='蓝色')['results']
                    assert call('model_prepare', kind=kind)['ocrPending'] == 0
                    with closing(sqlite3.connect(db)) as upgrade:
                        assert original_pictures == upgrade.execute('SELECT * FROM pictures ORDER BY ordinal').fetchall()
                    assert call('picture_recall', query='青石园区', testModel=kind)['results'][0]['match']['kind'] == 'caption'
                    print('PASS metadata-only migration and table caption without re-embedding', flush=True)
                    image_hit = call('picture_recall', query='蓝色门牌', testModel=kind)['results'][0]
                    assert image_hit['occurrences'] == 2 and image_hit['otherLocations'][0]['picture'] == 2
                call('library_update', settings={'embedding': kind})
                assert model() == kind
                assert add(host, 'default', '青石园区.docx', document)['unchanged']
                print('PASS prepare, switch, reuse, test-only, original preserved', kind, flush=True)

            assert call('source_get', sourceId=primary)['pictures'][0]['location'] == '表 1 · 行 1 · 列 2'
            pic = add(host, 'default', '红门牌.png', red)['sourceId']
            assert call('model_status', kind='wemm')['pictures'] == 2
            assert call('picture_recall', query='红门牌')['results'][0]['match']['kind'] == 'filename'
            assert all('match' not in hit for hit in call('picture_recall', query='红门牌', matchText=False)['results'])
            route = APP + '/picture?' + urlencode({'libraryId': 'default', 'sourceId': primary, 'picture': 1})
            assert host.http('GET', route, anonymous=True)[0] in (401, 403)
            status, _, response = host.http('GET', route)
            assert status == 200 and Image.open(BytesIO(response)).size == (288, 160)
            assert host.http('GET', route + '&original=1')[2] == blue
            assert host.http('GET', route.replace('default', 'other'))[0] == 422
            assert host.http('GET', route.replace('picture=1', 'picture=3'))[0] == 422
            assert host.http('POST', APP + '/similar?libraryId=default', b'not an image')[0] == 422
            uploads = root / '.dsh-knowledge/uploads'
            before = sorted(uploads.rglob('*'))
            similar = host.request('/similar?libraryId=default', red, content_type='application/octet-stream')
            assert similar['results'][0]['sourceId'] == pic and similar['results'][0]['score'] > .98
            assert not call('history')['history']
            assert sorted(uploads.rglob('*')) == before
            print('PASS WeMM native pixels, dedupe, upload, image query, private scoped previews', flush=True)

            session = 'session-kb-test-pictures'
            send(host, session)
            host.rpc('chat_select', sessionId=session, libraryIds=['default'])
            prompt = send(host, session, '请找出青石园区蓝色门牌的图片。')['requests'][0]
            packet = json.loads(prompt['records'][0]['content'][0]['text'].split('\n')[-1])
            assert packet['results'][0]['picture'] and any(item.get('chunk') for item in packet['results'])
            assert 'base64' not in str(packet) and 'iVBOR' not in str(packet)
            assert host.rpc('chat_evidence', sessionId=session, turn=1)['results'][0]['picture']
            print('PASS DSH model-facing picture locations, text evidence, no image content', flush=True)

            host.rpc('backup_export', path='models.zip')
            restored = host.rpc('backup_restore', path='models.zip')['libraries'][0]['id']
            for kind in ['wemm', 'qwen4', 'local']:
                info = host.rpc('model_status', libraryId=restored, kind=kind)
                assert info['ready'] and (kind != 'wemm' or info['pictures'] == 2)
            copied = call('library_restore', name='复核库')['library']['id']
            assert host.rpc('model_status', kind='wemm', libraryId=copied)['pictures'] == 2
            assert host.rpc('model_status', kind='qwen4', libraryId=copied)['ready']
            for lib in (restored, copied):
                assert host.rpc('model_status', kind='wemm', libraryId=lib)['ocrPending'] == 0
                by_title = host.rpc('picture_recall', libraryId=lib, query='青石园区')['results'][0]
                assert by_title['match']['kind'] == 'caption' and by_title['sourceId'] != primary
                assert by_title['libraryId'] == lib
            call('source_delete', sourceId=pic)
            assert call('model_status', kind='wemm')['pictures'] == 1
            assert host.rpc('model_status', kind='wemm', libraryId=restored)['pictures'] == 2
            call('library_update', settings={'embedding': 'local'})
            assert vector_bytes() == original
            call('picture_recall', query='红色图片', expected=422)
            assert call('picture_recall', testModel='wemm', query='蓝色门牌')['results'][0]['sourceId'] == primary
            assert model() == 'local'
            print('PASS backup, new IDs, delete propagation, switch back and original vector checksum', flush=True)


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else 'knowledge-parity-check')
