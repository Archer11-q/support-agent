# CloudPulse API 错误码与排障手册

本文档列出 CloudPulse API 平台（v2）核心错误码、触发条件及标准排查路径。所有错误响应均返回标准 JSON 结构：

```json
{
  "error": {
    "code": "ERR_QUOTA_429",
    "message": "Daily request quota exceeded for tenant",
    "request_id": "req_20261215_9f8a1b",
    "retry_after_seconds": 60
  }
}
```

## 1. 鉴权与权限类（401 / 403）

| 错误码 | HTTP 状态 | 触发原因 | 建议处理方式 |
| --- | --- | --- | --- |
| `ERR_AUTH_401` | 401 | `Authorization: Bearer <token>` 缺失、格式非法或已过期 | 检查请求头前缀是否为 `Bearer `，确认 Token 未超过 24 小时有效期 |
| `ERR_AUTH_KEY_REVOKED` | 401 | 使用的 API Key 已被轮换或吊销 | 在控制台核对当前生效的 `key_version`，替换旧密钥 |
| `ERR_AUTH_IP_DENIED` | 403 | 来源 IP 不在租户白名单中 | 检查出口 NAT IP 变化，并由租户管理员更新 IP 白名单 |
| `ERR_AUTH_SCOPE_403` | 403 | Token 缺少当前端点所需的 Scope（如 `webhooks:write`） | 重新签发包含对应 Scope 的服务账号凭证 |

## 2. 限流与配额类（429）

| 错误码 | HTTP 状态 | 触发原因 | 建议处理方式 |
| --- | --- | --- | --- |
| `ERR_RATE_LIMIT_QPS` | 429 | 瞬时并发超过套餐 QPS 上限（按 1 秒滑动窗口计算） | 启用指数退避重试（初始 500ms，上限 16s），并检查是否存在批量脚本未控速 |
| `ERR_QUOTA_429` | 429 | 当日 API 调用量达到套餐日配额上限（UTC 00:00 重置） | 查询当前租户配额使用率；若为临时业务高峰，可申请临时提额（需审批）或升级套餐 |
| `ERR_CONCURRENCY_429` | 429 | 异步导出/批处理并发任务数超限（Starter=2, Pro=10, Enterprise=50） | 等待已有任务进入 `completed` 状态后再提交，或分页拆分任务 |

## 3. Webhook 回调类（502 / 504）

| 错误码 | HTTP 状态 | 触发原因 | 建议处理方式 |
| --- | --- | --- | --- |
| `ERR_WEBHOOK_502` | 502 | 客户回调地址返回非 2xx 状态码或 TLS 握手失败 | 检查接收端服务健康状态与证书链；Webhook 要求 5 秒内返回 2xx |
| `ERR_WEBHOOK_SIG_MISMATCH` | 400 | 回调签名校验失败，通常因密钥轮换后接收端未更新 `X-CloudPulse-Signature` 密钥 | 核对租户当前 `webhook_secret_version`，必要时申请重置 Webhook 密钥（高危操作，需人工审批） |
| `ERR_WEBHOOK_TIMEOUT_504` | 504 | 客户回调端响应超过 5000ms 超时阈值 | 接收端应先落队列并立即返回 `202 Accepted`，避免同步处理耗时逻辑 |

## 4. 计费与账号状态类（402 / 423）

| 错误码 | HTTP 状态 | 触发原因 | 建议处理方式 |
| --- | --- | --- | --- |
| `ERR_BILLING_OVERDUE` | 402 | 账单逾期超过 7 天宽限期，写接口被降级拦截 | 联系财务完成账单结算；结清后系统 5 分钟内自动恢复 |
| `ERR_TENANT_SUSPENDED` | 423 | 租户因风控或合规原因被冻结 | 需升级至二级人工支持核实冻结原因，不支持自助解冻 |
