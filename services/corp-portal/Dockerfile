FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8090

ARG PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple

WORKDIR /app

COPY pyproject.toml ./
COPY corp_portal ./corp_portal

RUN pip install --no-cache-dir \
      ${PIP_INDEX_URL:+-i ${PIP_INDEX_URL}} \
      .

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=3)"]

CMD ["sh", "-c", "uvicorn corp_portal.app:app --host 0.0.0.0 --port ${PORT:-8090}"]
