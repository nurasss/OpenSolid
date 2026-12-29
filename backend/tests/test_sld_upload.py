"""SLD-UPLOAD: oversized uploads are cut off while being read and parsing does not block the service."""

from __future__ import annotations

import asyncio
import time

import httpx

from app import main as app_main

PATHS = ("/v1/exchange/step/validate", "/v1/projects/import-package/validate", "/v1/projects/import-package")
HEADERS = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin"}


def _small_limit(monkeypatch, size: int = 100_000) -> None:
    monkeypatch.setattr(app_main, "MAX_UPLOAD_BYTES", size, raising=False)


def _call(path: str, headers: list[tuple[bytes, bytes]], chunks: list[bytes]) -> tuple[int, int]:
    """Drive the ASGI app directly and count how many body chunks it consumed."""
    consumed, status = 0, []

    async def receive() -> dict:
        nonlocal consumed
        if consumed < len(chunks):
            consumed += 1
            return {"type": "http.request", "body": chunks[consumed - 1], "more_body": consumed < len(chunks)}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": headers, "client": ("127.0.0.1", 1), "server": ("test", 80),
    }
    asyncio.run(app_main.app(scope, receive, send))
    return status[0], consumed


def _multipart(size: int) -> tuple[list[tuple[bytes, bytes]], list[bytes]]:
    head = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.step"\r\n\r\n'
    chunks = [head] + [b"x" * 64_000] * (size // 64_000) + [b"\r\n--b--\r\n"]
    return [(b"content-type", b"multipart/form-data; boundary=b")], chunks


def test_declared_oversize_is_refused_before_the_body_is_read(client_ctx, monkeypatch) -> None:
    _small_limit(monkeypatch)
    for path in PATHS:
        headers, chunks = _multipart(1_280_000)
        headers.append((b"content-length", str(sum(map(len, chunks))).encode()))
        assert _call(path, headers, chunks) == (413, 0)


def test_streamed_oversize_is_cut_off_while_reading(client_ctx, monkeypatch) -> None:
    _small_limit(monkeypatch)
    for path in PATHS:
        headers, chunks = _multipart(1_280_000)
        status, consumed = _call(path, headers, chunks)
        assert status == 413
        assert consumed <= 5 < len(chunks)


def test_file_just_over_the_limit_is_refused(client_ctx, monkeypatch) -> None:
    client, _ = client_ctx
    _small_limit(monkeypatch, 1000)
    for path in PATHS:
        res = client.post(path, headers=HEADERS, files={"file": ("a.step", b"x" * 1001)})
        assert res.status_code == 413, res.text
        assert res.json()["code"] == "PAYLOAD_TOO_LARGE"


def test_healthz_answers_while_a_file_is_parsed(client_ctx, monkeypatch) -> None:
    def slow(*_args, **_kwargs) -> dict:
        time.sleep(1.5)
        return {"ok": True}

    monkeypatch.setattr(app_main, "import_step_and_validate", slow)
    monkeypatch.setattr(app_main, "validate_project_package", slow)

    async def scenario(path: str) -> None:
        transport = httpx.ASGITransport(app=app_main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            upload = asyncio.create_task(http.post(path, headers=HEADERS, files={"file": ("a.step", b"data")}))
            await asyncio.sleep(0.3)
            began = time.monotonic()
            assert (await http.get("/healthz")).status_code == 200
            assert time.monotonic() - began < 0.8
            assert not upload.done()
            assert (await upload).status_code == 200

    for path in PATHS:
        if path.endswith(("validate",)):  # the import itself is not mocked here
            asyncio.run(scenario(path))
