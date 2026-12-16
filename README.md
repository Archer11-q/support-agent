# support-agent

面向 B 端 SaaS / 云服务场景的技术支持与工单闭环 Agent（模拟业务平台：**CloudPulse API 平台**）。

项目针对企业技术支持中的典型多轮工单场景——客户在一次咨询中混合提出文档规则疑问、接口报错排查和配额/配置变更需求——构建了一套包含**意图分流、混合检索与重排、上下文压缩、MCP 工具执行、高危操作人工审批与三层评测**的完整前后端服务。

## 核心架构

```text
用户请求 / 多轮工单（React 控制台 / FastAPI SSE）
        │
        ▼
┌───────────────────────────────────────────┐
│  1. 意图识别与分流路由 (IntentRouter)      │
│  faq_doc / troubleshoot / action / clarify│
└───────┬──────────────────────────┬────────┘
        │ 快路径（简单规则/文档）   │ 深度路径（排查 / 业务执行）
        ▼                          ▼
┌──────────────────┐    ┌───────────────────────────────────┐
│ 2. 高级 RAG 检索  │    │ 3. Agent 闭环 + 上下文工程         │
│ 表格感知切分      │───▶│ Token 预算 / 日志裁剪 / 历史压缩   │
│ BM25+向量+RRF    │    │ 标准 MCP 工具（租户/日志/配额/工单）│
│ + API Reranker   │    └─────────────────┬─────────────────┘
└──────────────────┘                      │ 高危写操作（提额/重置密钥）
                                          ▼
                               ┌─────────────────────────┐
                               │ 4. 人工审批队列 + 审计流  │
                               │ 挂起待审 -> 审批后执行    │
                               └─────────────────────────┘
```

## 技术栈

- **后端与流式服务**：Python 3.11、FastAPI、SSE（Server-Sent Events）
- **模型与检索**：DeepSeek（OpenAI 兼容接口）、Embedding API + Reranker API、`rank-bm25` + `jieba` + `pgvector`
- **工具协议**：Model Context Protocol（`mcp` 标准 MCP Server）
- **上下文工程**：`tiktoken` 预算统计、冗长日志结构化裁剪、多轮历史自动压缩、静态前缀布局（利于 Prompt Caching）
- **存储**：PostgreSQL（`pgvector/pgvector:pg16`）+ Redis（Docker Compose 一键编排；支持 SQLite 本地轻量模式）
- **前端控制台**：React 18 + TypeScript + Vite（流式对话与链路透视、人工审批队列、工单与租户看板）
- **评测体系**：检索四模式对照（`eval_rag.py`）、路由评测（`eval_router.py`）、端到端多轮闭环评测（`eval_e2e.py`）与 τ-bench 适配器（`tau_bench_adapter.py`）

## 版本里程碑

- `v0.1.0`：项目骨架、架构设计、Docker Compose（pgvector + Redis）、双存储 Schema（含审计只追加触发器）、CloudPulse 模拟业务语料
- `v0.2.0`：Markdown/表格感知切分、BM25 + 向量 RRF 混合检索、API Reranker 与四模式检索评测
- `v0.3.0`：两级意图路由器、槽位提取、缺参澄清门禁与路由评测
- `v0.4.0`：标准 MCP Server、上下文压缩与裁剪引擎、Agent 闭环、SSE 流式接口与高危审批流
- `v0.5.0`：React + TypeScript 轻量 Web 控制台
- `v0.6.0`：端到端多轮工单评测、τ-bench 外部基准适配器与文档收口

## 快速开始

```bash
# 1. 安装后端依赖（Python 3.11 + uv）
make setup

# 2. 复制环境变量并填写 DeepSeek / Embedding / Reranker API Key
#    若暂未启动 Docker，可将 STORAGE_BACKEND 设为 sqlite 直接单机运行
cp .env.example .env

# 3. 启动 PostgreSQL (pgvector) 与 Redis 并初始化数据
make db-up
make db-init

# 4. 启动后端 API（默认 http://localhost:8000）
make run

# 5. 启动前端控制台（默认 http://localhost:5173，已配置 /api 代理）
make web-install
make web-dev
```

### 独立运行标准 MCP Server

```bash
make mcp-run
```

## 测试与评测

```bash
# 单元测试、集成测试与代码检查
make test
make lint

# 运行全套三层评测（结果输出至 eval/outputs/）
make eval-all
```

> 说明：未配置在线 API Key 时，评测脚本会自动运行本地确定性降级路径，用于验证检索结构、路由分流、上下文压缩与审批拦截逻辑；在 `.env` 中填入真实的 DeepSeek / Embedding / Reranker Key 后，执行同一命令即可产出在线模型实测指标。

详细架构与数据模型见 [docs/DESIGN.md](docs/DESIGN.md)。
