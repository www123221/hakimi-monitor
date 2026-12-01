# 回滚说明

## 停用（保留文件）

```bash
sudo systemctl disable --now hakimi-monitor hakimi-explain
```

## 彻底移除

```bash
sudo systemctl disable --now hakimi-monitor hakimi-explain
sudo rm -f /etc/systemd/system/hakimi-monitor.service /etc/systemd/system/hakimi-explain.service
sudo systemctl daemon-reload
sudo rm -rf /opt/hakimi-monitor /opt/hakimi-explain /var/www/hakimi-monitor
sudo rm -f /etc/nginx/.htpasswd_hakimi
```

## 恢复 Nginx

把 `/v1/` 的 `proxy_pass http://127.0.0.1:3001;` 改回 `http://127.0.0.1:3000;`，
删掉 `error_page 429/502/503/504` 两行，然后：

```bash
sudo nginx -t && sudo systemctl reload nginx
```
