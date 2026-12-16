# CloudPulse API v2 接口参考

Base URL：`https://api.cloudpulse.example.com/v2`

所有写请求（`POST` / `PUT` / `PATCH`）均支持通过请求头 `Idempotency-Key` 保证 24 小时内的幂等执行。

## 1. 核心接口列表

| 端点 | 方法 | 所需 Scope | 说明 |
| --- | --- | --- | --- |
| `/v2/events/ingest` | POST | `events:write` | 上报业务事件（单次最多 500 条，Body 上限 2MB） |
| `/v2/events/query` | POST | `events:read` | 按时间窗口与租户维度查询事件明细 |
| `/v2/exports` | POST | `exports:write` | 创建异步离线导出任务（返回 `job_id`） |
| `/v2/webhooks/config` | PUT | `webhooks:write` | 更新回调 URL 与订阅事件列表 |
| `/v2/usage/summary` | GET | `usage:read` | 查询当日配额消耗与分钟级 QPS 峰值 |

## 2. 幂等键规范（Idempotency-Key）

- 长度限制：16~64 个可见 ASCII 字符，建议使用 UUIDv4。
- 相同 `Idempotency-Key` 搭配相同请求体在 24 小时内重复提交，直接返回首次执行结果（HTTP 200/201）。
- 相同 `Idempotency-Key` 但请求体摘要不一致时，服务端返回 `409 Conflict`（`ERR_IDEMPOTENCY_CONFLICT`）。

## 3. Webhook 签名校验规范

CloudPulse 在每次回调请求头中附带以下两个字段：
- `X-CloudPulse-Timestamp`：Unix 秒级时间戳
- `X-CloudPulse-Signature`：格式为 `v1=<hex_hmac_sha256>`

签名计算公式：

```text
payload = "{timestamp}.{raw_request_body}"
expected = HMAC_SHA256(webhook_secret, payload)
```

安全要求：
1. 接收端必须校验 `abs(now - timestamp) <= 300`（5 分钟防重放窗口）。
2. 必须使用常量时间比较函数（如 Python `hmac.compare_digest`）比对签名。
3. 重置 Webhook 密钥后，旧密钥会保留 **15 分钟双活宽限期**，随后立即失效；密钥重置属于高危操作，需要人工审批确认。
