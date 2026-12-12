"""Request-scoped, loopback-only llama.cpp transport for two local GGUF models."""
from __future__ import annotations

import atexit
import base64
import hashlib
from http.client import HTTPConnection, RemoteDisconnected
from io import BytesIO
import json
import math
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

import numpy as np


def _keep_with_worker(process):
    """Windows may hard-kill a worker on cancellation. Tie the child to its lifetime."""
    if os.name != 'nt':
        return None
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ct.c_void_p, wt.LPCWSTR]
    kernel.CreateJobObjectW.restype = wt.HANDLE
    kernel.SetInformationJobObject.argtypes = [wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION. LimitFlags follows two LARGE_INTEGERs.
    limits = ct.create_string_buffer(144 if ct.sizeof(ct.c_void_p) == 8 else 112)
    wt.DWORD.from_buffer(limits, 16).value = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(handle, 9, limits, len(limits))
            and kernel.AssignProcessToJobObject(handle, int(process._handle))):
        err = ct.get_last_error()
        kernel.CloseHandle(handle)
        raise ct.WinError(err)
    return lambda: kernel.CloseHandle(handle)


def _binary(folder):
    # Neither RPC inputs nor document metadata can supply commands or DLLs.
    from runtime_hashes import BUNDLED
    manifest = BUNDLED[folder.name]
    if not folder.is_dir():
        raise ValueError('未安装本地 llama.cpp 运行时。')
    files = {p.name for p in folder.iterdir() if p.suffix.lower() in ('.dll', '.exe')}
    if files != set(manifest):
        raise ValueError('本地 llama.cpp 组件不完整，请修复运行时。')
    for name, expected in manifest.items():
        with (folder / name).open('rb') as file:
            if hashlib.file_digest(file, 'sha256').hexdigest() != expected:
                raise ValueError('本地 llama.cpp 组件校验失败，请修复运行时。')
    return folder / 'llama-server.exe'


