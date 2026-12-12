"""HTTP adapters for configured providers and public web snapshots."""

import base64
from collections import defaultdict
import http.client
import io
import ipaddress
import json
import math
import os
import re
import socket
import time
from urllib.parse import quote, urlencode, urljoin, urlsplit
import uuid
from zipfile import BadZipFile, ZipFile

from kb_privacy import redact_callbacks


USER_AGENT = "DSH-Knowledge/1"
WEB_LIMIT = 5 * 1024 * 1024
RESULT_LIMIT = 64 * 1024 * 1024
MAX_TEXT_BYTES = 6 * 1024 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
REMOTE_PDF_KINDS = {
    "open-mineru": "http://127.0.0.1:8000",
    "paddleocr-vl": "https://paddleocr.aistudio-app.com",
    "mineru": "https://mineru.net",
    "doc2x": "https://v2.doc2x.noedgeai.com",
    "mistral-ocr": "https://api.mistral.ai",
}
PDF_KIND_ALIASES = {"paddleocr": "paddleocr-vl", "mistral": "mistral-ocr"}


class ServiceError(ValueError):
    def __init__(self, method, status):
        self.status = status
        super().__init__(f"服务调用失败（{method}，HTTP {status}）。")


def _url(url):
    if not isinstance(url, str) or not url.strip() or len(url) > 8192 or re.search(r"[\x00-\x20\\]", url):
        raise ValueError("请输入有效的 HTTP 或 HTTPS 地址。")
    target = urlsplit(url)
    if target.scheme not in {"http", "https"} or not target.hostname or target.username is not None or target.password is not None:
        raise ValueError("地址只能使用不含用户名和密码的 HTTP 或 HTTPS URL。")
    if target.port is not None and not 1 <= target.port <= 65535:
        raise ValueError("服务端口无效。")
    return target


def _origin(url):
    target = _url(url)
    return (target.scheme, target.hostname.lower(), target.port or (443 if target.scheme == "https" else 80))


def _public_addresses(host, port):
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise ValueError("无法解析网页或文件下载地址。") from error
    addresses = set()
    for _, _, _, _, address in answers:
        ip = ipaddress.ip_address(address[0])
        # Refuse mixed public/private DNS replies as well as individual private addresses.
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError("网页和跨服务下载仅允许访问公开网络地址。")
        addresses.add(ip)
    if not addresses:
        raise ValueError("地址没有可用的公开 IP。")
    return [str(address) for address in sorted(addresses, key=lambda item: (item.version, int(item)))]


def _pinned_connector(addresses):
    def connect(address, timeout, source_address):
        for ip in addresses:
            try:
                return socket.create_connection((ip, address[1]), timeout, source_address)
            except OSError:
                continue
        raise OSError("无法连接公开网络地址。")

    return connect


def _request(url, *, method="GET", data=None, headers=None, limit=RESULT_LIMIT,
             public_only=False, timeout=19):
    target = _url(url)
    host = target.hostname.encode("idna").decode("ascii")
    port = target.port or (443 if target.scheme == "https" else 80)
    class_ = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    connection = class_(host, port=port, timeout=timeout)
    if public_only:
        connection._create_connection = _pinned_connector(_public_addresses(host, port))
    request_path = quote(target.path or "/", safe="/%:@!$&'()*+,;=-._~[]")
    if target.query:
        request_path += "?" + quote(target.query, safe="%/?:@!$&'()*+,;=-._~[]")
    actual_headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **(headers or {})}
    try:
        connection.request(method, request_path, body=data, headers=actual_headers)
        with connection.getresponse() as response:
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            if response.status in REDIRECTS:
                return response.status, response_headers, b""
            if not 200 <= response.status < 300:
                raise ServiceError(method, response.status)
            content_length = response_headers.get("content-length", "")
            if content_length.isdigit() and int(content_length) > limit:
                raise ValueError("服务响应体超过大小限制。")
            body = response.read(limit + 1)
            if len(body) > limit:
                raise ValueError("服务响应体超过大小限制。")
            return response.status, response_headers, body
    except (OSError, http.client.HTTPException) as error:
        raise ValueError("请求服务失败或响应超时。") from error
    finally:
        connection.close()


