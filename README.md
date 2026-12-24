# OpenSolid v1.2.0-rc2 — Параметрические детали и сборки (NURAS LABS, Волна 5)

Параметрическая 3D CAD и сборочная система, доведённая до релиз-кандидата **v1.2.0-rc2** в ветке `release/1.2.0` по ТЗ `OpenSolid-v1.2.0-TZ.md` и всем трём независимым ревью (`5bde5d3`, `c41e6d2`, `e3a891c`).

## Что исправлено и реализовано в v1.2.0
1. **Закрыты все 4 дефекта ревью v1.1.0** (все воспроизведены до правки и подтверждены после исправления):
   - **`OFF-01` (P0 · `SYNC-11`)**: в [App.tsx](frontend/src/App.tsx) и [types.ts](frontend/src/lib/types.ts) `flushOutbox` больше **не подставляет активную деталь**. Каждая команда хранит неизменяемый адрес (`orgId`, `userId`, `projectId`, `artifactId`, `baseRev`, `idempotencyKey`, `fingerprint`), выполняется импорт старой очереди `opensolid_offline_outbox_v1`, обработка `401`/`403`/`404`/`409`/`412`. Проверено `offline_switch.py` → `[67200.0, 57600.0]`.
   - **`JOB-01..03` (P0 · `API-02`)**: в [revision_service.py](backend/app/services/revision_service.py), [worker.py](backend/app/worker.py) и [main.py](backend/app/main.py) синхронный `201` и фоновый `202` (`Prefer: respond-async`) используют единую транзакцию `commit_revision_transaction()`. Воркер выполняет атомарный захват с `worker_id` и `lease_until` (`FOR UPDATE SKIP LOCKED` на PostgreSQL, conditional `UPDATE` на SQLite), перепроверяет права, отмену и `expectedRev`. Проверено `test_followup.py` (3/3) и гонкой двух воркеров на **живом PostgreSQL 16.16** (`[True, False]`).
   - **`LOC-01..04` (P0 · `OPS-11`, `SYNC-11`)**: в [local_store.rs](src-tauri/src/local_store.rs) реализован атомарный write-ahead журнал `.cache/tx.journal` с предварительной проверкой каталогов, fsync + контрольными суммами, откатом и восстановлением `recover_incomplete_transactions()`. Проверено `storage_test.rs` (5/5).
   - **`MIG-01..03` (P1 · `SLD-S02`)**: миграция [0003_v1_2_schema_and_demo_upgrade.py](backend/alembic/versions/0003_v1_2_schema_and_demo_upgrade.py) (`revision = "0003_v1_2_schema_upgrade"`, совместимо с PostgreSQL `VARCHAR(32)`) добавляет `artifacts.snapshot_version`, `jobs.max_attempts/worker_id/lease_until` и безопасно восстанавливает эталонную пару `part_plate_02@2` только для **неизменённого** заводского демо `5bde5d3`. Проверено `upgrade.py` (`BOM 200`).
2. **Ускорение OCCT `PERF-01` (в 12.3× быстрее)**: отложенный расчёт промежуточных GProp/BRepCheck + точный multi-tool `BRepAlgoAPI_Cut` (`op_cut_batch`) в [kernel.py](backend/app/cad/kernel.py) и [rebuild_engine.py](backend/app/cad/rebuild_engine.py). Полное некэшированное перестроение 50 признаков (3 разогрева + **30 прогонов**): **749.36 мс p95** (цель ≤ 3 000 мс, объём `480 400,0 мм³`, `50` петель).
3. **Усиление серверной безопасности (`AUTH-01/03`, `OPS-01`)**: в [security.py](backend/app/core/security.py) и [main.py](backend/app/main.py) серверный режим (`OPENSOLID_LOCAL_MODE=false`) требует непустой не-dev `OPENSOLID_SESSION_SECRET`, запрещает автосид демоданных, запрещает выдачу сессии по голым `orgId`/`userId` (`403 OIDC_REQUIRED`), проверяет `user.is_active` и отзыв токенов (`/v1/auth/logout`). Добавлен `/readyz` с проверкой БД.
4. **Реальный установщик Linux `.deb` + Desktop Tauri v2 v1.2.0**: [scripts/build_deb.sh](scripts/build_deb.sh) собирает `dist/opensolid-desktop_1.2.0_amd64.deb` (`2.3 MB`, WebKit2GTK 4.1, Tauri v2, без `__pycache__`).
5. **Все 5 исходных тестов ревью `5bde5d3`** сохранены побайтно (`SHA-256: 5191994e...`) и проходятся в отдельном процессе pytest.
6. **Конфликты правок (`SLD-CONFLICT`, исправление R2-01 после RC3)**: отклонённая с `409`/`412`/`403` правка сначала записывается в локальную очередь и переживает перезапуск. [ConflictPanel.tsx](frontend/src/components/ConflictPanel.tsx) показывает обе версии и требует явного выбора по каждому отличию. Слияние действительно только для той ревизии и версии снимка, с которыми сравнивали, иначе `412 CONFLICT_STALE` и новое сравнение (`POST /v1/conflicts/{id}/refresh`). Чужую правку не видит никто, кроме автора. Записи RC3 без автора доступны только администратору. Миграция: [0004_conflict_context.py](backend/alembic/versions/0004_conflict_context.py). Браузерная проверка: `pytest e2e/test_conflict_recovery.py`.
7. **Повторы отправки (`SLD-RETRY`, исправление OFF-04)**: единственный отправитель очереди — [outboxSender.ts](frontend/src/lib/outboxSender.ts), правила — [retryPolicy.ts](frontend/src/lib/retryPolicy.ts).
   - Правки уходят строго по порядку, по одной, с прежним ключом. Паузы: 5 с, затем вдвое больше, не более 5 мин. `Retry-After` соблюдается (не более 24 ч), в том числе при ручной отправке, событии `online` и после перезапуска. После 5 ответов вида `500` автоматические повторы прекращаются, правка остаётся.
   - `401`, `INVALID_SESSION` и `SESSION_REVOKED` останавливают очередь до новой сессии того же пользователя. `403` останавливает правку, её можно сравнить с сервером после возврата прав.
   - В локальном режиме (`OPENSOLID_LOCAL_MODE=true`) пользователь один, а выбор роли только сужает то, что отправляет клиент: сервер по-прежнему считает его администратором. В серверном режиме роль и личность берутся из подписанной сессии. Экрана входа в клиенте пока нет.
   - Проверки: `npm test` в `frontend/`, `pytest e2e/test_outbox_retry.py`.

