export interface Tenant {
  tenant_id: string;
  company_name: string;
  plan: "Starter" | "Pro" | "Enterprise";
  status: "active" | "overdue" | "suspended";
  qps_limit: number;
  daily_quota: number;
  daily_used: number;
  key_version: number;
  webhook_url: string;
  webhook_secret_version: number;
  ip_whitelist: string[];
}

export interface Ticket {
  ticket_id: string;
  tenant_id: string;
  title: string;
  category: string;
  priority: string;
  status: string;
  summary: string;
  created_at: string;
  updated_at: string;
}

export interface ApprovalRequest {
  approval_id: string;
  session_id: string;
  tenant_id: string;
  action_type: "request_quota_increase" | "reset_webhook_secret";
  payload: Record<string, unknown>;
  reason: string;
  status: "pending" | "approved" | "rejected";
  reviewer?: string | null;
  review_note?: string | null;
  execution_result?: Record<string, unknown> | null;
  created_at: string;
}

export interface RouteDecision {
  intent: string;
  path: string;
  model_tier: string;
  confidence: number;
  missing_slots: string[];
  reason: string;
}

export interface RagHit {
  chunk_id: string;
  source_file: string;
  section_title: string;
  chunk_type: string;
  content: string;
  score: number;
}

export interface ToolCallTrace {
  tool_name: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
  trimmed: boolean;
}

export interface ContextStats {
  tokens_before: number;
  tokens_after: number;
  compacted: boolean;
  tool_outputs_trimmed: number;
  saved_tokens: number;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}
