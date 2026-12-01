# hakimi-monitor

> 给自建 LLM 中转站加一双「眼睛」和一张「嘴」：轻量探针盯健康、错误日志配中文解释、客户端报错自动附一行人话。

![ci](https://github.com/www123221/hakimi-monitor/actions/workflows/ci.yml/badge.svg)
![license](https://img.shields.io/badge/license-MIT-blue)
![python](https://img.shields.io/badge/python-3.10%2B-informational)
![memory](https://img.shields.io/badge/内存-约%2025%20MB-brightgreen)

## 它解决什么问题

自建 API 中转站（New-API / One-API 等）出错时，客户端只会甩一段英文 JSON。这个项目做三件事：

1. **探针**：每 30 秒探测一次 `/api/status`，记录状态与延迟
2. **解释器**：扫 Nginx 错误日志与 systemd 日志，给每条错误配 10–25 字中文解释，输出脱敏 JSON
3. **垫片**：在 Nginx 与 New-API 之间加一层只处理非 2xx 的小代理，把 `💡 解释：…` 追加到错误 `message` 末尾；200 与 SSE 原样流式透传

## 架构

```mermaid
flowchart LR
    C["客户端<br/>kelivo / ChatBox"] -->|HTTPS| N["Nginx"]
    N -->|"/v1/*"| S["错误解释垫片<br/>127.0.0.1:3001"]
    N -->|"/api/*, 控制台"| A["New-API<br/>127.0.0.1:3000"]
    S -->|"非 2xx 改写"| A
    M["hakimi-monitor<br/>每 30s"] -->|探针| A
    M -->|读日志| L["nginx error.log<br/>journald"]
    M --> J["/tmp/hakimi_status_errors.json"]
    W["状态页<br/>/monitor/"] -->|fetch| J
```

### 错误解释示例

```json
{
  "error": {
    "message": "Invalid token (request id: ...)\n💡 解释：鉴权失败：令牌无效或未登录",
    "type": "new_api_error"
  }
}
```

## 目录结构

```
hakimi-monitor/
├── monitor/
│   ├── monitor.py                 # 探针 + 日志解释器
│   └── hakimi-monitor.service     # 常驻服务模板
├── explain/
│   ├── shim.py                    # 非 2xx 改写垫片
│   ├── hakimi-explain.service     # 垫片服务模板
│   └── nginx-explain.conf         # Nginx 路由示例（脱敏）
├── web/
│   └── index.html                 # 状态页（自动刷新）
├── deploy/
│   ├── install.sh                 # 一键安装
│   └── rollback.md                # 停用 / 回滚
├── README.md
└── .gitignore
```

## 快速开始

```bash
git clone https://github.com/<you>/hakimi-monitor.git
cd hakimi-monitor
sudo bash deploy/install.sh
```

安装脚本会：装文件、起两个 systemd 服务、生成监控页密码，并提示你把 `explain/nginx-explain.conf` 合并进现有站点配置。

然后：

```bash
sudo nginx -t && sudo systemctl reload nginx
```

访问 `https://your-gateway.example.com/monitor/`（用户名 `hakimi`，密码安装时打印）。

## 配置项

| 位置 | 名称 | 说明 |
|---|---|---|
| `monitor/monitor.py` | `OUT` | JSON 输出路径，默认 `/tmp/hakimi_status_errors.json` |
| `monitor/monitor.py` | `INTERVAL` | 探测间隔（秒），默认 30 |
| `monitor/monitor.py` | `NGINX_ERR` | Nginx 错误日志路径 |
| `explain/shim.py` | `UPSTREAM` | New-API 地址，默认 `127.0.0.1:3000` |
| `explain/shim.py` | `LISTEN` | 垫片监听地址，默认 `127.0.0.1:3001` |

## 错误解释规则

| 状态码 / 关键字 | 解释 |
|---|---|
| 429 | 请求过于频繁：额度或每分钟限流 |
| 503 | 上游拥堵或暂时不可用 |
| 502 / 504 | 网关错误 / 上游超时 |
| 401 / 403 | 鉴权失败 / 无权限访问 |
| 404 | 接口或模型不存在 |
| `Software caused connection abort` | 连接被中断 |
| `upstream prematurely closed` | 上游提前关闭连接 |

要加自己的规则，改 `monitor.py` 的 `EXPLAINS` 和 `shim.py` 的 `EXPLAIN` 即可。

## 脱敏

导出包中所有真实信息已替换为占位符：

- 域名 → `your-gateway.example.com`
- 密码 → `YOUR_PASSWORD`（安装时随机生成）
- 路径 / 端口按需自行调整

`monitor.py` 输出前会清洗：`sk-***`、邮箱、`Bearer ***`、`/opt|/etc|/root|/var` 路径、公网 IP、长随机串。

## 安全提醒

- 状态页务必加认证（示例用 Nginx Basic Auth），不要裸奔
- `/tmp` 下的 JSON 只读给本机 Nginx，别对外暴露目录
- 垫片只监听 `127.0.0.1`，绝不要绑 `0.0.0.0`
- 生产改动前先备份 Nginx 配置

## License

MIT
