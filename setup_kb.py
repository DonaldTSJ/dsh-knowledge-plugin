"""Prepare DSH knowledge dependencies and verified models outside the plugin directory."""

import argparse
from contextlib import contextmanager, nullcontext
import errno
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
from urllib.error import URLError
from urllib.request import Request, urlopen
import venv
from zipfile import ZipFile


# Pin upstream revisions as well as file hashes.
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
    'gemma2': ('litert-community/embeddinggemma-2-740m-litert-lm', '8e39b14c46793eb93dbcda2aa21c6c7bf9779689', {
        'embeddinggemma-2-740m.litertlm': (484_622_336, 'e7a8a2204b91e0f96e92960e84a09a89212e1633dcb7575a9bf3378b4df77f4c'),
    }),
}
RUNTIMES = {
    'cpu': (25_741_203, '5d91f747a77f5418ba825ec7f6b7a51c31fdbada720a51ad6ba3c3982525fbef'),
    'vulkan': (39_010_051, '71436f810fce3195ce5f90603184cc14da31f5401c60d1624ef8c723ff74a0cd'),
}


MINIMUM = {'local': ('numpy', 'onnxruntime', 'tokenizers'), 'qwen4': ('numpy',), 'wemm': ('numpy', 'PIL'),
           'gemma2': ('numpy', 'litert_lm')}
MODULES = ('numpy', 'onnxruntime', 'tokenizers', 'charset_normalizer', 'olefile', 'openpyxl',
           'pypdf', 'pypdfium2', 'PIL', 'cv2', 'rapidocr_onnxruntime')
VENV_PYTHON = 'Scripts/python.exe' if os.name == 'nt' else 'bin/python'
OWNER = '.dsh-kb-managed'


class InstallError(ValueError):
    """Only controlled, user-readable messages from this exception may reach the UI."""


class Cancelled(Exception):
    pass


