# CloudPulse 常见故障标准排障手册（SOP）

## SOP-01：接口持续返回 429（限流或配额耗尽）

排查步骤：
1. 获取客户的 `tenant_id` 与至少一条报错的 `request_id`（若客户未提供，先礼貌追问，不要盲猜）。
2. 调用日志工具查询 `request_id` 对应的错误码，区分 `ERR_RATE_LIMIT_QPS`（瞬时超速）与 `ERR_QUOTA_429`（日配额耗尽）。
3. 调用配额查询工具核对当日已用额度与剩余额度。
4. 若为 `ERR_RATE_LIMIT_QPS`：指导客户接入指数退避重试，检查定时任务是否集中整点触发。
5. 若为 `ERR_QUOTA_429`：
   - 核对租户套餐档位与账号状态；
   - 若客户为 Pro / Enterprise 且状态正常并提出临时提额需求，创建提额审批单（不直接修改配额），同时创建跟踪工单；
   - 若为 Starter 租户，明确告知不支持临时提额并给出升级 Pro 的说明。

## SOP-02：Webhook 回调失败（502 / 504 / 签名错误）

排查步骤：
1. 确认 `tenant_id` 与失败的 `request_id`（或回调时间范围）。
2. 查询 API 日志确认具体报错码：
   - `ERR_WEBHOOK_TIMEOUT_504`：查看日志中的 `latency_ms`，提示客户接收端须在 5 秒内返回 2xx，建议异步解耦处理。
   - `ERR_WEBHOOK_502`：检查日志中的下游状态码与 TLS 错误详情。
   - `ERR_WEBHOOK_SIG_MISMATCH`：核对租户 `webhook_secret_version`，确认是否存在密钥轮换不同步；若客户确认需要重置密钥，发起密钥重置审批单（高危操作，必须经人工审批）。
3. 排查完成后，如需持续跟进则创建支持工单并记录已核查的 `request_id`。

## SOP-03：接口返回 401 / 403 鉴权失败

排查步骤：
1. 通过日志确认具体错误码（`ERR_AUTH_401`、`ERR_AUTH_KEY_REVOKED`、`ERR_AUTH_IP_DENIED`、`ERR_AUTH_SCOPE_403`）。
2. 若为 `ERR_AUTH_IP_DENIED`，从日志中提取被拒绝的 `client_ip`，对比租户当前 IP 白名单并告知客户差异。
3. 若为 `ERR_AUTH_KEY_REVOKED`，核对租户当前生效的 `key_version`，提示客户更新环境变量中的旧密钥。
4. 严禁在对话中输出任何完整明文密钥。
