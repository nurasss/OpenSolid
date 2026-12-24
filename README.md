# OpenSolid v1.1.0 — Параметрические детали и сборки (NURAS LABS, Волна 5)

Параметрическая 3D CAD и сборочная система, реализованная строго по ТЗ `OpenSolid-TZ-tt9qj8.pdf` (`v1.1.0`).

## Что исправлено и добавлено в v1.1.0
1. **Закрыты все 5 дефектов независимого ревью** (`backend/tests_acceptance/test_opensolid_acceptance.py` — 5/5 passed в отдельном процессе pytest без ослабления проверок):
   - **Неизменяемость опубликованных ревизий (`REV-01`)**: `rebuild` (`preview=false`), `rebind`, `add_occurrence`, `update_occurrence` на статусах `in_review`/`approved`/`published`/`archived` возвращают `409 REVISION_IMMUTABLE`. Кэш перестроения разделён по ключу `(artifact_id, rev)`.
   - **Точный хэш геометрии (`SLD-S03`, `X32`)**: `compute_geometry_hash` учитывает грани, нормали, центроиды, число петель, параметры признаков и `face_loops`. При изменении геометрии подтверждение контура сбрасывается и `is_stale=true`.
   - **Реальные ревизии в BOM (`SLD-S02`, `F06`)**: удалены хардкоды объёмов. Демо-сборка `asm_plates_01` ссылается на реально построенные OCCT-тела `part_plate_01@1` (10 мм, `48 000 мм³`, qty=3, 1 скрыт) и `part_plate_02@2` (12 мм, `57 600 мм³`, qty=1).
   - **Строгая загрузка `(partId, partRev)` в сборке и сечении (`SLD-S02`, `F04`–`F06`)**: отсутствующие ссылки возвращают `404 PART_NOT_FOUND` / `PART_REVISION_NOT_FOUND` без dummy-фолбэка. Сечение `z=11 мм` возвращает строго `['occ_4']`.
   - **Серверная сверка X32 контура (`SLD-S03`, `F08`, `X32`)**: `propose_transfer` и `accept_transfer` проверяют `units == "mm"`, `isPlanar`, `thicknessMm`, `outerLoop` и `innerLoops` по сохранённому `confirmed_contour_data` и реальной ревизии (несовпадение → `422 CONTOUR_PAYLOAD_MISMATCH`).
2. **Строгий серверный режим аутентификации (`OPENSOLID_LOCAL_MODE=false`)**: `POST /v1/auth/session` выдаёт 5-частный HMAC-SHA256 `X-Session-Token` с истечением срока; клиентские заголовки ролей игнорируются, требуется активная запись `Membership` в БД.
3. **100% offline UI + произвольный редактор деталей**: удалены внешние шрифты Google Fonts; добавлены создание пустых проектов/деталей, произвольный 2D эскиз (точки, линии, окружности, ограничения, `Rect` / `L-Polygon` / `Circle`, живой SVD DOF и MUS-конфликты, `Extrude → Part` / `Cut → Part`), произвольный стек 3D-признаков (`extrude`/`cut`/`fillet`/`chamfer`), управление вхождениями сборки, реальный `GET /v1/parts/{id}/face-loops` для X32.
4. **Полноценное Desktop-приложение на Tauri v2 (`src-tauri/`)**: реальный бинарник `opensolid-desktop` (Tauri v2 + WebKit2GTK 4.1) со встроенным `frontend/dist`, IPC-командами (`atomic_save`, `commit_local_tx`, `backend_health`, `app_info`) и автоматическим управлением локальным FastAPI sidecar.
5. **Надёжная поставка**: постоянный Ed25519 ключ вне репозитория (`qa/reports/release_pubkey.pem` опубликован), независимый верификатор `scripts/verify_release.py`, честные бенчмарки (реальный FastAPI HTTP ack + uncached + incremental 50-feature), строгий offline Playwright E2E, `ops/restore_verify.sh` с `PRAGMA integrity_check` и `pg_restore`.

## Установка с чистого клона
```bash
python3 -m venv .venv
.venv/bin/pip install --only-binary=:all: \
  cadquery-ocp ezdxf scipy numpy fastapi "uvicorn[standard]" sqlalchemy alembic \
  "psycopg[binary]" pytest httpx pydantic cryptography ruff mypy psutil python-multipart pillow playwright

(cd backend && PYTHONPATH=. ../.venv/bin/alembic -c alembic.ini upgrade head)
(cd frontend && npm install && npm run build)
```

## Быстрый старт (локальный режим, без облака и регистрации)
```bash
# Backend + встроенный frontend/dist на http://127.0.0.1:8000
PYTHONPATH=backend OPENSOLID_LOCAL_MODE=true OPENSOLID_AUTO_SEED=true \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# Dev-режим фронтенда с HMR
cd frontend && npm run dev
```

## Запуск Desktop (Tauri v2, Ubuntu 24.04 x64)
Системные пакеты: `libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libssl-dev libxdo-dev patchelf build-essential libgtk-3-dev libjavascriptcoregtk-4.1-dev`.
```bash
cd src-tauri
cargo test --lib
cargo build --release
./target/release/opensolid-desktop --self-check
./target/release/opensolid-desktop
```

## Серверный режим и Production (Docker Compose + PostgreSQL 16)
```bash
POSTGRES_PASSWORD=strong-secret OPENSOLID_SESSION_SECRET=strong-secret \
  docker compose up -d --build
```
В серверном режиме (`OPENSOLID_LOCAL_MODE=false`) запросы требуют валидный `X-Session-Token` (получается через `POST /v1/auth/session`).

## Проверка качества и подпись релиза
Полный 9-этапный прогон (`ruff`, `mypy`, `alembic` + `pytest`, 5 verbatim acceptance-тестов в отдельном процессе, `tsc`/`vitest`/`vite build`, `cargo test` + `cargo build --release`, `backup`/`restore`, `PERF`, строгий offline Playwright E2E, `QA` пакет, SPDX SBOM, `SHA256SUMS`, Ed25519 sign & `verify_release.py`):
```bash
bash scripts/ci_verify.sh
.venv/bin/python scripts/verify_release.py
```

## Известные ограничения среды
- Интеграционные сценарии `X26`–`X34` и `E05` проверены с `test_stub` (живые `OpenMath`/`OpenCad`/`OpenLaser`/`OpenERP` не подключены).
- Локально проверены `Ubuntu 24.04 x64` + `Chromium` + `SQLite` + `Tauri v2 Linux binary`. Сборки/тесты `Windows 11 x64`, `macOS arm64`, `Firefox`, `Safari` и live `Docker`/`PostgreSQL 16` требуют соответствующих раннеров/сервисов.
- Внешний GitHub Actions на аккаунте `nurasss` может быть заблокирован биллингом GitHub; локальный `scripts/ci_verify.sh` является полной проверкой релиза.

## Документация и доказательная база
- [ADR-001: Выбор ядра, допуски и профиль STEP](docs/ADR-001-solid-kernel.md)
- [Контракт обмена и API (PKG-02, X26–X34)](docs/API-CONTRACT.md)
- [Эксплуатация, резервное копирование и откат](docs/OPERATIONS.md)
- [Рабочий протокол QA](qa/OpenSolid-TZ-QA.csv)
- [Отчёт производительности](qa/reports/perf_report.json)
- [SPDX 2.3 SBOM](qa/reports/sbom.spdx.json), [provenance.json](qa/reports/provenance.json) и [release_pubkey.pem](qa/reports/release_pubkey.pem)
