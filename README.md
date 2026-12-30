# OpenSolid v1.2.0-rc6 — Параметрические детали и сборки (NURAS LABS)

Параметрическая 3D CAD и сборочная система. Версия **1.2.0-rc6**, релиз-кандидат: к выпуску не допущена.

## Что поддерживает 1.2.0

| | |
|---|---|
| Где работает | локально на компьютере пользователя: **Windows 11 x64** и **Ubuntu 24.04 x64** |
| Браузеры (запуск из исходников) | Chromium и Firefox |
| Не входит в 1.2.0 | сервер для команды, вход через OIDC, macOS, Safari |
| Резервные копии | локальная база SQLite на Windows и Linux; PostgreSQL только на Linux |

## Что исправлено и реализовано в v1.2.0
1. **Закрыты все 4 дефекта ревью v1.1.0** (все воспроизведены до правки и подтверждены после исправления):
   - **`OFF-01` (P0 · `SYNC-11`)**: в [App.tsx](frontend/src/App.tsx) и [types.ts](frontend/src/lib/types.ts) `flushOutbox` больше **не подставляет активную деталь**. Каждая команда хранит неизменяемый адрес (`orgId`, `userId`, `projectId`, `artifactId`, `baseRev`, `idempotencyKey`, `fingerprint`), выполняется импорт старой очереди `opensolid_offline_outbox_v1`, обработка `401`/`403`/`404`/`409`/`412`. Проверено `offline_switch.py` → `[67200.0, 57600.0]`.
   - **`JOB-01..03` (P0 · `API-02`)**: в [revision_service.py](backend/app/services/revision_service.py), [worker.py](backend/app/worker.py) и [main.py](backend/app/main.py) синхронный `201` и фоновый `202` (`Prefer: respond-async`) используют единую транзакцию `commit_revision_transaction()`. Воркер выполняет атомарный захват с `worker_id` и `lease_until` (`FOR UPDATE SKIP LOCKED` на PostgreSQL, conditional `UPDATE` на SQLite), перепроверяет права, отмену и `expectedRev`. Проверено `test_followup.py` (3/3) и гонкой двух воркеров на **живом PostgreSQL 16.16** (`[True, False]`).
   - **`LOC-01..04`**: правки, не дошедшие до сервера, держит очередь веб-клиента. Библиотека [local_store.rs](src-tauri/src/local_store.rs) с журналом на диске приложением **не используется** ([ADR-002](docs/ADR-002-desktop-packaging.md)).
   - **`MIG-01..03` (P1 · `SLD-S02`)**: миграция [0003_v1_2_schema_and_demo_upgrade.py](backend/alembic/versions/0003_v1_2_schema_and_demo_upgrade.py) (`revision = "0003_v1_2_schema_upgrade"`, совместимо с PostgreSQL `VARCHAR(32)`) добавляет `artifacts.snapshot_version`, `jobs.max_attempts/worker_id/lease_until` и безопасно восстанавливает эталонную пару `part_plate_02@2` только для **неизменённого** заводского демо `5bde5d3`. Проверено `upgrade.py` (`BOM 200`).
