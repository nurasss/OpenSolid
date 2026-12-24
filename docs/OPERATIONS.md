# OpenSolid Operations & Recovery Runbook

## Deployment Modes
1. **Local-first (Zero cloud/registration)**:
   ```bash
   PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
   Uses SQLite in WAL mode with foreign keys enabled (`data/opensolid.db`).
2. **Team Server (Docker Compose)**:
   ```bash
   POSTGRES_PASSWORD=strong-secret OPENSOLID_SESSION_SECRET=strong-secret docker compose up -d --build
   ```
   Services: PostgreSQL 16, FastAPI API (`:8000`), background worker (`python -m app.worker`), Nginx SPA (`:8080`).

## Targets (`OPS-12`)
- **RPO**: ≤ 15 minutes (continuous WAL archiving + frequent snapshots).
- **RTO**: ≤ 4 hours on pilot projects up to 100 GB.
- **Monthly Drill**: Restore backup archive to an isolated environment without cache using `ops/restore_verify.sh` and verify document IDs, checksums, and `SLD-S01` invariants.

## Backup & Restore Commands
```bash
bash ops/backup.sh
bash ops/restore_verify.sh ops/backups/latest.tar.gz
```

## Rollback & Release Gate (`REL-11`)
Release is blocked upon any data loss/corruption, unauthorized access, failed recovery drill, or failed mandatory test (`SLD-F01`–`F08`, `X26`–`X34`, `E05`). Untested OS/browser combinations MUST be explicitly excluded from the support badge (`QA-11`).
- **Release Rollback Owner**: TBD (assign before pilot promotion).
- **Audit Retention Policy**: Owner configures `purge_expired_audit_logs(retention_days)` prior to production launch (default 365 days).
