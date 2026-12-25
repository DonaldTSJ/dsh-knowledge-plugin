"""Exercise the bundle in an isolated DSH profile against synthetic documents."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, urlencode, urlsplit


ROOT = Path(__file__).resolve().parents[2]
TEST_WORKSPACE = Path(os.environ.get("DSH_KB_TEST_WORKSPACE") or os.environ.get("DSH_KB_WORKSPACE")
                      or (ROOT if (ROOT / "models").is_dir() else
                          Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh") / "knowledge")).resolve()
MODEL = TEST_WORKSPACE / "models" / "Qwen3-Embedding-0.6B-ONNX"
ELECTRON = Path(os.environ.get("DSH_KB_TEST_EXE") or "DeepSeek Harness.exe").resolve()
CLI = ELECTRON.parent / "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
APP = "/dsh-knowledge-base"
TOKEN_PATTERN = re.compile(r"(?i)(token=)[^\s&\"']+")


def seed_legacy(workspace):
    library = workspace / ".dsh-knowledge/index.sqlite"
    library.parent.mkdir()
    content = "早期档案包含风险观察窗口为三十分钟的演练。"
    outside = workspace / "legacy.md"
    outside.write_text(content, encoding="utf-8")
    fingerprint = hashlib.sha256(b"qwen3-embedding-0.6b-q8-last-token-l2-chunk-256-32-v1")
    for relative in ("onnx/model_quantized.onnx", "tokenizer.json"):
        with (MODEL / relative).open("rb") as source:
            fingerprint.update(hashlib.file_digest(source, "sha256").digest())
    with sqlite3.connect(library) as db:
        db.executescript("""
            CREATE TABLE index_settings(singleton INTEGER PRIMARY KEY, fingerprint TEXT, dimensions INTEGER);
            CREATE TABLE documents(path TEXT PRIMARY KEY, digest TEXT);
            CREATE TABLE chunks(path TEXT, number INTEGER, page INTEGER, text TEXT, embedding BLOB,
                                PRIMARY KEY (path, number));
        """)
        db.execute("INSERT INTO index_settings VALUES (1, ?, 1024)", (fingerprint.hexdigest(),))
        db.execute("INSERT INTO documents VALUES (?, ?)",
                   (outside.name, hashlib.sha256(outside.read_bytes()).hexdigest()))
        vector = struct.pack("<f", 1) + bytes(4 * 1023)
        db.execute("INSERT INTO chunks VALUES (?, 1, NULL, ?, ?)", (outside.name, content, vector))
    return library, hashlib.sha256(library.read_bytes()).digest()


class Harness:
    def __init__(self, patch, profile):
        # Exercise the installed bundle without sharing the desktop's sessions,
        # credentials, workspaces or home-level settings with a test host.
        if profile == "desktop":
            raise ValueError("Use a dedicated test profile")
        home = patch.parent / ".test-home"
        src = Path(os.environ.get("DSH_KB_TEST_HOME") or Path.home() / ".dsh") / "profiles" / profile
        dst = home / "profiles" / profile
        dst.mkdir(parents=True, exist_ok=True)
        for file in ("package.json", "cordis.yml", "cordis.patch.yml"):
            shutil.copy2(src / file, dst / file)
        plugin = Path("node_modules/dsh-knowledge-plugin")
        shutil.copytree(src / plugin, dst / plugin, dirs_exist_ok=True)
        # Reproduce the desktop registration order without copying daily settings or data.
        manifest = json.loads((dst / 'package.json').read_text(encoding='utf8'))
        # Optional side-by-side visual check. Only the release files of the test
        # profile's theme are needed, never its node_modules or desktop settings.
        if 'dsh-hs-theme' in manifest['dsh']['profile']['bundles']:
            theme = Path('node_modules/dsh-hs-theme')
            for name in ('package.json','index.js','client.js','cordis.patch.yml','assets'):
                origin, target = src / theme / name, dst / theme / name
                target.parent.mkdir(exist_ok=True,parents=True)
                if origin.is_dir():
                    shutil.copytree(origin,target,dirs_exist_ok=True)
                else:
                    shutil.copy2(origin,target)
        companion = os.environ.get('DSH_KB_TEST_COMPANION', '')
        if companion and (not re.fullmatch(r'[a-z0-9][a-z0-9._-]*', companion)
                          or companion not in manifest['dsh']['profile']['bundles']):
            raise ValueError('Expected the companion package in the isolated test profile')
        self.with_companion = bool(companion)
        if self.with_companion:
            other = Path('node_modules') / companion
            (dst / other).mkdir(exist_ok=True)
            for file in ('package.json', 'cordis.patch.yml'):
                shutil.copy2(src / other / file, dst / other / file)
            shutil.copytree(src / other / 'lib', dst / other / 'lib', dirs_exist_ok=True)
        env = {**os.environ, "ELECTRON_RUN_AS_NODE": "1", "DSH_HOME": str(home)}
        for name in ("DSH_KB_WORKSPACE", "DSH_KB_PYTHON"):
            env.pop(name, None)
        self.child = subprocess.Popen([
            str(ELECTRON), "--expose-internals", str(CLI), "--profile", profile, "--patch", str(patch),
            "--host", "127.0.0.1", "--port", "0", "--no-open",
        ], creationflags=subprocess.CREATE_NO_WINDOW, env=env, cwd=patch.parent,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        messages = self.messages = queue.Queue()

        def read_messages():
            for line in self.child.stdout:
                messages.put(re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip())

        self.reader = threading.Thread(target=read_messages, daemon=True)
        self.reader.start()
        deadline = time.monotonic() + 45
        lines = []
        while time.monotonic() < deadline:
            try:
                line = messages.get(timeout=0.25)
            except queue.Empty:
                if self.child.poll() is not None:
                    break
                continue
            lines.append(TOKEN_PATTERN.sub(r"\1[redacted]", line))
            match = re.search(r"http://127\.0\.0\.1:\d+/\?[^\s\"'<>]+", line)
            if match:
                url = urlsplit(match.group())
                self.port = url.port
                self.token = parse_qs(url.query)["token"][0]
                try:
                    status, self.cookie, _ = self.http("GET", "/?token=" + quote(self.token, safe=""),
                                                      anonymous=True)
                    assert status == 303 and self.cookie
                    self.cookie = self.cookie.partition(";")[0]
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        status, _, _ = self.http("POST", APP + "/rpc", b'{"action":"catalog"}', anonymous=True)
                        if status in (401, 403):
                            break
                        time.sleep(0.2)
                    else:
                        while not messages.empty():
                            lines.append(TOKEN_PATTERN.sub(r"\1[redacted]", messages.get_nowait()))
                        raise RuntimeError(f"Knowledge route did not activate (HTTP {status}).\n"
                                           + "\n".join(lines[-24:]))
                except Exception:
                    self.close()
                    raise
                return
        self.close()
        raise RuntimeError("DSH test host did not start.\n" + "\n".join(lines[-24:]))

    def close(self):
        if self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=7)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.reader.join(timeout=3)
        self.child.stdout.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def http(self, method, endpoint, body=None, content_type="application/json", anonymous=False):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        headers = {"Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "same-origin",
                   "Content-Type": content_type}
        if not anonymous:
            headers["Cookie"] = self.cookie
        try:
            connection.request(method, endpoint, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.getheader("Set-Cookie"), response.read()
        finally:
            connection.close()

    def request(self, endpoint, data, expected=200, content_type="application/json"):
        status, _, response = self.http("POST", APP + endpoint, data, content_type)
        assert status == expected, (endpoint, expected, status, response[:800])
        return json.loads(response)

    def rpc(self, action, *, expected=200, **values):
        return self.request("/rpc", json.dumps({"action": action, **values}, ensure_ascii=False).encode(),
                            expected)

    def upload(self, library, name, contents, **values):
        query = urlencode({"libraryId": library, "name": name, **values})
        return self.request("/upload?" + query, contents.encode(), content_type="application/octet-stream")


def run(profile):
    with tempfile.TemporaryDirectory(prefix="dsh-kb-parity-") as scratch:
        workspace = Path(scratch)
        legacy, before = seed_legacy(workspace)
        patch = workspace / "fixture.yml"
        patch.write_text(
            f"- id: local-knowledge\n  config:\n    workspace: '{workspace.as_posix()}'\n"
            f"    model: '{MODEL.as_posix()}'\n    python: '{Path(sys.executable).as_posix()}'\n",
            encoding="utf-8",
        )
        with Harness(patch, profile) as host:
            assert host.http("POST", APP + "/rpc", b'{"action":"catalog"}', anonymous=True)[0] in (401, 403)
            catalog = host.rpc("catalog")
            assert any(item["id"] == "default" for item in catalog["libraries"])
            assert len(host.rpc("sources", libraryId="default")["sources"]) == 1
            assert hashlib.sha256(legacy.read_bytes()).digest() == before

            group = host.rpc("group_create", name="风控")["group"]["id"]
            settings = {"embedding": {"kind": "none"}, "chunkStrategy": "separator",
                        "separator": "\\n\\n", "chunkSize": 1024, "chunkOverlap": 200}
            first = host.rpc("library_create", name="交割规则", groupId=group, settings=settings)["library"]["id"]
            second = host.rpc("library_create", name="资料隔离", settings=settings)["library"]["id"]
            live = host.upload(first, "规则.md", "# 现金交割\n合约结算差额以现金支付。", relativePath="组合/规则.md")
            other = host.upload(second, "股票交割.txt", "实物交割规则是交付标的证券。")
            assert live["sourceId"] and other["sourceId"]
            duplicate = host.upload(first, "规则.md", "# 现金交割\n合约结算差额以现金支付。",
                                    relativePath="组合/规则.md")
            assert duplicate["unchanged"]
            material = host.rpc("source_get", libraryId=first, sourceId=live["sourceId"])
            assert "现金交割" in material["text"] and material["chunks"]
            raw_route = APP + "/source?" + urlencode({"libraryId": first, "sourceId": live["sourceId"]})
            status, _, original = host.http("GET", raw_route)
            assert status == 200 and "现金交割" in original.decode()

            note = host.rpc("note_import", libraryId=first, name="保证金提醒", text="日终刷新保证金比例。")
            assert note["sourceId"]
            request = {"query": "现金交割", "topK": 3, "libraryId": first}
            hits = host.rpc("recall", **request)["results"]
            assert hits and hits[0]["sourceId"] == live["sourceId"]
            assert all(hit["libraryId"] == first for hit in hits)
            assert host.rpc("history", libraryId=first)["history"][0]["query"] == "现金交割"
            host.rpc("history_delete", libraryId=first, query="现金交割")
            assert not host.rpc("history", libraryId=first)["history"]
            assert not host.rpc("scope_get", type="session", id="fixture").get("bound")
            host.rpc("scope_set", type="session", id="fixture", libraryIds=[first])
            assert host.rpc("scope_get", type="session", id="fixture")["libraryIds"] == [first]
            assert isinstance(host.rpc("context")["sessions"], list)
            host.rpc("source_reindex", libraryId=first, sourceId=live["sourceId"])
            host.rpc("source_delete", libraryId=first, sourceId=note["sourceId"])

            backup = host.rpc("backup_export", path="fixture-backup.zip")
            assert (workspace / "fixture-backup.zip").is_file(), backup
            host.rpc("backup_restore", path="fixture-backup.zip")
            assert len(host.rpc("catalog")["libraries"]) > 3
            print("DSH API: security, migration, libraries, sources, recall, history, bindings, backup pass.")
        with Harness(patch, profile) as host:
            assert host.rpc("recall", **request)["results"][0]["sourceId"] == live["sourceId"]
            assert hashlib.sha256(legacy.read_bytes()).digest() == before
            print("DSH API: recall persisted across restart; legacy database unchanged.")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "knowledge-parity-check")