## Быстрый старт и установка
```bash
# 1. Установка зависимостей
python3 -m venv .venv
.venv/bin/pip install --only-binary=:all: \
  cadquery-ocp ezdxf scipy numpy fastapi "uvicorn[standard]" sqlalchemy alembic \
  "psycopg[binary]" pytest httpx pydantic cryptography ruff mypy psutil python-multipart pillow playwright

# 2. Миграция (всегда из каталога backend/)
(cd backend && PYTHONPATH=. ../.venv/bin/alembic -c alembic.ini upgrade head)

# 3. Сборка фронтенда и запуск
(cd frontend && npm install && npm run build)
PYTHONPATH=backend OPENSOLID_LOCAL_MODE=true OPENSOLID_AUTO_SEED=true \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# 4. Сборка Desktop Tauri v2 и .deb пакета (Ubuntu 24.04 x64)
(cd src-tauri && cargo test --lib && cargo build --release)
bash scripts/build_deb.sh
```

## Подтверждённые результаты в этой среде
- **Backend**: `ruff` 0 ошибок, `mypy` 0 ошибок (30 файлов), `pytest backend/tests/` (51 тест), `test_opensolid_acceptance.py` (5/5 в отдельном процессе).
- **Реальный PostgreSQL 16.16**: миграция `0001 → 0002 → 0003`, `/readyz`, гонка двух воркеров `JOB-02` (`[True, False]`), живой `pg_dump` / `pg_restore` replay (`projects=1, artifacts=3, revisions=5`).
- **Rust / Desktop Tauri v2**: `cargo test --lib` (4/4), `storage_test.rs` (5/5), бинарник v1.2.0 (`journalRecoveryReady: true`), пакет `opensolid-desktop_1.2.0_amd64.deb` (`2.3 MB`).
- **Frontend & E2E**: `tsc --noEmit`, Vitest (4/4), `vite build`, строгий offline Playwright E2E (0 упавших/внешних запросов, RU/KK/EN, 9 казахских глифов, X32 12 мм HTTP 201, 200% zoom, `offline_switch.py`).
- **Бенчмарки ([perf_report.json](qa/reports/perf_report.json))**:
  - Cold start: `2715.46 ms` (≤ 5000 ms) — **PASS**
  - Full uncached 50-feature p95 (30 runs): **`749.36 ms`** (≤ 3000 ms) — **PASS**
  - Incremental 50-feature p95 (30 runs): **`771.08 ms`** (≤ 3000 ms) — **PASS**
  - 100-occurrence section p95 (30 runs): `29.86 ms` (≤ 2000 ms) — **PASS**
  - Real HTTP read / preview ack p95: `22.85 ms` / `109.17 ms` (≤ 150 ms) — **PASS**
  - Memory growth (50 cycles): `0.02%` (≤ 10%) — **PASS**

## Честные открытые блокеры для полного production GO
- **Внешние ОС и браузеры**: Windows 11 x64 (`MSI`), macOS Apple Silicon (`DMG`, нотаризация), Firefox, Safari (нужны соответствующие раннеры).
- **Живые смежные приложения**: `OpenMath`, `OpenCad`, `OpenLaser`, `OpenERP` (`X26`–`X34`, `E05` реальные пары не подключены в этой среде).
- **Внешний OIDC провайдер и KMS/HSM ключ**: реализован строгий отказ без OIDC в серверном режиме, но реальный IdP/пилот и аппаратный ключ подписи ещё не подключены.
- **GitHub Actions billing / `uploads.github.com` 401**: внешние ограничения аккаунта `nurasss` в этой среде.
- **Статус релиза**: **RC (NO-GO для полного production до закрытия внешних блокеров)**.
