"""SLD-READYZ: a database failure is visible from outside as 503, also behind nginx."""

from __future__ import annotations

import re
from pathlib import Path

from app.db import session as db_sess

ROOT = Path(__file__).resolve().parents[2]


def test_nginx_passes_readyz_to_the_api() -> None:
    conf = (ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    block = re.search(r"location\s+=\s*/readyz\s*\{([^}]*)\}", conf)
    assert block is not None, "/readyz falls through to the application page with status 200"
    assert "proxy_pass http://api:8000/readyz;" in block.group(1)


def test_api_answers_503_when_the_database_fails(client_ctx) -> None:
    client, tmp = client_ctx
    assert client.get("/readyz").status_code == 200
    db_sess.configure_database(f"sqlite:///{tmp / 'missing-folder' / 'x.db'}")
    res = client.get("/readyz")
    assert res.status_code == 503
    assert res.json()["db"] == "down"
