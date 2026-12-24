# OpenSolid v1.1.0 Operations & Recovery Runbook

## Deployment Modes
1. **Local-first (Zero cloud/registration)**:
   ```bash
   PYTHONPATH=backend OPENSOLID_LOCAL_MODE=true OPENSOLID_AUTO_SEED=true \
     .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
   Uses SQLite in WAL mode with foreign keys enabled (`data/opensolid.db`, override via `OPENSOLID_DATA_DIR`).
2. **Desktop Shell (Tauri v2)**:
   `src-tauri/target/release/opensolid-desktop` embeds `frontend/dist`, enforces an offline CSP, exposes atomic `local_store` IPC commands, and manages the local FastAPI sidecar (disable auto-spawn with `OPENSOLID_NO_SIDECAR=1`).
3. **Team Server (Strict Auth + PostgreSQL 16)**:
   ```bash
   POSTGRES_PASSWORD=strong-secret OPENSOLID_SESSION_SECRET=strong-secret docker compose up -d --build
   ```
   With `OPENSOLID_LOCAL_MODE=false`, forged client identity/role headers are ignored; clients must present a valid 5-part HMAC-SHA256 `X-Session-Token` (issued via `POST /v1/auth/session`) and hold an active DB `Membership`.

## Database Migrations (Alembic)
Always run Alembic from `backend/`:
```bash
cd backend
PYTHONPATH=. ../.venv/bin/alembic -c alembic.ini upgrade head
```
Revisions: `0001_initial_schema` -> `0002_v1_1_contour_data` -> `0003_v1_2_schema_upgrade` -> `0004_conflict_context`.

### Проверка баз, прошедших миграцию 0003
Ранние сборки 0003 (1.2.0-rc1, rc2) могли заменить связь `occ_4` в изменённой сборке `asm_plates_01`. Перед выпуском проверьте копию базы или базу остановленного сервера:
```bash
.venv/bin/python scripts/diagnose_0003.py sqlite:////path/to/opensolid.db
```
Скрипт только читает. Код `0`: подозрительных связей нет. Код `1`: нужна ручная проверка, ревизии указаны в `warnings`, порядок действий в `operatorActions`. Код `2`: проверка не выполнена, считать базу проверенной нельзя.

## Targets (`OPS-12`)
- **RPO**: ≤ 15 minutes (continuous WAL archiving + frequent snapshots).
- **RTO**: ≤ 4 hours on pilot projects up to 100 GB.
- **Monthly Drill**: Restore backup archive to an isolated environment without cache using `ops/restore_verify.sh`.

## Backup & Restore Commands
```bash
bash ops/backup.sh
bash ops/restore_verify.sh ops/backups/latest.tar.gz

# Optional live PostgreSQL restore replay:
VERIFY_DATABASE_URL=postgresql://user:pass@host:5432/opensolid_verify \
  bash ops/restore_verify.sh ops/backups/latest.tar.gz
```
- SQLite archives undergo `PRAGMA integrity_check` and row-count validation.
- PostgreSQL archives (`opensolid.pgdump`) undergo `pg_restore --list` structure validation and full replay when `VERIFY_DATABASE_URL` is configured.

## Release Signing & Verification (`CI-01`)
Private signing keys MUST stay outside the repository:
```bash
OPENSOLID_RELEASE_PRIVKEY_PATH=~/.opensolid_keys/opensolid_release_ed25519.pem \
  .venv/bin/python scripts/sign_release.py
.venv/bin/python scripts/verify_release.py
```
`qa/reports/release_pubkey.pem` is committed so third parties can independently verify `SHA256SUMS`, `provenance.json`, and `provenance.sig.b64`.

## Rollback & Release Gate (`REL-11`)
Release is blocked upon any data loss/corruption, unauthorized access, failed recovery drill, or failed mandatory test (`SLD-F01`–`F08`, `X26`–`X34`, `E05`, `backend/tests_acceptance/test_opensolid_acceptance.py`). Untested OS/browser combinations MUST be explicitly excluded from the support badge (`QA-11`).
- **Release Rollback Owner**: TBD (assign before pilot promotion).
- **Audit Retention Policy**: Owner configures `purge_expired_audit_logs(retention_days)` prior to production launch (default 365 days).
