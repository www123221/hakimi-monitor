#!/usr/bin/env bash
# 一键安装（需 root）
# 用法：sudo bash deploy/install.sh [/path/to/repo]
# 可选环境变量：
#   MONITOR_PASS   监控页初始密码（不填则随机生成）
#   NGINX_USER     Nginx 运行用户（默认自动探测 www-data / nginx / http）
#   NGINX_GROUP    对应组（默认与用户相同）
set -euo pipefail

REPO_DIR="${1:-$(cd "$(dirname "$0")/.." && pwd)}"

if [[ $EUID -ne 0 ]]; then
  echo "请用 root 运行：sudo bash deploy/install.sh" >&2
  exit 1
fi

# --- 探测 Nginx 运行用户 ---
if [[ -z "${NGINX_USER:-}" ]]; then
  for u in www-data nginx http; do
    if id -u "$u" >/dev/null 2>&1; then NGINX_USER="$u"; break; fi
  done
fi
NGINX_GROUP="${NGINX_GROUP:-${NGINX_USER:-root}}"
if [[ -z "${NGINX_USER:-}" ]]; then
  echo "[!] 找不到 www-data/nginx/http 用户，请设置 NGINX_USER 后重跑" >&2
  exit 1
fi
echo "[i] Nginx 用户：$NGINX_USER:$NGINX_GROUP"

echo "[1/5] 安装程序文件"
install -d /opt/hakimi-monitor /opt/hakimi-explain /var/www/hakimi-monitor
install -m 755 "$REPO_DIR/monitor/monitor.py" /opt/hakimi-monitor/monitor.py
install -m 755 "$REPO_DIR/explain/shim.py"   /opt/hakimi-explain/shim.py
install -m 644 "$REPO_DIR/web/index.html"    /var/www/hakimi-monitor/index.html

echo "[2/5] 写入服务环境变量"
cat > /etc/hakimi-monitor.env <<EOF
MONITOR_JSON_PATH=/tmp/hakimi_status_errors.json
MONITOR_JSON_MODE=640
MONITOR_JSON_GROUP=$NGINX_GROUP
EOF
chmod 644 /etc/hakimi-monitor.env
cat > /etc/hakimi-explain.env <<'EOF'
SHIM_UPSTREAM_HOST=127.0.0.1
SHIM_UPSTREAM_PORT=3000
SHIM_LISTEN_HOST=127.0.0.1
SHIM_LISTEN_PORT=3001
EOF
chmod 644 /etc/hakimi-explain.env

echo "[3/5] 安装 systemd 服务"
install -m 644 "$REPO_DIR/monitor/hakimi-monitor.service" /etc/systemd/system/hakimi-monitor.service
install -m 644 "$REPO_DIR/explain/hakimi-explain.service" /etc/systemd/system/hakimi-explain.service
systemctl daemon-reload
systemctl enable --now hakimi-monitor hakimi-explain

echo "[4/5] 生成 Nginx 片段与监控页认证"
install -d /etc/nginx/snippets
install -m 644 "$REPO_DIR/explain/nginx-http-limits.conf"   /etc/nginx/conf.d/hakimi-limits.conf
install -m 644 "$REPO_DIR/explain/nginx-v1-server.conf"     /etc/nginx/snippets/hakimi-v1.conf
install -m 644 "$REPO_DIR/explain/nginx-monitor-server.conf" /etc/nginx/snippets/hakimi-monitor.conf

PASS="${MONITOR_PASS:-$(head -c 9 /dev/urandom | base64 | tr -d '/+=' | head -c 12)}"
printf 'hakimi:%s\n' "$(openssl passwd -apr1 "$PASS")" > /etc/nginx/.htpasswd_hakimi
chown "root:$NGINX_GROUP" /etc/nginx/.htpasswd_hakimi
chmod 640 /etc/nginx/.htpasswd_hakimi

echo "[5/5] 完成"
echo
echo "  请在你的站点 server {} 内加入两行："
echo "      include /etc/nginx/snippets/hakimi-v1.conf;"
echo "      include /etc/nginx/snippets/hakimi-monitor.conf;"
echo "  然后执行：sudo nginx -t && sudo systemctl reload nginx"
echo
echo "  监控页：https://<你的域名>/monitor/   用户：hakimi"
echo "  初始密码：$PASS   （只显示这一次，请立即保存；可用 MONITOR_PASS 指定）"
echo
echo "  未完成上述 include 与 nginx -t 前，不要对外开放监控页。"
