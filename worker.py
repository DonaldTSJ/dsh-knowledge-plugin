"""JSON command worker for the DSH knowledge base."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

if sys.version_info < (3, 11):
    sys.exit('本地知识库需要 Python 3.11 或更高版本。请设置 DSH_KB_PYTHON 后重启 DSH。')

from library_store import LibraryStore
from search import LocalModel, GGUF_PATHS


MAX_REQUEST_BYTES = 10 * 1024 * 1024


def model_stamp(path):
    # Never use weights from before a local model update with a new index.
    files = [path / 'onnx/model_quantized.onnx', path / 'tokenizer.json']
    files.extend(path.parent / name for group in GGUF_PATHS.values() for name in group)
    files.extend(path.parent.glob('*/*.litertlm'))
    def stamp(file):
        try:
            stat = file.stat()
            return str(file), stat.st_ino, stat.st_size, stat.st_mtime_ns
        except FileNotFoundError:
            return None
    return tuple(map(stamp, files))


def serve_reads(args):
    """Serial NDJSON over the host's private pipes. Only model weights survive requests."""
    workspace = args.workspace.resolve(strict=True)
    path = args.library.resolve()
    model = stamp = None
    try:
        while line := sys.stdin.buffer.readline(MAX_REQUEST_BYTES + 2):
            if not line.endswith(b'\n') or len(line) > MAX_REQUEST_BYTES + 1:
                raise ValueError('Invalid request framing or size')
            request = json.loads(line)
            if not isinstance(request, dict) or request.get('action') != 'chat_retrieve':
                raise ValueError('Expected chat_retrieve')
            current = model_stamp(args.model)
            if model is None or stamp != current:
                if model is not None:
                    model.close()
                model, stamp = LocalModel(args.model), current
            # Reopen for each call, including after a restore. No cached grants or evidence.
            with closing(sqlite3.connect(path, timeout=60)) as db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys = ON')
                store = LibraryStore(db, workspace, path, args.model)
                store.model = model
                store.initialize(args.legacy_library)
                result = store.chat_retrieve(request)
            print(json.dumps({'result': result}, ensure_ascii=False, allow_nan=False), flush=True)
            if result.get('warnings'):
                model.close()
                model = None
            del result, store, request, line
    finally:
        if model is not None:
            model.close()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--library', required=True, type=Path)
    parser.add_argument('--model', required=True, type=Path)
    parser.add_argument('--legacy-library', type=Path)
    parser.add_argument('--serve-reads', action='store_true')
    args = parser.parse_args()
    try:
        if args.serve_reads:
            return serve_reads(args)
        data = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(data) > MAX_REQUEST_BYTES:
            raise ValueError('知识库请求超过 10 MiB。')
        request = json.loads(data)
        if not isinstance(request, dict):
            raise ValueError('知识库请求必须为 JSON 对象。')
        workspace = args.workspace.resolve(strict=True)
        if not workspace.is_dir():
            raise ValueError('知识库工作区必须是目录。')
        path = args.library.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=60)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys = ON')
            existing = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'documents' in existing and 'metadata' not in existing:
                raise ValueError('旧版索引必须通过 --legacy-library 读取。请为新版索引选择单独的路径。')
            connection.execute('PRAGMA journal_mode = WAL')
            library = LibraryStore(connection, workspace, path, args.model)
            library.initialize(args.legacy_library)
            try:
                result = library.dispatch(request)
            finally:
                library.model.close()
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except ModuleNotFoundError as error:
        print(f'缺少 Python 组件 {error.name}。请按安装说明运行 setup_kb.py --models none。', file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:
        print(f'本地知识库处理失败：{error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
