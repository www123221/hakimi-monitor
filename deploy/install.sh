#!/usr/bin/env bash
# 一键安装脚本（需 root）
# 用法：sudo bash install.sh /path/to/this/repo
set -euo pipefail
REPO_DIR="${1:-$(cd "$(dirname "$0")/.." && pwd)}"

if [[ $EUID -ne 0 ]]; then
  echo "请用 root 运行：sudo bash install.sh" >&2
  exit 1
fi

echo "[1/4] 安装探针文件"
install -d /opt/hakimi-monitor /opt/hakimi-explain /var/www/hakimi-monitor
install -m 755 "$REPO_DIR/monitor/monitor.py" /opt/hakimi-monitor/monitor.py
install -m 755 "$REPO_DIR/explain/shim.py"   /opt/hakimi-explain/shim.py
install -m 644 "$REPO_DIR/web/index.html"    /var/www/hakimi-monitor/index.html

echo "[2/4] 安装 systemd 服务"
install -m 644 "$REPO_DIR/monitor/hakimi-monitor.service" /etc/systemd/system/hakimi-monitor.service
install -m 644 "$REPO_DIR/explain/hakimi-explain.service" /etc/systemd/system/hakimi-explain.service
systemctl daemon-reload
systemctl enable --now hakimi-monitor hakimi-explain

echo "[3/4] 生成监控页基础认证"
PASS="${MONITOR_PASS:-$(head -c 9 /dev/urandom | base64 | tr -d '/+=' | head -c 12)}"
printf 'hakimi:%s\n' "$(openssl passwd -apr1 "$PASS")" > /etc/nginx/.htpasswd_hakimi
chown root:www-data /etc/nginx/.htpasswd_hakimi
chmod 640 /etc/nginx/.htpasswd_hakimi

echo "[4/4] 完成"
echo "  探针服务：systemctl status hakimi-monitor"
echo "  解释垫片：systemctl status hakimi-explain"
echo "  监控页密码：$PASS"
echo "  下一步：把 explain/nginx-explain.conf 合并进你的 New-API server 块，然后 nginx -t && systemctl reload nginx"
