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
4. **用量卡片**：从 New-API 的 `logs` 表与 Nginx 访问日志汇总今日请求、429、Token、额度与模型分布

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

安装脚本会：

1. 装文件、起两个 systemd 服务（`hakimi-monitor`、`hakimi-explain`）
2. 生成 Nginx 片段
3. 生成监控页 Basic Auth 密码文件（属主按 `NGINX_USER`/`NGINX_GROUP` 自动探测）
4. 打印初始密码（**只显示一次**，也可用 `MONITOR_PASS=...` 指定）

### Nginx 配置分三段放

| 片段 | 放到哪 | 内容 |
|---|---|---|
| `explain/nginx-http-limits.conf` | `http {}`（安装后位于 `/etc/nginx/conf.d/hakimi-limits.conf`） | `map`、`limit_req_zone` |
| `explain/nginx-v1-server.conf` | 站点 `server {}` 内 `include /etc/nginx/snippets/hakimi-v1.conf;` | `/v1/` 转发到垫片 + 429/502 兜底 |
| `explain/nginx-monitor-server.conf` | 同一 `server {}` 内 `include /etc/nginx/snippets/hakimi-monitor.conf;` | `/monitor/` 页面与 JSON + Basic Auth |

> `limit_req_zone` 是 **http 级指令**，放进 `server {}` 会导致 `nginx -t` 失败。

```bash
sudo nginx -t && sudo systemctl reload nginx
```

访问 `https://your-gateway.example.com/monitor/`（用户名 `hakimi`，密码为安装时打印的那一串）。

**在 `nginx -t` 通过并 reload 之前，不要把监控页端口对外开放。**

### 监控数据权限

`monitor.py` 默认把 JSON 写成 `640`，属组取 `MONITOR_JSON_GROUP`（安装时自动设为 Nginx 用户组），因此 Nginx 能读、其他用户不能读。写入使用同目录临时文件 + `os.replace`，失败会写 systemd 日志。

## 配置项

| 位置 | 名称 | 说明 |
|---|---|---|
| `monitor/monitor.py` | `OUT` | JSON 输出路径，默认 `/tmp/hakimi_status_errors.json` |
| `monitor/monitor.py` | `INTERVAL` | 探测间隔（秒），默认 30 |
| `monitor/monitor.py` | `NGINX_ERR` | Nginx 错误日志路径 |
| `explain/shim.py` | `UPSTREAM` | New-API 地址，默认 `127.0.0.1:3000` |
| `explain/shim.py` | `LISTEN` | 垫片监听地址，默认 `127.0.0.1:3001` |

## 额度与用量卡片

状态页顶部卡片数据来自两处（只读，不写库）：

| 指标 | 来源 |
|---|---|
| 今日请求 / 成功 / 429 | Nginx `access.log` 中 `/v1/` 的记录 |
| Token 消耗（入/出） | New-API `logs` 表 `type=2` 的 `prompt_tokens` + `completion_tokens` |
| 已用额度点数 | 同上，`SUM(quota)` |
| 模型分布 | 同上，按 `model_name` 分组 |
| 额度上限 | `users.quota`；令牌是否无限看 `tokens.unlimited_quota` |

> 卡片中明确标注：**当前为 Google 免费层，按每分钟/每日请求次数与 Token 配额限制（非固定美元余额）**。

可配置环境变量：`MONITOR_DB`、`MONITOR_ACCESS_LOG`、`MONITOR_TZ`（默认 `Asia/Shanghai`）。

## 主界面监控入口

Nginx 在 New-API 的 HTML 响应里注入一个右下角悬浮胶囊（`sub_filter`，不改源码、不影响 `/v1/`）：

```nginx
sub_filter '</body>' '<a id="hk-mon" href="/monitor/" ...>📊 监控状态</a></body>';
```

点击新标签页打开 `/monitor/`，与状态页共用 Basic Auth。

## 请求预处理

垫片在转发前对 JSON 请求体做两项统一处理（解析失败或非对话接口原样透传）：

1. **Gemini 安全阈值**：`model` 含 `gemini` 时注入 `safetySettings`，五类 `HARM_CATEGORY_*` 全部 `BLOCK_NONE`
2. **动态系统前置指令**：开启后把 `/opt/hakimi-monitor/custom_system_prompt.txt` 合并进 `messages` 的 system 消息（无则插入，已含则跳过）

| 环境变量 | 说明 |
|---|---|
| `ENABLE_CUSTOM_SYSTEM_PROMPT=true` | 开启前置指令 |
| `CUSTOM_PROMPT_FILE` | 提示词文件路径 |
| `CUSTOM_PROMPT_EXCLUDE_MODELS` | 逗号分隔的排除模型 |

提示词文件修改后**无需重启**，下一次请求自动生效（按 mtime 缓存）。

验证：`journalctl -u hakimi-explain -n 20 | grep rewritten`，会显示 `flags=gemini-safety,system-prompt`。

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

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试使用本地 mock upstream 和临时端口，不需要真实 API Key 或生产服务器，覆盖：

- 错误 JSON 改写（标准/字符串/普通 message/纯文本/已含解释）
- 请求体转发、chunked、长度冲突、超限 413
- 200、SSE、204、304、HEAD 的响应处理
- 非 2xx 响应头保留（Retry-After / WWW-Authenticate / Request-Id）与 Content-Length 重算
- 上游不可达时的 502 兜底
- Nginx 片段上下文与脱敏扫描

## 脱敏

导出包中所有真实信息已替换为占位符：

- 域名 → `your-gateway.example.com`
- 密码 → `YOUR_PASSWORD`（安装时随机生成）
- 路径 / 端口按需自行调整

`monitor.py` 输出前会清洗：`sk-***`、邮箱、`Bearer ***`、`/opt|/etc|/root|/var` 路径、公网 IP、长随机串。

## 安全提醒

- 状态页务必加认证（`nginx-monitor-server.conf` 已内置 Basic Auth），不要裸奔
- 安装脚本不会把密码写进日志文件；终端打印仅一次，请立即保存
- `/tmp` 下的 JSON 只读给本机 Nginx，别对外暴露目录
- 垫片只监听 `127.0.0.1`，绝不要绑 `0.0.0.0`
- 生产改动前先备份 Nginx 配置

## License

MIT
