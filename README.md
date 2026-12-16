# support-agent

面向 B 端 SaaS / 云服务场景的技术支持与工单闭环 Agent（模拟业务平台：**CloudPulse API 平台**）。

项目针对企业技术支持中的典型多轮工单场景——客户在一次咨询中混合提出文档规则疑问、接口报错排查和配额/配置变更需求——构建了一套包含**意图分流、混合检索与重排、上下文压缩、MCP 工具执行与人工审批**的完整服务与评测闭环。

## 核心架构

```text
用户请求 / 多轮工单
        │
        ▼
┌───────────────────────────────────────────┐
│  1. 意图识别与分流路由 (Router)            │
│  faq_doc / troubleshoot / action / clarify│
└───────┬──────────────────────────┬────────┘
        │ 快路径（简单规则/文档）   │ 深度路径（排查 / 业务执行）
        ▼                          ▼
┌──────────────────┐    ┌───────────────────────────────────┐
│ 2. 高级 RAG 检索  │    │ 3. Agent 闭环执行 + 上下文引擎     │
│ 结构切分 + BM25   │───▶│ Token 预算 / 日志裁剪 / 历史压缩   │
│ + pgvector + RRF  │    │ MCP 工具调用（租户/日志/配额/工单）│
│ + API Reranker   │    └─────────────────┬─────────────────┘
└──────────────────┘                      │ 高危写操作（提额/重置密钥）
                                          ▼
                               ┌─────────────────────────┐
                               │ 4. 人工审批队列 + 审计流  │
                               │ 挂起待审 -> 通过后才执行  │
                               └─────────────────────────┘
```

## 技术栈

- **后端与流式服务**：Python 3.11、FastAPI、SSE（Server-Sent Events）
- **模型与检索**：DeepSeek（OpenAI 兼容接口）、Embedding API + Reranker API、`rank-bm25` + `pgvector`
- **工具协议**：Model Context Protocol（MCP）
- **存储**：PostgreSQL（pgvector）+ Redis（Docker Compose 一键编排；支持 SQLite 本地轻量模式）
- **前端控制台**：React + TypeScript + Vite（规划中，v0.5.0）
- **评测体系**：检索评测（Recall@K / MRR / NDCG）、路由评测、端到端多轮工单评测与 τ-bench 适配器

## 版本迭代

- **v0.1.0**（当前）：工程骨架、架构设计、Docker Compose（pgvector + Redis）、双存储抽象与 Schema、CloudPulse 模拟业务域与技术文档语料
- **v0.2.0**：Markdown/表格感知切分、BM25 + 向量混合检索、API Reranker 与检索对照评测
- **v0.3.0**：意图识别、大小模型分流路由、缺参反问澄清与路由评测
- **v0.4.0**：标准 MCP Server、上下文压缩与预算管理、Agent 闭环、SSE 接口与高危审批流
- **v0.5.0**：React 轻量 Web 控制台（流式对话与链路追踪、工单看板、审批队列）
- **v0.6.0**：端到端多轮评测与 τ-bench 适配器、完整评测报告与文档收口

## 快速开始

```bash
# 1. 安装依赖（Python 3.11 + uv）
make setup

# 2. 复制环境变量并按需填写 API Key
cp .env.example .env

# 3. 启动 PostgreSQL (pgvector) 与 Redis（本地未启用 Docker 可将 STORAGE_BACKEND 设为 sqlite）
make db-up
make db-init

# 4. 启动 API 服务
make run

# 5. 运行测试与代码检查
make test
make lint
```

详细设计见 [docs/DESIGN.md](docs/DESIGN.md)。
