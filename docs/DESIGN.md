# support-agent 架构设计文档

## 1. 背景与目标

B 端 SaaS / 云服务的技术支持工单具有明显的多模态文本与多步操作特征：
- **请求混合**：单条工单可能同时包含计费/SLA 咨询、精确报错码排查（如 `ERR_QUOTA_429`）和租户配置变更请求。
- **信息不全**：客户常常只说"接口挂了"，缺少 `tenant_id`、`request_id` 或具体报错时间，盲目调用工具只会产生噪声。
- **成本与延迟敏感**：高频文档类咨询若全部走多步 Agent 循环，会显著拉高首字延迟与 Token 成本。
- **写操作有风险**：临时提额、重置 Webhook 密钥等变更不能由模型直接执行，必须经过人工确认并留存可追溯审计记录。

本项目的核心目标是构建一个**可落地、可量化评测**的 B 端技术支持与工单闭环系统，围绕以下四个工程问题给出可复现的实现与对照指标：
1. **检索精度**：针对含报错码、参数表、版本说明的技术文档，验证 `纯向量`、`BM25`、`混合检索（RRF）` 与 `混合检索 + Reranker` 的召回差异。
2. **意图分流**：通过前置意图分类与槽位校验，将简单咨询分流至快路径、缺参请求拦截澄清，仅将复杂排查与业务办理送入 Agent 循环。
3. **上下文工程**：在多轮对话与冗长 API 日志返回场景下，控制上下文 Token 预算、裁剪冗余工具输出并维持系统前缀稳定以复用 Prompt Caching。
4. **工具执行与风控闭环**：通过标准 MCP 协议解耦业务系统；只读工具自动执行，高危写工具自动挂起进入人工审批队列，审批通过后落库并写入只追加审计日志。

## 2. 范围边界（非目标）

- 不接入真实云厂商生产环境，所有租户、配额、日志与工单数据均在本地模拟业务库（CloudPulse API 平台）中运行。
- 不引入 GraphRAG、多 Agent 复杂编排或独立长期记忆框架（如 Mem0），避免无关复杂度。
- 评测数字严格来源于脚本实测输出，不做主观估算。

## 3. 模拟业务域：CloudPulse API 平台

为保证场景真实性，项目构造了 CloudPulse API 平台的技术文档与业务数据：
- **技术文档语料（`data/docs/`）**：
  - `error_codes.md`：完整报错码对照表（鉴权、限流、Webhook、超时、计费冻结等）与排障步骤
  - `api_reference.md`：核心端点参数表、速率限制、幂等键规范与 Webhook 签名校验算法
  - `plans_and_sla.md`：套餐档位（Starter / Pro / Enterprise）、QPS 上限、SLA 赔付口径与临时提额规则
  - `troubleshooting_sop.md`：典型故障排障 SOP（429 突发限流、502 Webhook 回调失败、401 密钥轮换失效等）
- **业务数据模型**：
  - `tenants`：租户信息、套餐档位、QPS/日配额、Webhook 端点与密钥版本号、账号状态
  - `api_logs`：带 `request_id`、`tenant_id`、端点、HTTP 状态码、内部报错码、耗时、详细上下文的调用日志
  - `tickets`：支持工单（工单号、租户、分类、优先级、状态、诊断摘要）
  - `approvals`：高危操作审批单（动作名、参数、原因说明、状态 `pending / approved / rejected`、审批人与执行结果）
  - `sessions` / `messages`：多轮会话与消息历史（含上下文压缩摘要标记）
  - `doc_chunks`：文档分块、元数据、向量列（PostgreSQL pgvector）与全文检索字段
  - `audit_events`：只追加审计事件表（记录路由、检索、工具调用、审批决策与执行结果）

## 4. 目录结构

```text
support-agent/
├── compose.yaml                 # PostgreSQL (pgvector) + Redis
├── Makefile                     # 常用开发与测试命令
├── pyproject.toml               # 依赖与构建配置
├── data/
│   └── docs/                    # CloudPulse 模拟技术文档语料
├── docs/
│   └── DESIGN.md                # 架构设计文档
├── src/support_agent/
│   ├── core/                    # 配置加载、领域模型定义
│   ├── storage/                 # PostgreSQL / SQLite 双后端存储、建表与种子数据
│   ├── rag/                     # 结构感知切分、混合检索、API Embedding/Reranker（v0.2）
│   ├── router/                  # 意图识别、槽位校验、澄清与大小模型分流（v0.3）
│   ├── mcp_server/              # 标准 MCP 工具服务（v0.4）
│   ├── context/                 # Token 预算、工具输出裁剪、历史压缩（v0.4）
│   ├── agent/                   # Agent 闭环执行与审批挂起机制（v0.4）
│   └── api/                     # FastAPI 应用、健康检查、SSE 对话与审批接口
├── web/                         # React + TypeScript 轻量控制台（v0.5）
├── eval/                        # 检索、路由、端到端与 τ-bench 评测脚本（v0.2~v0.6）
└── tests/                       # 单元测试与集成测试
```

## 5. 存储与部署策略

- **生产/联调模式（`STORAGE_BACKEND=postgres`）**：通过 `compose.yaml` 启动 `pgvector/pgvector:pg16`（端口 5434）与 `redis:7-alpine`（端口 6381），向量检索走 pgvector，会话缓存与限流走 Redis。
- **轻量测试模式（`STORAGE_BACKEND=sqlite`）**：所有表结构与业务逻辑在 SQLite 下均可完整运行，保证无 Docker 环境下 `make test` 和本地快速调试零门槛通过。

## 6. 评测口径

| 评测维度 | 核心指标 | 对照方式 |
| --- | --- | --- |
| 检索层 | Recall@3 / Recall@5、MRR、NDCG@5 | 纯向量 vs BM25 vs 混合(RRF) vs 混合+Rerank |
| 路由层 | 意图分类准确率、缺参澄清识别率、快路径延迟/Token 节省比例 | 全量走 Agent vs 分流路由 |
| 端到端闭环 | 工单解决率、工具调用准确率、高危操作拦截率、上下文压缩后 Token 降幅、P50/P95 延迟 | 自建多轮工单集 + τ-bench 适配器 |
