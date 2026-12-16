import json
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QFile, QIODevice, QUrl
from PySide6.QtNetwork import (
    QHttpMultiPart, QHttpPart, QNetworkAccessManager, QNetworkReply, QNetworkRequest,
)


class EventReader:
    def __init__(self):
        self.buffer = b""

    def feed(self, chunk):
        self.buffer += chunk
        events = []
        while b"\n\n" in self.buffer:
            block, self.buffer = self.buffer.split(b"\n\n", 1)
            lines = block.decode("utf-8").splitlines()
            kinds = [line[6:].strip() for line in lines if line.startswith("event:")]
            values = [line[5:].lstrip() for line in lines if line.startswith("data:")]
            if kinds and values:
                events.append((kinds[-1], json.loads("\n".join(values))))
        return events


def normalize_url(value):
    address = value.strip().rstrip("/")
    parts = urlsplit(address)
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("请输入有效的服务器地址")
    if parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}:
        return address
    if parts.scheme != "https":
        raise ValueError("服务器地址需要使用 HTTPS。本机开发可以使用 HTTP。")
    return address


class Api:
    def __init__(self, parent):
        self.network = QNetworkAccessManager(parent)
        self.address = ""
        self.token = ""
        self.version = 0
        self.pending = set()

    def connect_to(self, address, token):
        self.version += 1
        for reply in tuple(self.pending):
            reply.abort()
        self.address = normalize_url(address)
        self.token = token.strip()

    def make_request(self, path):
        request = QNetworkRequest(QUrl(self.address + "/api/v1" + path))
        request.setTransferTimeout(8_000 if path == "/health" else 240_000)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setRawHeader(b"Authorization", ("Bearer " + self.token).encode())
        return request

    def request(self, method, path, success, failure, payload=None, upload=None,
                stream=None, progress=None):
        request = self.make_request(path)
        reader = EventReader()
        version = self.version
        if upload:
            file = QFile(str(upload))
            if not file.open(QIODevice.OpenModeFlag.ReadOnly):
                failure("无法打开文件")
                return None
            multipart = QHttpMultiPart(QHttpMultiPart.ContentType.FormDataType)
            file.setParent(multipart)
            part = QHttpPart()
            name = Path(upload).name.replace('"', "_").replace("\r", "_").replace("\n", "_")
            part.setRawHeader(b"Content-Disposition", f'form-data; name="file"; filename="{name}"'.encode())
            part.setRawHeader(b"Content-Type", b"application/octet-stream")
            part.setBodyDevice(file)
            multipart.append(part)
            reply = self.network.post(request, multipart)
            multipart.setParent(reply)
            if progress:
                reply.uploadProgress.connect(
                    lambda done, total: progress(done, total) if version == self.version else None
                )
        else:
            if payload is not None:
                request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            if stream:
                request.setRawHeader(b"Accept", b"text/event-stream")
            body = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else b""
            reply = self.network.sendCustomRequest(request, method.encode(), body)
        self.pending.add(reply)
        received_final = False
        parse_error = False

        def read_stream():
            nonlocal received_final, parse_error
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if version != self.version or status != 200 or parse_error:
                return
            try:
                events = reader.feed(bytes(reply.readAll()))
            except (UnicodeError, ValueError):
                parse_error = True
                return
            for kind, value in events:
                if kind == "done":
                    received_final = True
                stream(kind, value)

        def finish():
            self.pending.discard(reply)
            try:
                if version != self.version:
                    return
                status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                if stream and status == 200:
                    read_stream()
                    if received_final:
                        success(None)
                    elif reply.error() == QNetworkReply.NetworkError.OperationCanceledError:
                        failure("已停止。可刷新会话查看服务器保存的内容。")
                    else:
                        failure("流式连接已中断。可刷新会话或重发同一次提交。")
                    return
                payload = bytes(reply.readAll())
                if status is None or not 200 <= status < 300:
                    failure(error_message(payload, status, reply.errorString()))
                elif stream:
                    failure("服务器返回了无法识别的流式响应")
                else:
                    try:
                        data = json.loads(payload) if payload else None
                    except (UnicodeError, ValueError):
                        failure("服务器返回了无法识别的响应")
                        return
                    success(data)
            finally:
                reply.deleteLater()

        if stream:
            reply.readyRead.connect(read_stream)
        reply.finished.connect(finish)
        return reply


def error_message(payload, status, fallback):
    try:
        body = json.loads(payload)
        detail = body.get("detail") if isinstance(body, dict) else None
        if isinstance(detail, str):
            return detail
        if status == 422 and isinstance(detail, list):
            return "提交的数据不符合要求，请检查内容和长度。"
    except (UnicodeError, ValueError):
        pass
    return f"服务器请求失败（HTTP {status}）" if status else f"无法连接服务器：{fallback}"