2. **Ускорение OCCT `PERF-01` (в 12.3× быстрее)**: отложенный расчёт промежуточных GProp/BRepCheck + точный multi-tool `BRepAlgoAPI_Cut` (`op_cut_batch`) в [kernel.py](backend/app/cad/kernel.py) и [rebuild_engine.py](backend/app/cad/rebuild_engine.py). Полное некэшированное перестроение 50 признаков (3 разогрева + **30 прогонов**): **749.36 мс p95** (цель ≤ 3 000 мс, объём `480 400,0 мм³`, `50` петель).
3. **Усиление серверной безопасности (`AUTH-01/03`, `OPS-01`)**: в [security.py](backend/app/core/security.py) и [main.py](backend/app/main.py) серверный режим (`OPENSOLID_LOCAL_MODE=false`) требует непустой не-dev `OPENSOLID_SESSION_SECRET`, запрещает автосид демоданных, запрещает выдачу сессии по голым `orgId`/`userId` (`403 OIDC_REQUIRED`), проверяет `user.is_active` и отзыв токенов (`/v1/auth/logout`). Добавлен `/readyz` с проверкой БД.
4. **Пакеты Windows (`.msi`) и Ubuntu (`.deb`)** несут внутри Python, ядро OCCT и все библиотеки: интернет и установленный Python не нужны ([ADR-002](docs/ADR-002-desktop-packaging.md)).
5. **Все 5 исходных тестов ревью `5bde5d3`** сохранены побайтно (`SHA-256: 5191994e...`) и проходятся в отдельном процессе pytest.
6. **Конфликты правок (`SLD-CONFLICT`, исправление R2-01 после RC3)**: отклонённая с `409`/`412`/`403` правка сначала записывается в локальную очередь и переживает перезапуск. [ConflictPanel.tsx](frontend/src/components/ConflictPanel.tsx) показывает обе версии и требует явного выбора по каждому отличию. Слияние действительно только для той ревизии и версии снимка, с которыми сравнивали, иначе `412 CONFLICT_STALE` и новое сравнение (`POST /v1/conflicts/{id}/refresh`). Чужую правку не видит никто, кроме автора. Записи RC3 без автора доступны только администратору. Миграция: [0004_conflict_context.py](backend/alembic/versions/0004_conflict_context.py). Браузерная проверка: `pytest e2e/test_conflict_recovery.py`.
7. **Повторы отправки (`SLD-RETRY`, исправление OFF-04)**: единственный отправитель очереди — [outboxSender.ts](frontend/src/lib/outboxSender.ts), правила — [retryPolicy.ts](frontend/src/lib/retryPolicy.ts).
   - Правки уходят строго по порядку, по одной, с прежним ключом. Паузы: 5 с, затем вдвое больше, не более 5 мин. `Retry-After` соблюдается (не более 24 ч), в том числе при ручной отправке, событии `online` и после перезапуска. После 5 ответов вида `500` автоматические повторы прекращаются, правка остаётся.
   - `401`, `INVALID_SESSION` и `SESSION_REVOKED` останавливают очередь до новой сессии того же пользователя. `403` останавливает правку, её можно сравнить с сервером после возврата прав.
   - В локальном режиме (`OPENSOLID_LOCAL_MODE=true`) пользователь один, а выбор роли только сужает то, что отправляет клиент: сервер по-прежнему считает его администратором. В серверном режиме роль и личность берутся из подписанной сессии. Экрана входа в клиенте пока нет.
   - Проверки: `npm test` в `frontend/`, `pytest e2e/test_outbox_retry.py`.

## Установка пакета

| Система | Установка | Удаление | Данные |
|---|---|---|---|
| Windows 11 | `OpenSolid_1.2.0-rc6_x64_en-US.msi` | «Установленные приложения» | `%LOCALAPPDATA%\OpenSolid` |
| Ubuntu 24.04 | `sudo apt install ./opensolid-desktop_1.2.0~rc6_amd64.deb` | `sudo apt remove opensolid-desktop` | `~/.local/share/opensolid` |

**Перенос проекта.** «Пакет ZIP» сохраняет проект целиком, «Открыть пакет» создаёт из него независимую копию. Пакет сначала полностью проверяется, при отказе ничего не записывается. Авторы из пакета прав не получают, внешние передачи не переносятся.

**Известные ограничения.** Правка, сделанная за миллисекунды до аварийного завершения, может не сохраниться. Если для решения сборки деталь нужно перевернуть, программа сообщает о конфликте и предлагает повернуть её вручную. На папку данных работает одна копия программы. Размер из OpenMath (`X26`) вносится в деталь вручную.

Обновление и удаление данные не трогают. При первом запуске новой версии база копируется в `backups/before-upgrade-*` и обновляется на копии. Пакеты не подписаны. Резервные копии: [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Запуск из исходников
```bash
# Версии всех библиотек закреплены: backend/requirements*.lock, frontend/package-lock.json, src-tauri/Cargo.lock
python3 -m venv .venv
.venv/bin/pip install --only-binary=:all: --require-hashes -r backend/requirements-dev.lock
(cd backend && PYTHONPATH=. ../.venv/bin/alembic -c alembic.ini upgrade head)
(cd frontend && npm ci && npm run build)
PYTHONPATH=backend OPENSOLID_LOCAL_MODE=true OPENSOLID_AUTO_SEED=true \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Сборка пакетов
```bash
bash scripts/build_deb.sh                     # Ubuntu 24.04
```
```powershell
# Windows 11
(cd frontend; npm ci; npm run build)
py -3.12 scripts\bundle_runtime.py
frontend\node_modules\.bin\tauri build --bundles msi -- --locked
```

## Проверки
Все проверки собраны в `bash scripts/ci_verify.sh`; CI вызывает его же.

## Честные открытые блокеры для полного production GO
- **Пакеты**: не проверялись на чистой Windows; подписи нет.
- **Живые смежные приложения**: `OpenMath`, `OpenCad`, `OpenLaser`, `OpenERP` (`X26`–`X34`, `E05` реальные пары не подключены в этой среде).
- **Внешний OIDC провайдер и KMS/HSM ключ**: реализован строгий отказ без OIDC в серверном режиме, но реальный IdP/пилот и аппаратный ключ подписи ещё не подключены.
- **GitHub Actions billing / `uploads.github.com` 401**: внешние ограничения аккаунта `nurasss` в этой среде.
- **Статус релиза**: **RC (NO-GO для полного production до закрытия внешних блокеров)**.