def open_runtime(root, kind, context):
    """Use Vulkan when available. CPU uses the same quantization and prompts."""
    options = {
        'qwen4': (Qwen4B, root / 'Qwen3-Embedding-4B-GGUF/Qwen3-Embedding-4B-Q4_K_M.gguf'),
        'wemm': (Wemm, root / 'WeMM-Embedding-Omni-0.9B-GGUF'),
    }
    adapter, model = options[kind]
    modes = ['cpu'] if os.environ.get('DSH_KB_CPU_ONLY') == '1' else ['vulkan', 'cpu']
    for mode in modes:
        try:
            exe = _binary(root / 'runtime/llama-b13171' / mode)
            return adapter(exe, model=model, gpu=mode == 'vulkan', threads=6,
                           parallel=max(1, 8192 // context), context=context)
        except (RuntimeError, OSError, ValueError):
            if mode == 'cpu':
                raise


def _prompt(content):
    # The language file adds its own <embedding> EOS (248077) during tokenization.
    return f"<|im_start|>user\n{content}<|im_end|>"


def _prepare_image(path, max_tokens):
    """Convert local pictures into RGB using the WeMM 16x16 patch and 2x2 merge."""
    from PIL import Image
    from picture_index import rgb_image
    image = rgb_image(path)
    w, h = image.size
    x, y = max(1, round(w / 32)), max(1, round(h / 32))
    if x * y > max_tokens:
        scale = math.sqrt(max_tokens / (w * h))
        x, y = max(1, int(w * scale)), max(1, int(h * scale))
    elif x * y < 64:
        scale = math.sqrt(64 / (w * h))
        x, y = math.ceil(w * scale), math.ceil(h * scale)
    if x * y > max_tokens:
        # Even very wide icons need at least one cell on the shorter side.
        if x >= y:
            x = max_tokens // y
        else:
            y = max_tokens // x
    image = image.resize((x * 32, y * 32), Image.Resampling.BICUBIC)
    with BytesIO() as buffer:
        image.save(buffer, format="PNG", compress_level=1)
        return base64.b64encode(buffer.getvalue()).decode("ascii")


class Wemm:
    dimensions = 1024
    visual = True

    def __init__(self, executable, *, model, gpu, threads=8,
                 parallel=4, batch_size=16, context=2048, image_tokens=1024):
        self.gpu = gpu
        self.context = context
        self.batch_size = int(batch_size)
        self.image_tokens = int(image_tokens)
        self.parallel = int(parallel)
        if min(self.parallel, self.batch_size, threads) < 1 or not 64 <= self.image_tokens <= min(8192, context - 16):
            raise ValueError("Check parallel, batch_size, threads, context and image_tokens")
        base = Path(model)
        language = (base / "language-Q6_K.gguf" if self.visual else base).resolve(strict=True)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        self._key = secrets.token_hex(24)
        self.total_tokens = 0
        self._conn = HTTPConnection("127.0.0.1", self.port, timeout=180)
        args = [
            str(executable), "--model", str(language), "--no-webui",
            "--offline", "--host", "127.0.0.1", "--port", str(self.port),
            "--embedding", "--pooling", "last", "--embd-normalize", "-1",
            "--n-gpu-layers", "99" if self.gpu else "0",
            "--parallel", str(self.parallel), "--ctx-size", str(context * self.parallel),
            "--batch-size", str(context), "--ubatch-size", str(context),
            "--threads", str(threads), "--threads-batch", str(threads),
            "--no-slots", "--no-cache-prompt", "--cache-ram", "0",
        ]
        if self.visual:
            args += ["--mmproj", str((base / "mmproj.gguf").resolve(strict=True)),
                     "--mmproj-offload" if self.gpu else "--no-mmproj-offload",
                     "--image-min-tokens", "64", "--image-max-tokens", str(self.image_tokens)]
        env = {k: v for k, v in os.environ.items() if k.upper() in (
            'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
            'PROGRAMDATA', 'PROGRAMFILES', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'PATH')}
        env["LLAMA_API_KEY"] = self._key
        self._process = subprocess.Popen(
            args, env=env, cwd=executable.parent,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._release_job = None
        try:
            self._release_job = _keep_with_worker(self._process)
            start = time.monotonic()
            while True:
                if self._process.poll() is not None or time.monotonic() - start > 90:
                    raise RuntimeError(f"Could not start {executable.name}, exit {self._process.returncode}")
                try:
                    if self._request("/health").get("status") == "ok":
                        break
                except (ConnectionError, OSError):
                    self._conn.close()
                time.sleep(0.1)
            self.marker = self._request("/props").get("media_marker") if self.visual else None
            tokens = self._request("/tokenize", {"content": _prompt("test") if self.visual else "test", "parse_special": True,
                                                 "add_special": True})["tokens"]
            if self.visual and (tokens[-2:] != [248046, 248077] or not self.marker):
                raise RuntimeError("WeMM tokenization or media markers incompatible with this runtime")
            if not self.visual and tokens[-1] != 151643:
                raise RuntimeError("Qwen3 missing embedding EOS")
            atexit.register(self.close)
        except BaseException:
            self.close()
            raise

    def close(self):
        atexit.unregister(self.close)
        self._conn.close()
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        if self._release_job:
            self._release_job()
            self._release_job = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _request(self, path, data=None):
        if self._process.poll() is not None:
            raise RuntimeError(f"本地嵌入进程已退出（{self._process.returncode}）。")
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
        # Decoding a large document can outlast llama.cpp's keep-alive timeout.
        for attempt in range(2):
            try:
                self._conn.request("POST" if data is not None else "GET", path, body=body, headers={
                    "Content-Type": "application/json", "Authorization": "Bearer " + self._key,
                })
                response = self._conn.getresponse()
                raw = response.read()
                break
            except (RemoteDisconnected, BrokenPipeError, ConnectionResetError):
                self._conn.close()
                if attempt or self._process.poll() is not None:
                    raise
        if path == "/health" and response.status == 503:
            return {}
        if response.status != 200:
            # Do not echo server details, which can contain document content.
            raise RuntimeError(f"本地模型 {path} 返回 HTTP {response.status}，请检查分块大小或图片格式。")
        return json.loads(raw)

    def _batch(self, items):
        if not items:
            return np.empty((0, self.dimensions), dtype=np.float32)
        result = self._request("/v1/embeddings", {"input": items, "embd_normalize": -1})
        rows = sorted(result["data"], key=lambda r: r["index"])
        if [row["index"] for row in rows] != list(range(len(items))):
            raise ValueError("本地模型返回的向量顺序有误。")
        vectors = np.asarray([row["embedding"] for row in rows], dtype=np.float32)
        lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
        if vectors.shape != (len(items), self.dimensions) or not (np.isfinite(lengths) & (lengths > 0)).all():
            raise ValueError(f"本地模型返回无效向量 {vectors.shape}。")
        self.total_tokens += result.get("usage", {}).get("prompt_tokens", 0)
        return vectors / lengths

    def encode(self, texts, query=False):
        """The official WeMM GGUF prompt is symmetric for search queries and documents."""
        texts = [texts] if isinstance(texts, str) else list(texts)
        output = np.empty((len(texts), self.dimensions), dtype=np.float32)
        for i in range(0, len(texts), self.batch_size):
            prompts = [_prompt(text) for text in texts[i:i+self.batch_size]]
            output[i:i+len(prompts)] = self._batch(prompts)
        return output

    def encode_images(self, paths):
        return self.encode_pairs(paths, None)

    def encode_pairs(self, paths, texts):
        """Encode each picture together with optional text, not an average of two vectors."""
        if not self.visual:
            raise ValueError("Qwen3-Embedding is text only")
        paths = [paths] if isinstance(paths, (str, bytes, Path)) else list(paths)
        if texts is None:
            texts = [""] * len(paths)
        texts = [texts] if isinstance(texts, str) else list(texts)
        if len(paths) != len(texts):
            raise ValueError("Supply one caption per image")
        n = min(self.parallel, self.batch_size)
        output = np.empty((len(paths), self.dimensions), dtype=np.float32)
        for i in range(0, len(paths), n):
            prompts = [
                {"prompt_string": _prompt(self.marker + text),
                 "multimodal_data": [_prepare_image(path, self.image_tokens)]}
                for path, text in zip(paths[i:i+n], texts[i:i+n])
            ]
            output[i:i+len(prompts)] = self._batch(prompts)
        return output


class Qwen4B(Wemm):
    """Text-only GGUF adapter sharing the loopback transport and vector validation."""
    dimensions = 2560
    visual = False

    def encode(self, texts, query=False):
        from search import QUERY_INSTRUCTION
        texts = [texts] if isinstance(texts, str) else list(texts)
        prompts = [f"Instruct: {QUERY_INSTRUCTION}\nQuery: {t}" if query else t for t in texts]
        return np.vstack([self._batch(prompts[i:i+self.batch_size])
                          for i in range(0,len(prompts),self.batch_size)])
