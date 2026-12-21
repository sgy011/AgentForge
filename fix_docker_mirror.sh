#!/bin/bash
# 可选：配置 Docker 国内镜像加速后，在本目录构建
#   bash fix_docker_mirror.sh
#   docker compose up -d --build
set -e
DAEMON_JSON=/etc/docker/daemon.json
echo "写入 Docker 镜像加速（需 root）..."
mkdir -p /etc/docker
cat > "$DAEMON_JSON" <<'EOF'
{
  "registry-mirrors": [
    "https://docker.m.daocloud.io",
    "https://mirror.ccs.tencentyun.com",
    "https://hub-mirror.c.163.com"
  ]
}
EOF
systemctl daemon-reload 2>/dev/null || true
systemctl restart docker
echo "完成。请确认本目录有 Dockerfile 后执行:"
echo "  cd /www/wwwroot/agent && ls -la Dockerfile && docker compose up -d --build"
