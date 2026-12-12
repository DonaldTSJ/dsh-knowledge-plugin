"""Prepare DSH knowledge dependencies and verified models outside the plugin directory."""

import argparse
import hashlib
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen
import venv
from zipfile import BadZipFile, ZipFile


# Pin upstream revisions as well as file hashes. The worker only uses these five files.
MODELS = {
    'local': ('onnx-community/Qwen3-Embedding-0.6B-ONNX', 'c25a394dd583836952667c12f008335071b3f43d', {
        'tokenizer.json': (11_423_705, 'def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a'),
        'onnx/model_quantized.onnx': (613_527_631, '87cd124e0ef1fd1f223ebc283efccbaeac386d0b08344701c46975d0657b591f'),
    }),
    'qwen4': ('Qwen/Qwen3-Embedding-4B-GGUF', 'f4602530db1d980e16da9d7d3a70294cf5c190be', {
        'Qwen3-Embedding-4B-Q4_K_M.gguf': (2_496_703_776, '2b0cf8f17b4c723c27303015383c27ec4bf2d8314bb677d05e920dd70bb0f16b'),
    }),
    'wemm': ('tencent/WeMM-Embedding-Omni-0.9B-GGUF', 'ebd81b29209c4f40755ba8e252d88ac9ac1585c7', {
        'language-Q6_K.gguf': (1_204_521_312, '08171cda2db1d6f0d1a52d22ca527ad6f7b17b7ce5becec771fe4de3dafa1b9b'),
        'mmproj.gguf': (204_986_688, '849e9e10dc96d2a71e71efcc0a54fc63d6926e9a11dde028e6dff126b5eda925'),
    }),
}
RUNTIMES = {
    'cpu': (25_741_203, '5d91f747a77f5418ba825ec7f6b7a51c31fdbada720a51ad6ba3c3982525fbef'),
    'vulkan': (39_010_051, '71436f810fce3195ce5f90603184cc14da31f5401c60d1624ef8c723ff74a0cd'),
}


def verify(path, expected):
    if not path.is_file():
        raise ValueError(f'缺少文件 {path}')
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
            raise ValueError(f'文件 SHA-256 不匹配，已保留原件。请移开后重试 {path}')