def _json(body):
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("服务返回的 JSON 格式无效。")
    return payload


def _identifier(value):
    if not isinstance(value, str) or not value or len(value) > 350:
        raise ValueError("服务返回的任务标识无效。")
    return quote(value, safe="")


def _page_number(index, fallback):
    return index + 1 if type(index) is int and index >= 0 else fallback


def fetch_web(url):
    """Save a textual snapshot of publicly reachable HTTP and HTTPS pages."""
    from kb_adapters import _decode, html_text

    original_url = url
    for _ in range(6):
        status, headers, data = _request(url, limit=WEB_LIMIT, public_only=True, timeout=12)
        if status in REDIRECTS:
            location = headers.get("location")
            if not location:
                break
            url = urljoin(url, location)
            continue
        content_type = headers.get("content-type", "")
        mime = content_type.partition(";")[0].strip().lower()
        if mime and mime not in {"text/html", "application/xhtml+xml", "text/plain", "text/markdown"}:
            raise ValueError("网址需指向网页或纯文本。PDF 和 Office 文件请作为文件导入。")
        if headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
            raise ValueError("网址返回了不支持的压缩格式。")
        match = re.search(r"charset\s*=\s*[\"']?([\w-]+)", content_type, re.I)
        try:
            text = data.decode(match.group(1)) if match else _decode(data)
        except (LookupError, UnicodeError):
            text = _decode(data)
        title, body = ("", text.strip()) if mime in {"text/plain", "text/markdown"} else html_text(text)
        if not body:
            raise ValueError("网页未返回可索引的文字。")
        return title or _url(original_url).hostname, body
    raise ValueError("网页重定向过多或缺少有效目的地址。")


