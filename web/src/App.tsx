import { useEffect, useState } from "react";
import {
  decideApproval,
  fetchApprovals,
  fetchTenants,
  fetchTickets,
  streamChat,
} from "./api";
import type {
  ApprovalRequest,
  ChatMessage,
  ContextStats,
  RagHit,
  RouteDecision,
  Tenant,
  Ticket,
  ToolCallTrace,
} from "./types";

type TabKey = "chat" | "approvals" | "tickets";

const PRESET_PROMPTS = [
  { label: "文档快路径", text: "Pro 套餐和 Enterprise 套餐的 QPS 上限和月费是多少？", tenant: "" },
  { label: "缺参澄清", text: "接口一直在报 429，帮我查一下日志", tenant: "" },
  { label: "429 排查 + 提额审批", text: "我们租户 tnt_acme 今天大促配额打满了，req_20261216_acme01 报 429，帮我申请临时提额到 200 万", tenant: "tnt_acme" },
  { label: "Webhook 签名 + 重置密钥", text: "租户 tnt_nova 的 req_20261216_nova01 签名校验失败，请帮我重置 Webhook 密钥", tenant: "tnt_nova" },
];

export default function App() {
  const [tab, setTab] = useState<TabKey>("chat");
  const [sessionId] = useState(() => `sess_${Math.random().toString(36).slice(2, 10)}`);
  const [tenants, setTenants] = useState<Tenant[]>([]);
  const [tickets, setTickets] = useState<Ticket[]>([]);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);

  const [selectedTenant, setSelectedTenant] = useState<string>("");
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [loading, setLoading] = useState(false);

  const [lastRoute, setLastRoute] = useState<RouteDecision | null>(null);
  const [lastRag, setLastRag] = useState<RagHit[]>([]);
  const [lastTools, setLastTools] = useState<ToolCallTrace[]>([]);
  const [lastContext, setLastContext] = useState<ContextStats | null>(null);
  const [lastLatency, setLastLatency] = useState<number | null>(null);

  const refreshAll = async () => {
    const [tList, tktList, aprList] = await Promise.all([
      fetchTenants(),
      fetchTickets(),
      fetchApprovals(),
    ]);
    setTenants(tList);
    setTickets(tktList);
    setApprovals(aprList);
  };

  useEffect(() => {
    refreshAll().catch(console.error);
  }, []);

  const handleSend = async (overrideText?: string, overrideTenant?: string) => {
    const text = (overrideText ?? input).trim();
    const tnt = overrideTenant !== undefined ? overrideTenant : selectedTenant;
    if (!text || loading) return;

    setInput("");
    setLoading(true);
    setLastRoute(null);
    setLastRag([]);
    setLastTools([]);
    setLastContext(null);
    setLastLatency(null);

    setMessages((prev) => [...prev, { role: "user", content: text }, { role: "assistant", content: "" }]);

    try {
      await streamChat(sessionId, text, tnt || null, {
        onRoute: (r) => setLastRoute(r),
        onRag: (hits) => setLastRag(hits),
        onTool: (tc) => setLastTools((prev) => [...prev, tc]),
        onContext: (ctx) => setLastContext(ctx),
        onToken: (chunk) => {
          setMessages((prev) => {
            const next = [...prev];
            const last = next[next.length - 1];
            if (last && last.role === "assistant") {
              next[next.length - 1] = { ...last, content: last.content + chunk };
            }
            return next;
          });
        },
        onDone: (meta) => {
          setLastLatency(meta.latency_ms);
          refreshAll().catch(console.error);
        },
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setMessages((prev) => {
        const next = [...prev];
        next[next.length - 1] = { role: "assistant", content: `请求异常：${msg}` };
        return next;
      });
    } finally {
      setLoading(false);
    }
  };

  const handleDecision = async (approvalId: string, decision: "approved" | "rejected") => {
    try {
      await decideApproval(
        approvalId,
        decision,
        "oncall_engineer",
        decision === "approved" ? "控制台核实后同意执行" : "条件不满足，驳回申请",
      );
      await refreshAll();
    } catch (err) {
      alert(err instanceof Error ? err.message : "操作失败");
    }
  };

  const pendingCount = approvals.filter((a) => a.status === "pending").length;

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <strong>CloudPulse</strong>
          <span>B 端技术支持与工单闭环控制台</span>
        </div>
        <nav className="tabs">
          <button className={tab === "chat" ? "active" : ""} onClick={() => setTab("chat")}>
            支持对话与链路
          </button>
          <button className={tab === "approvals" ? "active" : ""} onClick={() => setTab("approvals")}>
            人工审批队列 {pendingCount > 0 && <em className="badge">{pendingCount}</em>}
          </button>
          <button className={tab === "tickets" ? "active" : ""} onClick={() => setTab("tickets")}>
            工单与租户状态
          </button>
        </nav>
      </header>

      {tab === "chat" && (
        <main className="chat-layout">
          <section className="chat-panel">
            <div className="toolbar">
              <label>
                当前模拟租户：
                <select value={selectedTenant} onChange={(e) => setSelectedTenant(e.target.value)}>
                  <option value="">（未指定 - 测试缺参澄清）</option>
                  {tenants.map((t) => (
                    <option key={t.tenant_id} value={t.tenant_id}>
                      {t.tenant_id} · {t.company_name} ({t.plan}/{t.status})
                    </option>
                  ))}
                </select>
              </label>
              <span className="meta">会话：{sessionId}</span>
            </div>

            <div className="presets">
              {PRESET_PROMPTS.map((p) => (
                <button
                  key={p.label}
                  className="chip"
                  disabled={loading}
                  onClick={() => {
                    setSelectedTenant(p.tenant);
                    handleSend(p.text, p.tenant);
                  }}
                >
                  {p.label}
                </button>
              ))}
            </div>

            <div className="messages">
              {messages.length === 0 && (
                <div className="empty">选择上方示例问题，或输入故障/文档/配额诉求开始测试。</div>
              )}
              {messages.map((m, idx) => (
                <div key={idx} className={`msg ${m.role}`}>
                  <div className="msg-role">{m.role === "user" ? "客户" : "Support Agent"}</div>
                  <pre className="msg-body">{m.content || (loading ? "处理中..." : "")}</pre>
                </div>
              ))}
            </div>

            <form
              className="composer"
              onSubmit={(e) => {
                e.preventDefault();
                handleSend();
              }}
            >
              <input
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder="输入问题，例如：租户 tnt_acme 报 ERR_QUOTA_429，帮我查下配额..."
              />
              <button type="submit" disabled={loading}>
                {loading ? "执行中" : "发送"}
              </button>
            </form>
          </section>

          <aside className="trace-panel">
            <h3>实时执行链路</h3>

            <div className="card">
              <h4>1. 路由决策</h4>
              {lastRoute ? (
                <dl>
                  <dt>意图</dt><dd>{lastRoute.intent}</dd>
                  <dt>执行路径</dt><dd><code>{lastRoute.path}</code></dd>
                  <dt>模型档位</dt><dd>{lastRoute.model_tier}</dd>
                  <dt>原因</dt><dd>{lastRoute.reason}</dd>
                </dl>
              ) : (
                <p className="muted">暂无数据</p>
              )}
            </div>

            <div className="card">
              <h4>2. 混合检索命中 ({lastRag.length})</h4>
              {lastRag.length === 0 ? (
                <p className="muted">本轮未触发检索</p>
              ) : (
                lastRag.map((h) => (
                  <div key={h.chunk_id} className="trace-item">
                    <strong>{h.source_file}</strong> · {h.section_title} ({h.chunk_type}, score={h.score})
                  </div>
                ))
              )}
            </div>

            <div className="card">
              <h4>3. MCP 工具调用 ({lastTools.length})</h4>
              {lastTools.length === 0 ? (
                <p className="muted">本轮未调用业务工具</p>
              ) : (
                lastTools.map((tc, i) => (
                  <div key={i} className="trace-item">
                    <code>{tc.tool_name}</code> {tc.trimmed && <span className="tag">已裁剪</span>}
                    <pre className="mini">{JSON.stringify(tc.arguments)}</pre>
                  </div>
                ))
              )}
            </div>

            <div className="card">
              <h4>4. 上下文与耗时</h4>
              {lastContext ? (
                <p className="muted">
                  压缩前 {lastContext.tokens_before} tok → 压缩后 {lastContext.tokens_after} tok
                  {lastContext.compacted ? "（已触发历史压缩）" : ""}
                  {lastLatency !== null ? ` · 耗时 ${lastLatency} ms` : ""}
                </p>
              ) : (
                <p className="muted">暂无数据</p>
              )}
            </div>
          </aside>
        </main>
      )}

      {tab === "approvals" && (
        <main className="page">
          <div className="page-head">
            <h2>高危操作人工审批队列</h2>
            <button onClick={() => refreshAll()}>刷新</button>
          </div>
          {approvals.length === 0 ? (
            <div className="empty">当前没有审批记录。可在对话页触发临时提额或 Webhook 密钥重置。</div>
          ) : (
            <div className="grid">
              {approvals.map((a) => (
                <div key={a.approval_id} className="card">
                  <div className="row">
                    <strong>{a.approval_id}</strong>
                    <span className={`status ${a.status}`}>{a.status}</span>
                  </div>
                  <p>租户：<code>{a.tenant_id}</code> · 动作：<code>{a.action_type}</code></p>
                  <p>原因：{a.reason}</p>
                  <pre className="mini">{JSON.stringify(a.payload, null, 2)}</pre>
                  {a.execution_result && (
                    <pre className="mini ok">{JSON.stringify(a.execution_result, null, 2)}</pre>
                  )}
                  {a.status === "pending" && (
                    <div className="actions">
                      <button className="primary" onClick={() => handleDecision(a.approval_id, "approved")}>
                        审批通过并执行
                      </button>
                      <button className="danger" onClick={() => handleDecision(a.approval_id, "rejected")}>
                        驳回
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </main>
      )}

      {tab === "tickets" && (
        <main className="page">
          <div className="page-head">
            <h2>租户实时配额与工单看板</h2>
            <button onClick={() => refreshAll()}>刷新</button>
          </div>
          <h3>租户状态</h3>
          <table>
            <thead>
              <tr>
                <th>租户 ID</th>
                <th>公司</th>
                <th>套餐</th>
                <th>状态</th>
                <th>日配额（已用 / 上限）</th>
                <th>Webhook 密钥版本</th>
              </tr>
            </thead>
            <tbody>
              {tenants.map((t) => (
                <tr key={t.tenant_id}>
                  <td><code>{t.tenant_id}</code></td>
                  <td>{t.company_name}</td>
                  <td>{t.plan}</td>
                  <td><span className={`status ${t.status}`}>{t.status}</span></td>
                  <td>{t.daily_used.toLocaleString()} / {t.daily_quota.toLocaleString()}</td>
                  <td>v{t.webhook_secret_version}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <h3 style={{ marginTop: 24 }}>技术支持工单 ({tickets.length})</h3>
          <table>
            <thead>
              <tr>
                <th>工单号</th>
                <th>租户</th>
                <th>标题</th>
                <th>优先级</th>
                <th>状态</th>
                <th>摘要</th>
              </tr>
            </thead>
            <tbody>
              {tickets.map((t) => (
                <tr key={t.ticket_id}>
                  <td><code>{t.ticket_id}</code></td>
                  <td><code>{t.tenant_id}</code></td>
                  <td>{t.title}</td>
                  <td>{t.priority}</td>
                  <td>{t.status}</td>
                  <td>{t.summary}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </main>
      )}
    </div>
  );
}
