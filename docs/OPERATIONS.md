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

### Миграция 0003 и демосборка v1.0
В демобазе v1.0 `occ_4` сборки `asm_plates_01` ссылается на `part_plate_01@2`, а такой ревизии нет. Миграция 0003 создаёт `part_plate_02` и меняет связь на `part_plate_02@2`, только если демо никто не трогал: обе записи и снимки целиком совпадают с заводскими (имена, `pinReason`, видимость, связи, координаты, сопряжения, исходная деталь), есть только черновики rev 1 без подписей и решений, нет комментариев, конфликтов, передач и записей аудита по этим объектам. При любом отличии данные не меняются, а в журнал Alembic пишется `Demo assembly asm_plates_01 left unchanged (причина)`.

**Обновление базы версии ниже 0003:**
1. Остановите сервер и воркер, снимите резервную копию (`ops/backup.sh`).
2. Выполните `upgrade head` сначала на копии. Если база создана запуском приложения без Alembic, сначала задайте её версию командой `alembic stamp`: `0001_initial_schema` для v1.0, `0002_v1_1_contour_data` для v1.1.
3. Найдите в журнале строку `left unchanged`. Если `occ_4` уже ссылается на `part_plate_02@2`, действий не нужно.
4. Если осталась связь `part_plate_01@2`, данные сохранены, но спецификация сборки отвечает `404 PART_REVISION_NOT_FOUND`: такой ревизии в базе нет и до миграции не было. Владелец сборки выбирает деталь и записывает её новой ревизией (`POST /v1/artifacts/asm_plates_01/revisions`). Прежнюю ревизию и подпись не меняйте. `part_plate_02` в локальном режиме создаётся при запуске с `OPENSOLID_AUTO_SEED=true`, на сервере её нужно создать или выбрать другую деталь.

**Базы на 0003 и новее** повторно не исправляются и назад не возвращаются, `upgrade head` их демосборку не меняет. Не выполняйте `downgrade` и повторный `upgrade` ради исправления, проверьте базу скриптом ниже. В записи аудита `migration.0003.demo_repair` поле `"check": "full_snapshot"` означает, что связь изменила сборка с полной проверкой. Без этого поля правки до миграции могли остаться незамеченными. Скрипт показывает его как `migrationCheck`: `full_snapshot` или `не указана`. `migrationBuild` эти сборки не различает.

### Проверка баз, прошедших миграцию 0003
Прежние сборки 0003 (1.2.0-rc1, rc2, rc3) могли заменить связь `occ_4` в изменённой сборке `asm_plates_01`: rc1 не учитывала подписи и новые ревизии, rc2 не учитывала видимость и координаты, rc3 не учитывала имена, `pinReason` и часть правок исходной детали. Перед выпуском проверьте копию базы или базу остановленного сервера:
```bash
.venv/bin/python scripts/diagnose_0003.py sqlite:////path/to/opensolid.db
```
Скрипт только читает. Код `0`: подозрительных связей нет. Код `1`: нужна ручная проверка, ревизии указаны в `warnings`, порядок действий в `operatorActions`. Код `2`: проверка не выполнена, считать базу проверенной нельзя.

Код `0` здесь означает только, что подмены связи не видно. Сохранённую миграцией ссылку на отсутствующую ревизию этот скрипт не ищет, для неё есть проверка ниже.

### Проверка ссылок сборок перед выпуском
Выполняйте перед каждым выпуском, после последних правок и после `upgrade head`, на копии базы или на базе остановленного сервера. Обе проверки нужны: они отвечают на разные вопросы.
```bash
.venv/bin/python scripts/check_links.py sqlite:////path/to/opensolid.db
# только одна организация (отчёт без --org содержит данные всех организаций, наружу его не передавайте):
.venv/bin/python scripts/check_links.py sqlite:////path/to/opensolid.db --org org_local
```
Приложение само отклоняет публикацию сборки с битой ссылкой (`409 ASSEMBLY_LINKS_BROKEN`), но уже опубликованные сборки не перепроверяет, поэтому скрипт по-прежнему нужен. Цель, которая есть в организации, но не является деталью, приложение отклоняет (`TARGET_NOT_A_PART`), а скрипт не отмечает.

Скрипт только читает, ничего не исправляет и замену не предлагает. Для каждой битой ссылки он выводит организацию, ID и ревизию сборки, вхождение, ссылку и причину.

| Код | `status` | Значение и действие |
|---|---|---|
| `0` | `ok` | Битых ссылок нет. Проверьте, что `checked.assemblies` не ноль, если сборки в базе должны быть. |
| `0` | `historical_only` | Текущие ревизии исправны, битые ссылки остались в прежних (`historicalIssues`). Выпуску текущих ревизий это не мешает. Прежние не переписывайте и не выпускайте. |
| `1` | `needs_manual_review` | Битая ссылка в текущей ревизии (`currentIssues`). Выпуск остановить. |
| `2` | нет отчёта | Проверка не выполнена: нет файла, таблиц, организации или доступа. Считать базу проверенной нельзя. |

Причины (`code`): `PART_NOT_FOUND` — детали нет в организации сборки (деталь другой организации отдельно не отмечается), `PART_REVISION_NOT_FOUND` — нет ревизии детали, `LINK_INVALID` — ссылка неполная, `SNAPSHOT_UNREADABLE` — снимок не читается, `CURRENT_REVISION_MISSING` — нет текущей ревизии самой сборки.

**При коде `1`:**
1. Остановите выпуск этих сборок, снимите резервную копию, сохраните отчёт. Базу вручную не правьте, `downgrade` не выполняйте.
2. Владелец сборки решает, какая деталь и ревизия нужна. Решение запишите. `part_plate_02@2` не подставляйте только потому, что она была в заводском демо.
3. Если нужной ревизии нет, создайте её в приложении в той же организации.
4. Запишите исправленный снимок новой ревизией сборки (`POST /v1/artifacts/{id}/revisions` с `If-Match`). Прежние ревизии, статусы и подписи не меняйте.
5. Откройте спецификацию и сечение, затем повторите проверку. Ожидается код `0` и `historical_only`: прежняя ревизия остаётся в отчёте.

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