class _Service:
    def __init__(self, settings, *, default_url=None, key_required=False):
        self.settings = settings
        configured = settings.get("baseUrl") or default_url or ""
        if not isinstance(configured, str):
            raise ValueError("服务基础地址无效。")
        self.base = configured.strip().rstrip("/")
        target = _url(self.base)
        if target.query or target.fragment:
            raise ValueError("服务基础地址不可包含查询参数或锚点。")
        self.origin = _origin(self.base)
        key_name = settings.get("apiKeyEnv")
        if key_name and (not isinstance(key_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,80}", key_name)):
            raise ValueError("凭据环境变量名无效。")
        key = os.environ.get(key_name, "") if key_name else ""
        if (key_name or key_required) and not key:
            raise ValueError(f"请配置服务凭据环境变量 {key_name or 'apiKeyEnv'}。")
        if key and self.origin[0] == "http" and self.origin[1] not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("带凭据的远程服务需要 HTTPS。")
        self.headers = {"Authorization": "Bearer " + key} if key else {}

    def request_json(self, path, data=None):
        path = self.base + path
        method = "GET" if data is None else "POST"
        heads = {"Accept": "application/json", **self.headers}
        payload = None if data is None else json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        if payload is not None:
            heads["Content-Type"] = "application/json"
        status, _, body = _request(path, method=method, data=payload, headers=heads, limit=MAX_TEXT_BYTES, timeout=35)
        if status in REDIRECTS:
            raise ValueError("服务接口发生重定向，请更新服务基础地址。")
        return _json(body)

    def multipart(self, path, fields, file_field, file_path, content):
        boundary = "dsh-" + uuid.uuid4().hex
        parts = []
        for key, value in fields.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
        name = re.sub(r'["\x00-\x1f]', "_", file_path.name)
        parts.extend([
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{name}"\r\n'
            f'Content-Type: application/pdf\r\n\r\n'.encode("utf-8"),
            content, f"\r\n--{boundary}--\r\n".encode(),
        ])
        status, _, body = _request(
            self.base + path, method="POST", data=b"".join(parts), timeout=55,
            headers={**self.headers, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        if status in REDIRECTS:
            raise ValueError("服务上传接口发生重定向，请更新服务基础地址。")
        return body

    def transfer(self, location, *, method="GET", content=None, headers=None, authenticated=False):
        if not isinstance(location, str) or not location:
            raise ValueError("服务未返回有效的传输地址。")
        url = urljoin(self.base + "/", location)
        may_send_key = authenticated
        for _ in range(6):
            same_origin = _origin(url) == self.origin
            may_send_key = may_send_key and same_origin
            heads = dict(self.headers) if may_send_key else {}
            for key, value in (headers or {}).items():
                if str(key).lower() not in {"host", "authorization", "cookie", "content-length", "transfer-encoding", "connection"}:
                    heads[key] = value
            status, reply, data = _request(
                url, method=method, data=content, headers=heads, timeout=38, public_only=not same_origin,
            )
            if status not in REDIRECTS:
                return data
            if method != "GET" or not reply.get("location"):
                break
            url = urljoin(url, reply["location"])
        raise ValueError("服务传输地址发生无效重定向。")

    def endpoint(self, path):
        # An explicit API prefix is significant for gateways such as /v1beta/openai.
        prefix = urlsplit(self.base).path.rstrip("/")
        if prefix.endswith(path):
            return ""
        return path if prefix else "/v1" + path


def _poll(check, select, *, seconds=85):
    deadline = time.monotonic() + seconds
    for step in range(90):
        result = check()
        decision, value = select(result)
        if decision == "done":
            return value
        if decision == "failed":
            raise ValueError("外部文档解析任务失败。")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(1.3 + step / 8, 3.0, remaining))
    raise ValueError("等待外部文档解析任务超时。")


def _package_pages(data):
    if data.startswith(b"PK\x03\x04"):
        try:
            with ZipFile(io.BytesIO(data)) as package:
                infos = package.infolist()
                if len(infos) > 12_000:
                    raise ValueError("解析包文件过多。")
                markdown = [item for item in infos if item.filename.lower().endswith(".md") and item.file_size <= MAX_TEXT_BYTES]
                content_list = [item for item in infos if item.filename.endswith(("_content_list.json", "structured_content.json"))
                                and item.file_size <= MAX_TEXT_BYTES]
                if content_list:
                    try:
                        data_list = json.loads(package.read(content_list[0]))
                    except (ValueError, UnicodeError):
                        data_list = None
                    by_page = defaultdict(list)
                    for block in data_list if isinstance(data_list, list) else []:
                        if not isinstance(block, dict) or type(block.get("page_idx")) is not int or block["page_idx"] < 0:
                            continue
                        text = block.get("text") or block.get("table_body") or block.get("equation")
                        if isinstance(text, str) and text.strip():
                            by_page[block["page_idx"] + 1].append(text.strip())
                        for field in ("img_caption", "table_caption", "table_footnote"):
                            value = block.get(field)
                            if isinstance(value, list):
                                by_page[block["page_idx"] + 1].extend(x for x in value if isinstance(x, str) and x.strip())
                    if by_page:
                        return [(page, "\n\n".join(by_page[page])) for page in sorted(by_page)]
                if not markdown:
                    raise ValueError("解析包未包含 Markdown 文档。")
                markdown.sort(key=lambda entry: (entry.filename.rsplit("/", 1)[-1].lower() not in {"full.md", "markdown.md"}, entry.filename))
                data = package.read(markdown[0])
        except BadZipFile as error:
            raise ValueError("解析服务返回了损坏的 ZIP 文件。") from error
    if len(data) > MAX_TEXT_BYTES or not data.strip():
        raise ValueError("解析服务输出为空或过长。")
    return [(None, data.decode("utf-8-sig"))]


def _mineru(service, path, content):
    from hashlib import sha256

    # Vendor batch protocol: reserve an upload URL, send bytes, then poll by batch id.
    data_id = sha256(content).hexdigest()[:24]
    task = service.request_json("/api/v4/file-urls/batch", {
        "files": [{"name": path.name, "data_id": data_id}],
        "model_version": service.settings.get("model") or "vlm",
    })
    if task.get("code") != 0:
        raise ValueError("MinerU 无法创建上传任务。")
    data = task["data"]
    batch = _identifier(data["batch_id"])
    service.transfer(data["file_urls"][0], method="PUT", content=content)

    def select(payload):
        if payload.get("code") != 0:
            return "failed", None
        rows = payload.get("data", {}).get("extract_result") or []
        row = next((item for item in rows if item.get("data_id") == data_id), rows[0] if rows else {})
        if row.get("state") == "done":
            return "done", row.get("full_zip_url")
        return ("failed", None) if row.get("state") in {"failed", "error"} else ("wait", None)

    return _package_pages(service.transfer(_poll(lambda: service.request_json(f"/api/v4/extract-results/batch/{batch}"), select)))


def _doc2x(service, path, content):
    del path
    options = {"model": service.settings["model"]} if service.settings.get("model") else {}
    task = service.request_json("/api/v2/parse/preupload", options)
    if task.get("code") != "success":
        raise ValueError("Doc2X 无法创建上传任务。")
    raw_id = task["data"]["uid"]
    suffix = "?" + urlencode({"uid": raw_id})
    service.transfer(task["data"]["url"], method="PUT", content=content)

    def select(payload):
        data = payload.get("data") or {}
        if payload.get("code") != "success" or data.get("status") == "failed":
            return "failed", None
        return ("done", data) if data.get("status") == "success" else ("wait", None)

    parsed = _poll(lambda: service.request_json("/api/v2/parse/status" + suffix), select)
    pages = parsed.get("result", {}).get("pages") or []
    if pages and all(isinstance(page.get("md"), str) and page["md"].strip() for page in pages):
        return sorted((_page_number(page.get("page_idx"), index), page["md"])
                      for index, page in enumerate(pages, 1))
    exported = service.request_json("/api/v2/convert/parse", {"uid": raw_id, "to": "md", "formula_mode": "normal"})
    choice, data = select(exported)
    if choice == "failed":
        raise ValueError("Doc2X 无法导出 Markdown。")
    if choice != "done":
        data = _poll(lambda: service.request_json("/api/v2/convert/parse/result" + suffix), select)
    return _package_pages(service.transfer(data["url"]))


def _mistral(service, path, content):
    del path
    encoded = base64.b64encode(content).decode("ascii")
    payload = service.request_json(service.endpoint("/ocr"), {
        "model": service.settings.get("model") or "mistral-ocr-latest",
        "document": {"type": "document_url", "document_url": "data:application/pdf;base64," + encoded},
        "table_format": "markdown",
    })
    result = []
    for index, page in enumerate(payload.get("pages") or [], 1):
        text = page.get("markdown") or ""
        for table in page.get("tables") or []:
            marker = f"[{table.get('id')}]({table.get('id')})"
            table_text = table.get("content") or ""
            text = text.replace(marker, table_text) if marker in text else f"{text}\n\n{table_text}"
        result.append((_page_number(page.get("index"), index), text))
    return sorted(result)


def _paddleocr(service, path, content):
    jobs_path = "/api/v2/ocr/jobs"
    job = _json(service.multipart(jobs_path, {
        "model": service.settings.get("model") or "PaddleOCR-VL-1.6",
        "optionalPayload": "{}",
    }, "file", path, content))
    job_id = _identifier((job.get("data") or job).get("jobId"))

    def select(payload):
        value = payload.get("data") or payload
        state = value.get("state")
        if state == "done":
            return "done", (value.get("resultUrl") or {}).get("jsonUrl")
        return ("failed", None) if state == "failed" else ("wait", None)

    data = service.transfer(_poll(lambda: service.request_json(f"{jobs_path}/{job_id}"), select))
    texts = []
    for line in data.splitlines():
        if not line.strip():
            continue
        row = _json(line)
        for page in (row.get("result") or {}).get("layoutParsingResults") or []:
            texts.append((len(texts) + 1, (page.get("markdown") or {}).get("text") or ""))
    return texts


def _open_mineru_tasks(service, path, content):
    task = service.request_json("/v1/tasks", {
        "files": [{"file_name": path.name, "bytes": len(content), "page_range": "all"}],
        "output_formats": ["default"],
    })
    task_id = _identifier(task.get("task_id"))
    uploaded = False

    def select(state):
        nonlocal uploaded
        file = (state.get("files") or [{}])[0]
        status = file.get("status")
        if status == "waiting-file" and file.get("upload") and not uploaded:
            upload = file["upload"]
            service.transfer(upload["url"], method="PUT", content=content, headers=upload.get("headers"), authenticated=True)
            uploaded = True
        if status == "completed" and state.get("status") == "completed":
            return "done", file.get("result_url")
        failed = {"failed", "canceled", "partial"}
        return ("failed", None) if status in failed or state.get("status") in failed else ("wait", None)

    # The creation response may already include the reserved upload URL.
    decision, value = select(task)
    if decision == "failed":
        raise ValueError("Open MinerU 无法创建任务。")
    if decision != "done":
        value = _poll(lambda: service.request_json(f"/v1/tasks/{task_id}"), select)
    return _package_pages(service.transfer(value, authenticated=True))


def _open_mineru_jobs(service, path, content):
    upload = service.request_json("/v1/uploads", {
        "filename": path.name, "bytes": len(content), "mime_type": "application/pdf", "purpose": "parse",
    })
    if upload.get("status") != "completed":
        if upload.get("upload_method") != "PUT":
            raise ValueError("Open MinerU 上传方式无效。")
        service.transfer(upload["upload_url"], method="PUT", content=content, headers=upload.get("upload_headers"), authenticated=True)
        upload = service.request_json("/v1/uploads/" + _identifier(upload["id"]) + "/complete", {})
    file_id = (upload.get("file") or {}).get("id")
    _identifier(file_id)
    task = service.request_json("/v1/parse/jobs", {
        "files": [{"source": {"type": "file_id", "file_id": file_id}, "page_range": "all"}],
        "output_formats": ["markdown"],
    })
    task_id = _identifier(task.get("job_id"))

    def select(state):
        status = state.get("status")
        file = (state.get("files") or [{}])[0]
        if status == "completed" and file.get("status") == "completed":
            return "done", _identifier(((file.get("output_files") or {}).get("markdown") or {}).get("file_id"))
        return ("failed", None) if status in {"failed", "canceled", "partial"} or file.get("status") == "failed" else ("wait", None)

    result_id = _poll(lambda: service.request_json(f"/v1/parse/jobs/{task_id}"), select)
    return _package_pages(service.transfer(f"{service.base}/v1/files/{result_id}/content", authenticated=True))


def _open_mineru_protocol(service):
    try:
        health = service.request_json("/v1/health")
    except ServiceError as error:
        if error.status != 404:
            raise
        health = service.request_json("/health")
        if health.get("status") != "healthy":
            raise ValueError("Open MinerU 健康检查未通过。")
        return "legacy"
    if health.get("status") != "ok":
        raise ValueError("Open MinerU 健康检查未通过。")
    features = health.get("features") or {}
    if "upload" in features.get("sources", []) and "default" in features.get("task_output_formats", []):
        return "tasks"
    if "file_id" in features.get("sources", []) and "markdown" in features.get("output_formats", []):
        return "jobs"
    raise ValueError("Open MinerU 未启用受支持的文档解析协议。")


def _open_mineru(service, path, content):
    protocol = _open_mineru_protocol(service)
    if protocol == "tasks":
        return _open_mineru_tasks(service, path, content)
    if protocol == "jobs":
        return _open_mineru_jobs(service, path, content)
    return _package_pages(service.multipart(
        "/file_parse", {"return_md": "true", "response_format_zip": "true"}, "files", path, content,
    ))


def _pdf_service(processor):
    requested = processor.get("kind")
    kind = PDF_KIND_ALIASES.get(requested, requested)
    if kind not in REMOTE_PDF_KINDS:
        raise ValueError("无法识别文档解析服务。")
    return kind, _Service(processor, default_url=REMOTE_PDF_KINDS[kind], key_required=kind != "open-mineru")


def probe_pdf_remote(processor):
    kind, service = _pdf_service(processor)
    if kind == "open-mineru":
        protocol = _open_mineru_protocol(service)
        return {"ready": True, "kind": kind, "verified": "connection", "protocol": protocol,
                "details": "Open MinerU 健康检查通过。"}
    return {"ready": True, "kind": kind, "verified": "configuration",
            "details": "服务地址和凭据配置有效，可导入样本文档确认服务。"}


def parse_pdf_remote(path, content, processor):
    kind, service = _pdf_service(processor)
    handlers = {
        "mineru": _mineru, "doc2x": _doc2x, "mistral-ocr": _mistral,
        "paddleocr-vl": _paddleocr, "open-mineru": _open_mineru,
    }
    try:
        result = handlers[kind](service, path, content)
    except (KeyError, IndexError, TypeError, AttributeError) as error:
        raise ValueError("文档解析服务返回的数据结构不完整。") from error
    if not any(isinstance(text, str) and text.strip() for _, text in result):
        raise ValueError("文档解析服务未返回可索引的文字。")
    return result


def remote_embed(texts, provider):
    if not texts:
        return []
    service = _Service(provider)
    model = provider.get("model")
    if not model:
        raise ValueError("请选择自定义嵌入模型的 ID。")
    dimensions = provider.get("dimensions")
    result = []
    width = None
    for start in range(0, len(texts), 32):
        batch = [redact_callbacks(text) for text in texts[start:start + 32]]
        payload = {"input": batch, "model": model, "encoding_format": "float"}
        if provider.get("sendDimensions") and type(dimensions) is int and dimensions > 0:
            payload["dimensions"] = dimensions
        body = service.request_json(service.endpoint("/embeddings"), payload)
        entries = body.get("data")
        if not isinstance(entries, list) or len(entries) != len(batch):
            raise ValueError("嵌入服务未返回与文本数量匹配的向量。")
        vectors = [None] * len(batch)
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError("嵌入服务返回了非法向量。")
            index, vector = item.get("index"), item.get("embedding")
            if type(index) is not int or not 0 <= index < len(vectors) or vectors[index] is not None:
                raise ValueError("嵌入服务返回了非法向量序号。")
            if not isinstance(vector, list) or not 0 < len(vector) <= 32768 or not all(
                type(value) in {int, float} and math.isfinite(value) for value in vector
            ):
                raise ValueError("嵌入服务返回了非法向量。")
            width = width or len(vector)
            if len(vector) != width or (dimensions and len(vector) != dimensions):
                raise ValueError("嵌入服务返回的向量维度与预期不符。")
            vectors[index] = [float(value) for value in vector]
        result.extend(vectors)
    return result


def rerank(query, texts, provider):
    if not texts:
        return []
    service = _Service(provider)
    model = provider.get("model")
    if not model:
        raise ValueError("请选择重排模型的 ID。")
    payload = service.request_json(service.endpoint("/rerank"), {
        "model": model, "query": redact_callbacks(query),
        "documents": [redact_callbacks(text) for text in texts], "top_n": len(texts),
    })
    entries = payload.get("results")
    if not isinstance(entries, list) or not entries:
        raise ValueError("重排服务未返回候选结果。")
    scores, seen = [], set()
    for row in entries:
        if not isinstance(row, dict):
            raise ValueError("重排服务返回了非法结果。")
        index, score = row.get("index"), row.get("relevance_score", row.get("score"))
        if type(index) is not int or not 0 <= index < len(texts) or index in seen:
            raise ValueError("重排服务返回了非法候选序号。")
        if type(score) not in {float, int} or not math.isfinite(score):
            raise ValueError("重排服务返回了非法相关性分数。")
        scores.append((index, float(score)))
        seen.add(index)
    return sorted(scores, key=lambda item: (-item[1], item[0]))
