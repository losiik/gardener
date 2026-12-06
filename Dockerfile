FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/vite.config.js ./
COPY frontend/src ./src
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HOME=/app/.models/huggingface
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system gardener && useradd --system --gid gardener gardener \
    && install -d -o gardener -g gardener /app/.models
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY gardener/__init__.py gardener/classification.py gardener/config.py ./gardener/
USER gardener
RUN python -m gardener.classification
COPY gardener ./gardener
COPY main.py ./
COPY --from=frontend /build/dist ./frontend/dist
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
