import type {
  ApprovalRequest,
  ContextStats,
  RagHit,
  RouteDecision,
  Tenant,
  Ticket,
  ToolCallTrace,
} from "./types";

const API_BASE = "";

export async function fetchTenants(): Promise<Tenant[]> {
  const res = await fetch(`${API_BASE}/api/tenants`);
  const data = await res.json();
  return data.items ?? [];
}

export async function fetchTickets(): Promise<Ticket[]> {
  const res = await fetch(`${API_BASE}/api/tickets`);
  const data = await res.json();
  return data.items ?? [];
}

export async function fetchApprovals(): Promise<ApprovalRequest[]> {
  const res = await fetch(`${API_BASE}/api/approvals`);
  const data = await res.json();
  return data.items ?? [];
}

export async function decideApproval(
  approvalId: string,
  decision: "approved" | "rejected",
  reviewer: string,
  reviewNote: string,
): Promise<ApprovalRequest> {
  const res = await fetch(`${API_BASE}/api/approvals/${approvalId}/decide`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision, reviewer, review_note: reviewNote }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "请求失败" }));
    throw new Error(err.detail || "审批提交失败");
  }
  return res.json();
}

export interface StreamHandlers {
  onRoute: (route: RouteDecision) => void;
  onRag: (hits: RagHit[]) => void;
  onTool: (tool: ToolCallTrace) => void;
  onContext: (stats: ContextStats) => void;
  onToken: (text: string) => void;
  onDone: (meta: { latency_ms: number; used_llm: boolean }) => void;
}

export async function streamChat(
  sessionId: string,
  message: string,
  tenantId: string | null,
  handlers: StreamHandlers,
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: sessionId,
      message,
      tenant_id: tenantId || null,
    }),
  });
  if (!res.ok || !res.body) {
    throw new Error(`流式接口返回异常: ${res.status}`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";

    for (const block of blocks) {
      const lines = block.split("\n");
      let eventName = "";
      let dataStr = "";
      for (const line of lines) {
        if (line.startsWith("event:")) eventName = line.slice(6).trim();
        if (line.startsWith("data:")) dataStr += line.slice(5).trim();
      }
      if (!eventName || !dataStr) continue;
      const payload = JSON.parse(dataStr);
      if (eventName === "route") handlers.onRoute(payload);
      else if (eventName === "rag") handlers.onRag(payload);
      else if (eventName === "tool") handlers.onTool(payload);
      else if (eventName === "context") handlers.onContext(payload);
      else if (eventName === "token") handlers.onToken(payload.text ?? "");
      else if (eventName === "done") handlers.onDone(payload);
    }
  }
}
