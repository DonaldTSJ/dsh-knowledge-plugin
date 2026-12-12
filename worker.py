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


MAX_REQUEST_BYTES = 10 * 1024 * 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--library', required=True, type=Path)
    parser.add_argument('--model', required=True, type=Path)
    parser.add_argument('--legacy-library', type=Path)
    args = parser.parse_args()
    try:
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
