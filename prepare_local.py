"""Resumable, local only. The active text model and chat scope are never changed."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time

from library_store import LibraryStore
import local_indexes
import picture_index
from search import embedding_identity


def run(store, library_id, phase, progress, stop):
    db = store.db
    library = store.library(library_id)
    identity = embedding_identity(db, store.model, {'kind': 'wemm'})
    errors = []
    start = time.monotonic()

    def report(stage, **stats):
        state = dict(stage=stage, pid=os.getpid(), library=library_id, time=time.time(),
                     seconds=round(time.monotonic() - start), errors=errors, **stats)
        temp = progress.with_suffix('.tmp')
        temp.write_text(json.dumps(state, ensure_ascii=False), encoding='utf8')
        temp.replace(progress)
        print(stage, stats, 'errors', len(errors), flush=True)

    if phase in ('all', 'images', 'docx'):
        rows = [r for r in local_indexes.image_gaps(db, library_id, identity)
                if not r[3] and (phase != 'docx' or r[2] == '.docx')]
        rows.sort(key=lambda r: (r[2] == '.docx', r[2] != '.xlsx'))
        report('images', total=len(rows))
        for i, (sid, digest, ext, _) in enumerate(rows):
            if stop.exists():
                return report('paused')
            row = db.execute('SELECT content FROM blobs WHERE digest=?', (digest,)).fetchone()
            if not row:
                errors.append([sid, 'missing blob'])
                continue
            try:
                batch = picture_index.picture_batch(db, store.model, identity, row[0], ext,
                                                   ocr_seconds=2, source_id=sid)
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    if db.execute("""SELECT 1 FROM sources WHERE id=? AND digest=? AND library_id=?
                                     AND status='completed'""", (sid, digest, library_id)).fetchone():
                        picture_index.write_scan(db, sid, identity, batch)
                report('images', processed=i+1, total=len(rows), placements=len(batch[1]))
            except (sqlite3.Error, MemoryError):
                raise
            except Exception as exc:
                # One corrupt container must not prevent other sources from being scanned.
                store.model.close()
                errors.append([sid, type(exc).__name__])
                report('images', processed=i+1, total=len(rows))
    if phase in ('all', 'ocr'):
        failures = set()
        while not stop.exists():
            info = local_indexes.status(db, library_id, 'wemm', identity)
            if not info.get('ocrAvailable') or not info.get('ocrPending'):
                break
            before = len(failures)
            picture_index.fill_text(db, library_id, identity, time.monotonic()+30, failures=failures)
            after = local_indexes.status(db, library_id, 'wemm', identity)['ocrPending']
            report('ocr', pending=after)
            if after >= info['ocrPending'] and len(failures) == before:
                errors.append(['ocr', 'unreadable images', after])
                break
    if phase in ('all', 'text'):
        while not stop.exists():
            info = local_indexes.status(db, library_id, 'wemm', identity)
            if info['chunks'] == info['embedded']:
                break
            result = local_indexes.prepare(store, library, 'wemm', build=True, seconds=20)
            report('text', embedded=result['embedded'], total=result['chunks'])
            if result['embedded'] <= info['embedded']:
                raise RuntimeError('Text preparation stalled')
    final = local_indexes.status(db, library_id, 'wemm', identity)
    incomplete = errors or final['skipped'] or (phase == 'all' and not final['ready']) or (phase in ('all','ocr') and final.get('ocrPending'))
    report('paused' if stop.exists() else 'partial' if incomplete else 'finished', status=final)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('workspace', type=Path)
    parser.add_argument('library')
    parser.add_argument('--phase', choices=['docx','images','text','ocr','all'], default='all')
    args = parser.parse_args()
    root = args.workspace.resolve()
    path = root / '.dsh-knowledge/v2/index.sqlite'
    if not path.is_file():
        parser.error('Existing library required')
    with path.with_suffix('.prepare.lock').open('a+b') as lock, closing(sqlite3.connect(path, timeout=60)) as db:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        store = LibraryStore(db, root, path, root / 'models/Qwen3-Embedding-0.6B-ONNX')
        store.initialize()
        try:
            progress = path.with_suffix('.prepare.json')
            for attempt in range(3):
                try:
                    run(store, args.library, args.phase, progress, path.with_suffix('.pause'))
                    break
                except (ConnectionError, TimeoutError, RuntimeError):
                    store.model.close()
                    if attempt == 2:
                        raise
                    time.sleep(3)
        except Exception as exc:
            progress = path.with_suffix('.prepare.json')
            progress.write_text(json.dumps({'stage':'failed','library':args.library, 'time':time.time(),
                                            'error':type(exc).__name__}), encoding='utf8')
            raise
        finally:
            store.model.close()


if __name__ == '__main__':
    main()