class Progress:
    def __init__(self, events=False, cancel_file=None):
        self.events = events
        self.cancel_file = cancel_file
        self.current = 0
        self.total = 0
        self.previous = None

    def cancel_if_requested(self):
        if self.cancel_file and self.cancel_file.exists():
            raise Cancelled

    def report(self, message, percent=None):
        if self.events:
            print(json.dumps({'message': message, 'percent': percent}, ensure_ascii=False), flush=True)
        else:
            print(message, flush=True)

    def advance(self, message, count=0):
        self.cancel_if_requested()
        self.current += count
        percent = min(99, self.current * 100 // self.total) if self.total else None
        if self.previous != (message, percent):
            self.report(message, percent)
            self.previous = (message, percent)


@contextmanager
def install_lock(workspace):
    """Keep one stable inode. The OS releases the lock even after a hard exit."""
    with (workspace / '.dsh-kb-install.lock').open('a+b') as handle:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise InstallError('这个工作区已有安装任务，请稍后再试。') from error
        yield


def windows_x64():
    # On Python 3.11 a sanitized host environment can make platform.machine() empty.
    return sysconfig.get_platform() == 'win-amd64' and sys.maxsize > 2**32


def weights(model_path, kind):
    repo, revision, files = MODELS[kind]
    folder = model_path if kind == 'local' else model_path.parent / repo.split('/')[1]
    for name, (size, digest) in files.items():
        yield folder / name, size, digest, f'https://huggingface.co/{repo}/resolve/{revision}/{name}'


def runtime_present(root, mode):
    from runtime_hashes import BUNDLED

    folder = root / 'runtime/llama-b13171' / mode
    if not folder.is_dir():
        return False
    binaries = {p.name for p in folder.iterdir() if p.suffix.lower() in ('.dll', '.exe') and p.is_file()}
    return binaries == set(BUNDLED[mode])


def available_modules(workspace, external):
    """Inspect the same interpreter the worker would use, without importing heavy libraries."""
    probes = (*MODULES, 'litert_lm')
    folder = workspace / '.venv'
    interpreter = folder / VENV_PYTHON
    if external or not interpreter.is_file():
        return {name for name in probes if find_spec(name) is not None}
    if not (folder / 'pyvenv.cfg').is_file():
        return set()
    probe = ('import sys, importlib.util as u; '
             'print(" ".join(n for n in sys.argv[1:] if u.find_spec(n) is not None)) '
             'if sys.prefix != sys.base_prefix and sys.version_info >= (3, 11) else None')
    try:
        result = subprocess.run([str(interpreter), '-I', '-B', '-c', probe, *probes],
                                capture_output=True, timeout=5, check=True)
        return set(result.stdout.decode('ascii', errors='ignore').split())
    except (OSError, subprocess.SubprocessError):
        return set()


def inventory(workspace, model_path, external):
    available = available_modules(workspace, external)
    cpu = runtime_present(model_path.parent, 'cpu')
    vulkan = runtime_present(model_path.parent, 'vulkan')
    result = []
    for kind in MODELS:
        total = remaining = 0
        reason = ''
        for path, size, _, _ in weights(model_path, kind):
            total += size
            if not path.is_file() or path.stat().st_size != size:
                remaining += size
                if path.exists():
                    reason = f'{path.name} 大小不符，请移开原件后再下载。'
        missing = sorted(set(MINIMUM[kind]) - available)
        ready = kind in ('local', 'gemma2') or cpu or (vulkan and os.environ.get('DSH_KB_CPU_ONLY') != '1')
        supported = True
        if kind != 'local' and not windows_x64():
            runtime_name = 'LiteRT-LM' if kind == 'gemma2' else 'GGUF'
            supported, reason = False, f'当前 {runtime_name} 运行时仅支持 Windows x64。'
        elif external and missing:
            supported, reason = False, '自定义 Python 缺少 ' + '、'.join(missing) + '，请先安装依赖。'
        # The fast inventory never hashes weights and never asserts verified integrity.
        result.append(dict(kind=kind, size=total, remaining=remaining, supported=supported,
                           installed=supported and remaining == 0 and not missing and ready,
                           reason=reason, depsReady=not missing, runtimeReady=ready,
                           vulkanReady=kind in ('qwen4', 'wemm') and vulkan, verified=False))
    return {'models': result}


def verify(path, expected, progress=None):
    if not path.is_file():
        raise InstallError(f'缺少文件 {path.name}。')
    with path.open('rb') as stream:
        if progress:
            digest = hashlib.sha256()
            message = f'正在校验 {path.name}'
            progress.advance(message)
            while block := stream.read(1024 * 1024):
                progress.advance(message, len(block))
                digest.update(block)
        else:
            digest = hashlib.file_digest(stream, 'sha256')
    if digest.hexdigest() != expected:
        raise InstallError(f'{path.name} 的 SHA-256 不匹配，已保留原件。请移开后重试。')


def download(url, path, size, expected, progress=None):
    """Stream to a temporary sibling. Publish only verified files, without replacement."""
    progress = progress or Progress()
    message = f'正在下载 {path.name}（{size / 1e6:.1f} MB）'
    progress.advance(message)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        partial = Path(stage) / path.name
        digest = hashlib.sha256()
        count = 0
        with urlopen(Request(url, headers={'User-Agent': 'DSH-Knowledge/1'}), timeout=30) as response, \
                partial.open('xb') as stream:
            while block := response.read(1024 * 1024):
                count += len(block)
                if count > size:
                    raise InstallError(f'{path.name} 下载内容超过预期大小。')
                progress.advance(message, len(block))
                digest.update(block)
                stream.write(block)
        progress.advance(f'正在校验 {path.name}')
        if count != size or digest.hexdigest() != expected:
            raise InstallError(f'{path.name} 下载大小或 SHA-256 不匹配，已丢弃临时文件。')
        if os.name == 'nt':
            partial.rename(path)  # Windows rename fails if the destination exists.
        else:
            os.link(partial, path)


def runtime(root, mode, check, progress):
    from runtime_hashes import BUNDLED

    base = root / 'runtime' / 'llama-b13171'
    target = base / mode
    manifest = BUNDLED[mode]

    def verify_folder(folder):
        progress.advance(f'正在校验 llama.cpp {mode}')
        for member, expected in manifest.items():
            progress.cancel_if_requested()
            verify(folder / member, expected)
        if any(p.suffix.lower() in ('.dll', '.exe') and p.name not in manifest for p in folder.iterdir()):
            raise InstallError(f'{mode} 运行时目录含其他 DLL 或 EXE，请检查原件。')

    if not target.exists() and not check:
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as stage:
            name = f'llama-b13171-bin-win-{mode}-x64.zip'
            archive = Path(stage) / name
            download(f'https://github.com/ggml-org/llama.cpp/releases/download/b13171/{name}',
                     archive, *RUNTIMES[mode], progress)
            folder = Path(stage) / mode
            folder.mkdir()
            with ZipFile(archive) as bundle:
                for member in (*manifest, 'LICENSE-LLVM-OpenMP'):
                    progress.cancel_if_requested()
                    bundle.extract(member, folder)
            verify_folder(folder)
            progress.cancel_if_requested()
            folder.rename(target)
    else:
        verify_folder(target)
    progress.advance(f'已校验 llama.cpp b13171 {mode}')


def dependency_command(command, args, progress, failure):
    progress.cancel_if_requested()
    # Never relay pip output, network details or interpreter paths through the UI protocol.
    result = subprocess.run([*command, *args], stdout=subprocess.DEVNULL if progress.events else None,
                            stderr=subprocess.DEVNULL if progress.events else None)
    progress.cancel_if_requested()
    if result.returncode:
        raise InstallError(failure)


def dependencies(workspace, check, external, selected, progress):
    folder = workspace / '.venv'
    python = folder / VENV_PYTHON
    required = sorted({name for kind in selected if kind in MINIMUM for name in MINIMUM[kind]}) or MODULES
    progress.report('正在检查 Python 依赖…')
    progress.cancel_if_requested()
    if external or (check and progress.events and not python.is_file()):
        missing = sorted(set(required) - available_modules(workspace, True))
        if missing:
            raise InstallError('当前 Python 缺少 ' + '、'.join(missing) + '，请先安装依赖。')
        dependency_command([sys.executable, '-B'], ['-c', 'import ' + ', '.join(required)], progress,
                           '当前 Python 无法加载所需依赖，请检查解释器配置。')
        return

    marker = folder / OWNER
    if not folder.exists() and not check:
        folder.mkdir(mode=0o700)
        marker.touch(exist_ok=False)
    managed = marker.is_file()
    valid = python.is_file() and (folder / 'pyvenv.cfg').is_file()
    if managed and not check and (not valid or not (folder / '.dsh-kb-created').is_file()):
        # Only recover environments whose creation was started by this installer.
        progress.report('正在创建独立 Python 环境…')
        venv.create(folder, with_pip=True)
        (folder / '.dsh-kb-created').touch()
    elif not valid:
        raise InstallError('工作区的 .venv 不完整，请检查原目录后再试。')

    command = [str(python), '-I', '-B']
    dependency_command(command, ['-c',
                       'import sys; sys.exit(0 if sys.prefix != sys.base_prefix and '
                       'sys.version_info >= (3, 11) else 1)'], progress, '请使用 Python 3.11 或更新的虚拟环境。')
    if not check and (managed or not progress.events):
        progress.report('正在通过 PyPI 准备依赖，请稍候…')
        requirements = Path(__file__).resolve().with_name('requirements.txt')
        extra = ['litert-lm-api==0.20.1'] if 'gemma2' in selected else []
        dependency_command(command, ['-m', 'pip', '--isolated', '--require-virtualenv', '--disable-pip-version-check',
                           'install', '--only-binary=:all:', '-r', str(requirements), *extra], progress,
                           '依赖安装失败，请检查 PyPI 网络、磁盘空间和 Python 版本后重试。')
    # A pre-existing environment may belong to another application. The UI only inspects it.
    modules = required if progress.events and (check or not managed) else sorted(set(MODULES).union(required))
    dependency_command(command, ['-c', 'import ' + ', '.join(modules)], progress,
                       '工作区 .venv 无法加载所需依赖，请检查该虚拟环境或指定其他 Python。')
    progress.report('已检查 Python 依赖。')


def prepare(args, workspace, model_path, selected, progress):
    base = model_path.parent
    gguf = selected & {'qwen4', 'wemm'}
    modes = []
    if 'gemma2' in selected and not windows_x64():
        raise InstallError('当前 LiteRT-LM 运行时仅支持 Windows x64。')
    if gguf:
        if not windows_x64():
            raise InstallError('当前 GGUF 运行时仅适用于 Windows x64。可使用 --models local 或 none。')
        if not args.events or not args.check or (base / 'runtime/llama-b13171/cpu').exists():
            modes.append('cpu')
        if args.vulkan or (not modes and (base / 'runtime/llama-b13171/vulkan').exists()
                           and os.environ.get('DSH_KB_CPU_ONLY') != '1'):
            modes.append('vulkan')
        if not modes:
            modes.append('cpu')
    files = [item for kind in MODELS if kind in selected for item in weights(model_path, kind)]
    progress.total = sum(size for _, size, _, _ in files)
    progress.total += sum(RUNTIMES[m][0] for m in modes if not (base / 'runtime/llama-b13171' / m).exists())
    for path, size, _, _ in files:
        if path.exists() and (not path.is_file() or path.stat().st_size != size):
            raise InstallError(f'{path.name} 文件大小不符，已保留原件，请移开后重试。')
        if args.check and not path.is_file():
            raise InstallError(f'缺少文件 {path.name}。')
    if not args.skip_deps:
        dependencies(workspace, args.check, args.external_python, selected, progress)
    for path, size, digest, url in files:
        if args.check or path.exists():
            verify(path, digest, progress)
        else:
            download(url, path, size, digest, progress)
        progress.advance(f'已校验 {path.name}')
    for mode in modes:
        runtime(base, mode, args.check, progress)
    progress.cancel_if_requested()
    progress.report('离线校验通过。' if args.check else '安装和校验已完成。', 100)


def run(args, progress):
    if sys.version_info < (3, 11):
        raise InstallError('需要 Python 3.11 或更新版本。')
    workspace = args.workspace.expanduser().resolve()
    model_path = (args.model_path.expanduser().resolve() if args.model_path else
                  workspace / 'models' / 'Qwen3-Embedding-0.6B-ONNX')
    if args.inventory:
        print(json.dumps(inventory(workspace, model_path, args.external_python), ensure_ascii=False))
        return
    if len(args.models) > 1 and set(args.models) & {'all', 'none'}:
        raise InstallError('all 或 none 必须单独使用。')
    selected = {'local' if item == 'qwen06' else item for item in args.models}
    if 'all' in selected:
        selected = set(MODELS)
    if args.vulkan and not selected & {'qwen4', 'wemm'}:
        raise InstallError('--vulkan 需配合 --models qwen4、wemm 或 all。')

    progress.cancel_if_requested()
    if not progress.events:
        print(f'知识库工作区 {workspace}', flush=True)
    if not args.check:
        workspace.mkdir(parents=True, exist_ok=True)
    if not workspace.is_dir():
        raise InstallError('找不到知识库工作区。')
    db = sqlite3.connect(':memory:')
    try:
        db.execute("CREATE VIRTUAL TABLE test USING fts5(text, tokenize='trigram')")
    finally:
        db.close()
    with (nullcontext() if args.check else install_lock(workspace)):
        prepare(args, workspace, model_path, selected, progress)


def safe_error(error):
    if isinstance(error, InstallError):
        return str(error)
    if isinstance(error, (URLError, TimeoutError, ConnectionError)):
        return '下载连接失败或超时，请检查网络后重试。'
    if isinstance(error, PermissionError):
        return '无法访问目标文件，请检查工作区和模型目录权限。'
    if isinstance(error, FileExistsError):
        return '目标文件已经存在，请重新检查安装状态。'
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return '磁盘空间不足，请释放空间后重试。'
    if isinstance(error, sqlite3.Error):
        return '请检查 Python 的 SQLite 是否支持 FTS5 trigram。'
    if isinstance(error, subprocess.SubprocessError):
        return 'Python 环境准备失败，请检查 Python 与 pip。'
    return '本地模型准备失败，请检查网络、Python 环境和目标目录后重试。'


def main():
    home = Path(os.environ.get('DSH_HOME') or Path.home() / '.dsh')
    parser = argparse.ArgumentParser(description='安装或离线检查 DSH 本地知识库的 Python 依赖与模型。')
    parser.add_argument('--workspace', type=Path, default=os.environ.get('DSH_KB_WORKSPACE') or home / 'knowledge',
                        help='知识库工作区，默认 DSH_KB_WORKSPACE 或 DSH_HOME/knowledge')
    parser.add_argument('--model-path', type=Path, help='实际 ONNX 模型目录，GGUF 与它同级')
    parser.add_argument('--models', nargs='+', choices=[*MODELS, 'qwen06', 'all', 'none'], default=['local'],
                        help='默认 local（Qwen 0.6B），gemma2、qwen4 和 wemm 限 Windows x64')
    parser.add_argument('--vulkan', action='store_true', help='同时准备 GGUF Vulkan 运行时')
    parser.add_argument('--check', action='store_true', help='只检查，不联网、不安装')
    parser.add_argument('--skip-deps', action='store_true', help='跳过虚拟环境和 Python 依赖的安装与检查')
    parser.add_argument('--external-python', action='store_true', help='仅检查当前解释器依赖，保持环境不变')
    parser.add_argument('--inventory', action='store_true', help='只读快速检查本地模型并返回 JSON')
    parser.add_argument('--events', action='store_true', help='输出逐行 JSON 进度')
    parser.add_argument('--cancel-file', type=Path, help='该文件出现后取消安装')
    args = parser.parse_args()
    progress = Progress(args.events, args.cancel_file)
    try:
        run(args, progress)
        return 0
    except (Cancelled, KeyboardInterrupt):
        progress.report('已取消任务，已校验完成的文件会保留。')
        return 130
    except Exception as error:
        if args.events:
            progress.report(safe_error(error))
        else:
            print(f'知识库准备失败，{error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.exit(main())
