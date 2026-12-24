# OpenSolid — Параметрические детали и сборки (NURAS LABS, Волна 5)

Production-ready параметрическая 3D CAD и сборочная система, реализованная строго по ТЗ `OpenSolid-TZ-tt9qj8.pdf` (`v1.0`).

## Ключевые возможности
- **2D эскиз (`SLD-F01`)**: линии, окружности, размеры, совпадения, перпендикулярность, точный расчёт степеней свободы (SVD DOF) и выделение минимальной конфликтующей группы (MUS) с сохранением последней корректной геометрии.
- **B-Rep твёрдое тело (`SLD-F02`)**: OpenCASCADE (`cadquery-ocp` 8.0) — выдавливание, вращение, сквозной/глухой вырез, скругление, фаска и разделение грани (`face_split`). Точные объёмы: `50 000 мм³`, `49 000 мм³`, `48 000 мм³` (3 петли), `57 600 мм³`.
- **Топологические ссылки и перестроение (`SLD-F03`, `SLD-N01`)**: инкрементальный DAG-пересчёт только зависимых операций. При разделении опорной грани формируется `AMBIGUOUS_REF` (автовыбор по близости центра **запрещён**), выпуск блокируется до явной перепривязки.
- **Сборка, коллизии, состав (`SLD-F04`–`SLD-F06`, `SLD-S02`)**: сопряжения с MUS-детекцией конфликтов, различие касания и проникновения (`> 0,01 мм`), группировка состава по `(артикул, материал, ревизия)` — скрытие вида не меняет состав (`3 + 1`).
- **Обмен и контуры (`SLD-F07`, `SLD-F08`)**: STEP AP214IS (отклонение объёма `≤ 0,01%`, детекция открытой оболочки), STL, DXF R2010 (1 внешний + N внутренних контуров, отклонение неплоской грани), изолированный песочный парсер (`SEC-03`).
- **Интеграции (`PKG-02`, `API-02/03`, `X26`–`X34`, `E05`)**: конверт с `schemaVersion/eventId/operationId`, `application/problem+json`, `If-Match`, `Idempotency-Key` (`SYNC-12`: auth-first → replay/`OP_MISMATCH`/`OP_UNVERIFIED` → `412`), `REV-01/03`, `SYNC-13` (запрет LWW), карантин неизвестных профилей.
- **Веб-студия + Desktop (`UI-04`, `CORE-01`, `PKG-01`, `OPS-11`)**: React 19 + TypeScript + Three.js + Vanilla CSS (`RU`/`KK`/`EN`, все 9 казахских глифов `Ә, Ғ, Қ, Ң, Ө, Ұ, Ү, Һ, І`, десятичная запятая, `Asia/Almaty`, клавиатурная командная строка, масштаб `200%`, автономная очередь). Обёртка Tauri v2 + Rust `local_store.rs` с атомарной записью.

## Быстрый старт (локально, без облака и регистрации)
```bash
# 1. Backend API (SQLite WAL + автосид демо SLD-S01/S02)
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2. Frontend уже собран в frontend/dist/ и раздаётся автоматически с :8000
# Для dev-режима с HMR:
cd frontend && npm run dev
```

## Production-развёртывание (Docker Compose + PostgreSQL 16)
```bash
POSTGRES_PASSWORD=strong-secret OPENSOLID_SESSION_SECRET=strong-secret \
  docker compose up -d --build
```
Сервисы: PostgreSQL 16, FastAPI API (`:8000`), фоновый воркер (`python -m app.worker`), Nginx SPA (`:8080`).

## Проверка качества и доказательная база
Полный прогон всех 8 этапов (`ruff`, `mypy`, `pytest`, `tsc`, `vitest`, `vite build`, `cargo test`, `backup/restore`, `PERF`, Playwright `UI-04`, `QA` пакет, SPDX SBOM, `SHA256SUMS` и Ed25519 подпись):
```bash
bash scripts/ci_verify.sh
```

## Документация и протокол приёмки
- [ADR-001: Выбор ядра, допуски и профиль STEP](docs/ADR-001-solid-kernel.md)
- [Контракт обмена и API (PKG-02, X26–X34)](docs/API-CONTRACT.md)
- [Эксплуатация, резервное копирование и откат](docs/OPERATIONS.md)
- [Рабочий протокол QA](qa/OpenSolid-TZ-QA.csv)
- [Отчёт производительности](qa/reports/perf_report.json)
- [SPDX 2.3 SBOM](qa/reports/sbom.spdx.json) и [provenance.json](qa/reports/provenance.json)
