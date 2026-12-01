"""Unit tests for the filesystem download endpoint's attachment header.

A non-ASCII file name used to go into ``Content-Disposition`` as is; header
values are latin-1, so the response failed with a plain-text 500.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import capabilities
from app.api.v1.capabilities import content_disposition


class TestContentDisposition:
    def test_ascii_name_keeps_plain_form(self):
        assert content_disposition("report.pdf") == 'attachment; filename="report.pdf"'

    def test_non_ascii_name_is_percent_encoded(self):
        header = content_disposition("报告 v2.pdf")
        header.encode("latin-1")  # must be a valid header value
        prefix = "attachment; filename*=utf-8''"
        assert header.startswith(prefix)
        assert unquote(header[len(prefix) :]) == "报告 v2.pdf"

    def test_quote_in_name_does_not_break_header(self):
        header = content_disposition('a"b.txt')
        assert '"b' not in header
        assert header.endswith("a%22b.txt")


@pytest.mark.parametrize("name", ["report.pdf", "调研报告.md", "emoji_🙂.txt"])
def test_download_endpoint_serves_any_file_name(name):
    """The route answers 200 with the file's bytes for any name."""
    app = FastAPI()

    @app.get("/download")
    async def download(path: str):
        return await capabilities.download_file(
            sandbox=MagicMock(), sandbox_mgr=MagicMock(), path=path
        )

    router = MagicMock()
    router.download_file = AsyncMock(return_value=b"content")
    with patch.object(capabilities, "CapabilityRouter", return_value=router):
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get("/download", params={"path": f"out/{name}"})

    assert resp.status_code == 200
    assert resp.content == b"content"
    header = resp.headers["content-disposition"]
    assert name in header or unquote(header.split("''", 1)[1]) == name
