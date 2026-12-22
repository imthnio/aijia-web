#!/usr/bin/env bash
# aijia-web 一键安装脚本（裸机 systemd 版，不依赖 Docker）
# 用法：
#   sudo bash deploy/install-native.sh
#   或：curl -fsSL https://raw.githubusercontent.com/imthnio/aijia-web/main/deploy/install-native.sh | sudo bash
# 可选环境变量：
#   INSTALL_DIR=/opt/aijia-web
#   AIJIA_HOST=0.0.0.0   监听地址（反代时改 127.0.0.1）
#   AIJIA_PORT=8787
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/imthnio/aijia-web.git}"
INSTALL_DIR="${INSTALL_DIR:-/opt/aijia-web}"
AIJIA_HOST="${AIJIA_HOST:-0.0.0.0}"
AIJIA_PORT="${AIJIA_PORT:-8787}"
ENV_FILE="/etc/aijia-web.env"
SERVICE_NAME="aijia-web"

log() { printf '\033[1;32m[aijia]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[aijia]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo bash $0"

# ---------- 1. 安装依赖 ----------
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y python3 ffmpeg git curl openssl
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y python3 ffmpeg git curl openssl
elif command -v yum >/dev/null 2>&1; then
  yum install -y epel-release || true
  yum install -y python3 ffmpeg git curl openssl
elif command -v apk >/dev/null 2>&1; then
  apk add --no-cache bash python3 ffmpeg git curl openssl
else
  die "未识别的包管理器，请手动安装 python3 / ffmpeg / git 后重试"
fi
command -v python3 >/dev/null 2>&1 || die "python3 安装失败"
command -v ffmpeg  >/dev/null 2>&1 || die "ffmpeg 安装失败"

# ---------- 2. 创建系统用户 ----------
if ! id aijia >/dev/null 2>&1; then
  log "创建系统用户 aijia"
  useradd --system --no-create-home --shell "$(command -v nologin || echo /usr/sbin/nologin)" aijia
fi

# ---------- 3. 拉取/更新代码 ----------
if [ -d "$INSTALL_DIR/.git" ]; then
  log "检测到已有仓库，执行更新：$INSTALL_DIR"
  git -C "$INSTALL_DIR" pull --ff-only
else
  log "克隆仓库到 $INSTALL_DIR"
  mkdir -p "$(dirname "$INSTALL_DIR")"
  git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi
chown -R root:root "$INSTALL_DIR"
chmod -R a+rX "$INSTALL_DIR"

# ---------- 4. 写入环境文件（保留已有密码） ----------
PASSWORD=""
if [ -f "$ENV_FILE" ]; then
  PASSWORD="$(grep -E '^AIJIA_WEB_PASSWORD=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
fi
if [ -z "$PASSWORD" ] || [ "$PASSWORD" = "change-this-to-a-long-random-password" ]; then
  PASSWORD="$(openssl rand -hex 16)"
  log "已生成新的网页访问密码"
fi

umask 077
cat > "$ENV_FILE" <<EOF
AIJIA_WEB_PASSWORD=${PASSWORD}
AIJIA_HOST=${AIJIA_HOST}
AIJIA_PORT=${AIJIA_PORT}
AIJIA_DATA_DIR=/var/lib/aijia-web
AIJIA_COOKIE_SECURE=0
AIJIA_TRUST_PROXY=0
EOF
chmod 600 "$ENV_FILE"

# ---------- 5. 安装并启动 systemd 服务 ----------
cp "$INSTALL_DIR/deploy/aijia-web.service" "/etc/systemd/system/${SERVICE_NAME}.service"
systemctl daemon-reload
systemctl enable --now "$SERVICE_NAME"
sleep 2
systemctl --no-pager --full status "$SERVICE_NAME" || true

# ---------- 6. 输出访问信息 ----------
SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
[ -n "$SERVER_IP" ] || SERVER_IP="<服务器IP>"
echo
echo "================================================================"
echo " aijia-web 已启动（systemd 服务：${SERVICE_NAME}）"
echo " 访问地址 : http://${SERVER_IP}:${AIJIA_PORT}"
echo " 网页密码 : ${PASSWORD}"
echo " 数据目录 : /var/lib/aijia-web"
echo " 查看日志 : journalctl -u ${SERVICE_NAME} -f"
echo " 更新版本 : cd ${INSTALL_DIR} && git pull && systemctl restart ${SERVICE_NAME}"
echo "================================================================"
echo " 提示：如服务器启用了防火墙/云安全组，请放行 TCP ${AIJIA_PORT}。"
