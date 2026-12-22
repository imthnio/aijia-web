#!/usr/bin/env bash
# aijia-web 一键安装脚本（Docker 版）
# 用法：
#   sudo bash install.sh
#   或：curl -fsSL https://raw.githubusercontent.com/imthnio/aijia-web/main/install.sh | sudo bash
# 可选环境变量：
#   INSTALL_DIR=/opt/aijia-web   安装目录
#   AIJIA_BIND=0.0.0.0           监听地址（0.0.0.0 允许公网直连；反代时改 127.0.0.1）
#   AIJIA_PORT=8787              对外端口
#   AIJIA_MAX_WIDTH=1280 AIJIA_FPS=15 AIJIA_VIDEO_BITRATE=1600k  转码参数
#   DOCKER_INSTALL_URL=https://get.docker.com   Docker 安装脚本地址（国内可换镜像源）
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/imthnio/aijia-web.git}"
INSTALL_DIR="${INSTALL_DIR:-/opt/aijia-web}"
AIJIA_BIND="${AIJIA_BIND:-0.0.0.0}"
AIJIA_PORT="${AIJIA_PORT:-8787}"
AIJIA_MAX_WIDTH="${AIJIA_MAX_WIDTH:-1280}"
AIJIA_FPS="${AIJIA_FPS:-15}"
AIJIA_VIDEO_BITRATE="${AIJIA_VIDEO_BITRATE:-1600k}"
DOCKER_INSTALL_URL="${DOCKER_INSTALL_URL:-https://get.docker.com}"

log() { printf '\033[1;32m[aijia]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[aijia]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo bash $0"

# ---------- 1. 基础依赖 ----------
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y git curl ca-certificates openssl
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y git curl ca-certificates openssl
elif command -v yum >/dev/null 2>&1; then
  yum install -y git curl ca-certificates openssl
elif command -v apk >/dev/null 2>&1; then
  apk add --no-cache bash git curl ca-certificates openssl
else
  die "未识别的包管理器，请手动安装 git / curl / openssl 后重试"
fi

# ---------- 2. 安装并启动 Docker ----------
if ! command -v docker >/dev/null 2>&1; then
  log "未检测到 Docker，开始安装（${DOCKER_INSTALL_URL}）..."
  curl -fsSL "$DOCKER_INSTALL_URL" | sh
fi
systemctl enable --now docker >/dev/null 2>&1 || service docker start >/dev/null 2>&1 || true
docker info >/dev/null 2>&1 || die "Docker 未运行，请检查 systemctl status docker"

if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  log "安装 Docker Compose 插件..."
  if command -v apt-get >/dev/null 2>&1; then
    apt-get install -y docker-compose-plugin || true
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y docker-compose-plugin || true
  elif command -v yum >/dev/null 2>&1; then
    yum install -y docker-compose-plugin || true
  fi
  if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
  else
    die "Docker Compose 不可用，请手动安装 docker compose 插件后重试"
  fi
fi
log "使用编排命令：$COMPOSE"

# ---------- 3. 拉取/更新代码 ----------
if [ -d "$INSTALL_DIR/.git" ]; then
  log "检测到已有仓库，执行更新：$INSTALL_DIR"
  git -C "$INSTALL_DIR" pull --ff-only
else
  log "克隆仓库到 $INSTALL_DIR"
  mkdir -p "$(dirname "$INSTALL_DIR")"
  git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi
cd "$INSTALL_DIR"

# ---------- 4. 生成 .env（保留已有密码） ----------
PASSWORD=""
if [ -f .env ]; then
  PASSWORD="$(grep -E '^AIJIA_WEB_PASSWORD=' .env | head -n1 | cut -d= -f2- || true)"
fi
if [ -z "$PASSWORD" ] || [ "$PASSWORD" = "change-this-to-a-long-random-password" ]; then
  PASSWORD="$(openssl rand -hex 16)"   # 32 位随机密码
  log "已生成新的网页访问密码"
fi

umask 077
cat > .env <<EOF
AIJIA_WEB_PASSWORD=${PASSWORD}
AIJIA_COOKIE_SECURE=0
AIJIA_TRUST_PROXY=0
AIJIA_BIND=${AIJIA_BIND}
AIJIA_MAX_WIDTH=${AIJIA_MAX_WIDTH}
AIJIA_FPS=${AIJIA_FPS}
AIJIA_VIDEO_BITRATE=${AIJIA_VIDEO_BITRATE}
EOF
chmod 600 .env

# ---------- 5. 构建并启动 ----------
log "构建镜像并启动容器（首次需几分钟）..."
$COMPOSE up -d --build

# ---------- 6. 输出访问信息 ----------
SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
[ -n "$SERVER_IP" ] || SERVER_IP="<服务器IP>"
echo
echo "================================================================"
echo " aijia-web 已启动"
echo " 访问地址 : http://${SERVER_IP}:${AIJIA_PORT}"
echo " 网页密码 : ${PASSWORD}"
echo " 安装目录 : ${INSTALL_DIR}"
echo " 查看日志 : cd ${INSTALL_DIR} && ${COMPOSE} logs -f"
echo " 更新版本 : cd ${INSTALL_DIR} && git pull && ${COMPOSE} up -d --build"
echo "================================================================"
echo " 提示：如服务器启用了防火墙/云安全组，请放行 TCP ${AIJIA_PORT}；"
echo "       公网暴露建议只放行自己的来源 IP，或改用 Caddy/Nginx + HTTPS 反代。"
