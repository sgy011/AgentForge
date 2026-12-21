# Agent · 生产镜像（阿里云 / 宝塔 Docker）
# 国内默认 DaoCloud 代理；海外可改为：FROM python:3.11-slim-bookworm
FROM docker.m.daocloud.io/library/python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AGENT_HOST=0.0.0.0 \
    AGENT_PORT=5100 \
    AGENT_DEBUG=0 \
    AGENT_WORKSPACE=/app/workspace \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        curl \
        ca-certificates \
        build-essential \
        libxml2 \
        libxslt1.1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-prod.txt /app/
RUN pip install --upgrade pip -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com \
    && pip install -r requirements-prod.txt -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com

COPY . /app

RUN mkdir -p /app/workspace/uploads /app/workspace/downloads \
        /app/workspace/kb_chroma /app/workspace/zsk /app/workspace/datasets \
        /app/workspace/profile \
    && chmod +x /app/start_bt.sh /app/install_prod.sh /app/docker-entrypoint.py || true

EXPOSE 5100

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS http://127.0.0.1:5100/api/health || exit 1

ENTRYPOINT ["python", "/app/docker-entrypoint.py"]
CMD ["gunicorn", "-c", "gunicorn.conf.py", "asgi:app"]
