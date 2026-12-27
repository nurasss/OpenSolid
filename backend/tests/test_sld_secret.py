"""SLD-SECRET: the server never starts with a published session secret or database password."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from app.core.security import validate_server_config

ROOT = Path(__file__).resolve().parents[2]
PUBLISHED = (
    "change-this-in-production",
    "opensolid-local-dev-key-change-in-prod",
    "strong-secret",
    "opensolid_change_me",
)


def _environments() -> dict[str, dict[str, str]]:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    return {name: svc.get("environment", {}) for name, svc in compose["services"].items()}


def test_compose_has_no_fallback_for_secrets() -> None:
    used = 0
    for env in _environments().values():
        for value in env.values():
            for name, operator in re.findall(r"\$\{(OPENSOLID_SESSION_SECRET|POSTGRES_PASSWORD)(:?[-?]?)", str(value)):
                assert operator == ":?", f"{name} must be mandatory, found {value}"
                used += 1
    assert used >= 4


def _server(monkeypatch, secret: str, url: str = "sqlite:///unused.db") -> None:
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    monkeypatch.setenv("OPENSOLID_SESSION_SECRET", secret)
    monkeypatch.setenv("DATABASE_URL", url)


@pytest.mark.parametrize("secret", PUBLISHED)
def test_published_session_secret_is_refused(monkeypatch, secret: str) -> None:
    _server(monkeypatch, secret)
    with pytest.raises(RuntimeError, match="OPENSOLID_SESSION_SECRET"):
        validate_server_config()


@pytest.mark.parametrize("password", PUBLISHED)
def test_published_database_password_is_refused(monkeypatch, password: str) -> None:
    _server(monkeypatch, "synthetic-test-secret-0001", f"postgresql+psycopg://opensolid:{password}@postgres:5432/opensolid")
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        validate_server_config()


def test_own_secret_and_password_are_accepted(monkeypatch) -> None:
    _server(monkeypatch, "synthetic-test-secret-0001", "postgresql+psycopg://opensolid:synthetic-db-pass@postgres:5432/opensolid")
    validate_server_config()


def test_local_mode_needs_neither(monkeypatch) -> None:
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "true")
    monkeypatch.delenv("OPENSOLID_SESSION_SECRET", raising=False)
    validate_server_config()