def download(url, path, size, expected):
    """Stream to a temporary sibling. Publish only verified files, without replacement."""
    print(f'下载 {path.name} ({size / 1e6:.1f} MB)', flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        partial = Path(stage) / path.name
        digest = hashlib.sha256()
        count = 0
        with urlopen(Request(url, headers={'User-Agent': 'DSH-Knowledge/1'}), timeout=90) as response, \
                partial.open('xb') as stream:
            while block := response.read(1024 * 1024):
                count += len(block)
                if count > size:
                    raise ValueError(f'{path.name} 下载内容超过预期大小')
                digest.update(block)
                stream.write(block)
                if count % (128 * 1024 * 1024) == 0:
                    print(f'  {count / size:.0%}', flush=True)
        if count != size or digest.hexdigest() != expected:
            raise ValueError(f'{path.name} 下载大小或 SHA-256 不匹配，已丢弃临时文件')
        if os.name == 'nt':
            partial.rename(path)  # Windows rename fails if the destination exists.
        else:
            os.link(partial, path)


def runtime(root, mode, check):
    from runtime_hashes import BUNDLED

    base = root / 'runtime' / 'llama-b13171'
    target = base / mode
    manifest = BUNDLED[mode]
    if not target.exists() and not check:
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as stage:
            name = f'llama-b13171-bin-win-{mode}-x64.zip'
            archive = Path(stage) / name
            download(f'https://github.com/ggml-org/llama.cpp/releases/download/b13171/{name}',
                     archive, *RUNTIMES[mode])
            folder = Path(stage) / mode
            folder.mkdir()
            with ZipFile(archive) as bundle:
                for member in (*manifest, 'LICENSE-LLVM-OpenMP'):
                    bundle.extract(member, folder)
            for member, expected in manifest.items():
                verify(folder / member, expected)
            folder.rename(target)
    else:
        for member, expected in manifest.items():
            verify(target / member, expected)
        if any(p.suffix.lower() in ('.dll', '.exe') and p.name not in manifest for p in target.iterdir()):
            raise ValueError(f'运行时目录含其他 DLL 或 EXE，请检查 {target}')
    print(f'已校验 llama.cpp b13171 {mode}')


def dependencies(workspace, check):
    folder = workspace / '.venv'
    python = folder / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not folder.exists() and not check:
        print(f'创建 Python 虚拟环境 {folder}', flush=True)
        venv.create(folder, with_pip=True)
    if not python.is_file() or not (folder / 'pyvenv.cfg').is_file():
        raise ValueError(f'找不到可用的 Python 虚拟环境 {folder}')
    command = [str(python), '-I', '-B']
    subprocess.run([*command, '-c',
                    'import sys; sys.exit(0 if sys.prefix != sys.base_prefix and sys.version_info >= (3, 11) '
                    'else "需要 Python 3.11 或更新的虚拟环境")'], check=True)
    if not check:
        requirements = Path(__file__).resolve().with_name('requirements.txt')
        subprocess.run([*command, '-m', 'pip', '--isolated', '--require-virtualenv', 'install',
                        '--only-binary=:all:', '-r', str(requirements)], check=True)
    subprocess.run([*command, '-c', 'import numpy, onnxruntime, tokenizers, charset_normalizer, openpyxl, '
                    'pypdf, pypdfium2, PIL, cv2, rapidocr_onnxruntime'], check=True)
    print(f'已检查 Python 依赖 {python}')


def main():
    home = Path(os.environ.get('DSH_HOME') or Path.home() / '.dsh')
    parser = argparse.ArgumentParser(description='安装或离线检查 DSH 本地知识库的 Python 依赖与模型。')
    parser.add_argument('--workspace', type=Path, default=os.environ.get('DSH_KB_WORKSPACE') or home / 'knowledge',
                        help='知识库工作区，默认 DSH_KB_WORKSPACE 或 DSH_HOME/knowledge')
    parser.add_argument('--models', nargs='+', choices=[*MODELS, 'qwen06', 'all', 'none'], default=['local'],
                        help='默认 local（Qwen 0.6B），qwen4 和 wemm 限 Windows x64')
    parser.add_argument('--vulkan', action='store_true', help='同时准备 GGUF Vulkan 运行时')
    parser.add_argument('--check', action='store_true', help='只检查，不联网、不安装')
    parser.add_argument('--skip-deps', action='store_true', help='跳过虚拟环境和 Python 依赖的安装与检查')
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error('需要 Python 3.11 或更新版本')
    if len(args.models) > 1 and set(args.models) & {'all', 'none'}:
        parser.error('all 或 none 必须单独使用')
    selected = {'local' if item == 'qwen06' else item for item in args.models}
    if 'all' in selected:
        selected = set(MODELS)
    gguf = selected & {'qwen4', 'wemm'}
    if args.vulkan and not gguf:
        parser.error('--vulkan 需配合 --models qwen4、wemm 或 all')
    if gguf and not (os.name == 'nt' and platform.machine().lower() in {'amd64', 'x86_64'} and sys.maxsize > 2**32):
        parser.error('当前 GGUF 运行时仅适用于 Windows x64。可使用 --models local 或 none')

    workspace = args.workspace.expanduser().resolve()
    print(f'知识库工作区 {workspace}', flush=True)
    if not args.check:
        workspace.mkdir(parents=True, exist_ok=True)
    if not workspace.is_dir():
        raise ValueError(f'找不到工作区 {workspace}')
    db = sqlite3.connect(':memory:')
    try:
        db.execute("CREATE VIRTUAL TABLE test USING fts5(text, tokenize='trigram')")
    finally:
        db.close()
    if not args.skip_deps:
        dependencies(workspace, args.check)
    root = workspace / 'models'
    for kind, (repo, revision, files) in MODELS.items():
        if kind not in selected:
            continue
        for name, (size, digest) in files.items():
            path = root / repo.split('/')[1] / name
            if args.check or path.exists():
                verify(path, digest)
            else:
                download(f'https://huggingface.co/{repo}/resolve/{revision}/{name}', path, size, digest)
            print(f'已校验 {path.name}', flush=True)
    if gguf:
        runtime(root, 'cpu', args.check)
        if args.vulkan:
            runtime(root, 'vulkan', args.check)
    print('检查通过。' if args.check else '准备完成。请在 DSH 中打开本地知识库。')


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(f'知识库准备失败，{error}')
