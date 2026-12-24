FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 libgomp1 libx11-6 libxext6 libxrender1 libfontconfig1 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/pyproject.toml /app/
RUN pip install --no-cache-dir --only-binary=:all: \
    cadquery-ocp ezdxf scipy numpy fastapi "uvicorn[standard]" sqlalchemy alembic \
    "psycopg[binary]" pydantic cryptography psutil python-multipart

COPY backend/alembic.ini /app/alembic.ini
COPY backend/alembic /app/alembic
COPY backend/app /app/app

EXPOSE 8000
CMD ["sh", "-c", "alembic -c alembic.ini upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
