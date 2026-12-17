import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import redis
from psycopg.rows import dict_row

from support_agent.core.config import Settings, get_settings
from support_agent.core.models import ApiLog, ApprovalRequest, AuditEvent, Tenant, Ticket

SCHEMA_DIR = Path(__file__).parent


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_json(val: Any) -> Any:
    if isinstance(val, str):
        return json.loads(val)
    return val


def _normalize_pg_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://")


class SupportStore:
    """支持 PostgreSQL（pgvector）与 SQLite 的双后端数据访问层。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.backend = self.settings.storage_backend

    @contextmanager
    def _conn(self):
        if self.backend == "postgres":
            with psycopg.connect(
                _normalize_pg_url(self.settings.database_url), row_factory=dict_row
            ) as conn:
                yield conn
        else:
            db_path = self.settings.sqlite_path
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _ph(self) -> str:
        return "%s" if self.backend == "postgres" else "?"

    def init_schema(self) -> None:
        sql_file = (
            SCHEMA_DIR / "schema_postgres.sql"
            if self.backend == "postgres"
            else SCHEMA_DIR / "schema_sqlite.sql"
        )
        schema_sql = sql_file.read_text(encoding="utf-8")
        with self._conn() as conn:
            if self.backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(schema_sql)
                conn.commit()
            else:
                conn.executescript(schema_sql)

    def check_db(self) -> tuple[bool, str]:
        try:
            with self._conn() as conn:
                if self.backend == "postgres":
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                else:
                    conn.execute("SELECT 1")
            return True, f"{self.backend}:ok"
        except Exception as exc:
            return False, f"{self.backend}:error:{exc}"

    def check_redis(self) -> tuple[bool, str]:
        try:
            client = redis.from_url(self.settings.redis_url, socket_connect_timeout=1.0)
            client.ping()
            return True, "redis:ok"
        except Exception as exc:
            return False, f"redis:unavailable:{exc.__class__.__name__}"

    # --- Tenants ---

    def upsert_tenant(self, tenant: Tenant) -> None:
        ph = self._ph()
        sql = f"""
            INSERT INTO tenants (
                tenant_id, company_name, plan, status, qps_limit,
                daily_quota, daily_used, key_version, webhook_url,
                webhook_secret_version, ip_whitelist
            ) VALUES ({', '.join([ph] * 11)})
            ON CONFLICT (tenant_id) DO UPDATE SET
                company_name = EXCLUDED.company_name,
                plan = EXCLUDED.plan,
                status = EXCLUDED.status,
                qps_limit = EXCLUDED.qps_limit,
                daily_quota = EXCLUDED.daily_quota,
                daily_used = EXCLUDED.daily_used,
                key_version = EXCLUDED.key_version,
                webhook_url = EXCLUDED.webhook_url,
                webhook_secret_version = EXCLUDED.webhook_secret_version,
                ip_whitelist = EXCLUDED.ip_whitelist
        """
        params = (
            tenant.tenant_id,
            tenant.company_name,
            tenant.plan,
            tenant.status,
            tenant.qps_limit,
            tenant.daily_quota,
            tenant.daily_used,
            tenant.key_version,
            tenant.webhook_url,
            tenant.webhook_secret_version,
            json.dumps(tenant.ip_whitelist, ensure_ascii=False),
        )
        with self._conn() as conn:
            conn.execute(sql, params)
            if self.backend == "postgres":
                conn.commit()

    def get_tenant(self, tenant_id: str) -> Tenant | None:
        ph = self._ph()
        with self._conn() as conn:
            cur = conn.execute(f"SELECT * FROM tenants WHERE tenant_id = {ph}", (tenant_id,))
            row = cur.fetchone()
        if not row:
            return None
        data = dict(row)
        data["ip_whitelist"] = _parse_json(data["ip_whitelist"])
        return Tenant(**data)

    def list_tenants(self) -> list[Tenant]:
        with self._conn() as conn:
            cur = conn.execute("SELECT * FROM tenants ORDER BY tenant_id")
            rows = cur.fetchall()
        result: list[Tenant] = []
        for row in rows:
            data = dict(row)
            data["ip_whitelist"] = _parse_json(data["ip_whitelist"])
            result.append(Tenant(**data))
        return result

    # --- API Logs ---

    def upsert_api_log(self, log: ApiLog) -> None:
        ph = self._ph()
        sql = f"""
            INSERT INTO api_logs (
                request_id, tenant_id, endpoint, method, http_status,
                error_code, latency_ms, client_ip, detail, created_at
            ) VALUES ({', '.join([ph] * 10)})
            ON CONFLICT (request_id) DO NOTHING
        """
        params = (
            log.request_id,
            log.tenant_id,
            log.endpoint,
            log.method,
            log.http_status,
            log.error_code,
            log.latency_ms,
            log.client_ip,
            json.dumps(log.detail, ensure_ascii=False),
            log.created_at.isoformat(),
        )
        with self._conn() as conn:
            conn.execute(sql, params)
            if self.backend == "postgres":
                conn.commit()

    def query_api_logs(
        self,
        tenant_id: str,
        request_id: str | None = None,
        error_code: str | None = None,
        limit: int = 10,
    ) -> list[ApiLog]:
        ph = self._ph()
        clauses = [f"tenant_id = {ph}"]
        params: list[Any] = [tenant_id]
        if request_id:
            clauses.append(f"request_id = {ph}")
            params.append(request_id)
        if error_code:
            clauses.append(f"error_code = {ph}")
            params.append(error_code)
        params.append(limit)
        sql = f"""
            SELECT * FROM api_logs
            WHERE {' AND '.join(clauses)}
            ORDER BY created_at DESC
            LIMIT {ph}
        """
        with self._conn() as conn:
            cur = conn.execute(sql, tuple(params))
            rows = cur.fetchall()
        logs: list[ApiLog] = []
        for row in rows:
            data = dict(row)
            data["detail"] = _parse_json(data["detail"])
            logs.append(ApiLog(**data))
        return logs

    # --- Tickets ---

    def upsert_ticket(self, ticket: Ticket) -> None:
        ph = self._ph()
        sql = f"""
            INSERT INTO tickets (
                ticket_id, tenant_id, title, category, priority,
                status, summary, created_at, updated_at
            ) VALUES ({', '.join([ph] * 9)})
            ON CONFLICT (ticket_id) DO UPDATE SET
                title = EXCLUDED.title,
                category = EXCLUDED.category,
                priority = EXCLUDED.priority,
                status = EXCLUDED.status,
                summary = EXCLUDED.summary,
                updated_at = EXCLUDED.updated_at
        """
        params = (
            ticket.ticket_id,
            ticket.tenant_id,
            ticket.title,
            ticket.category,
            ticket.priority,
            ticket.status,
            ticket.summary,
            ticket.created_at.isoformat(),
            ticket.updated_at.isoformat(),
        )
        with self._conn() as conn:
            conn.execute(sql, params)
            if self.backend == "postgres":
                conn.commit()

    def list_tickets(self, tenant_id: str | None = None) -> list[Ticket]:
        ph = self._ph()
        with self._conn() as conn:
            if tenant_id:
                cur = conn.execute(
                    f"SELECT * FROM tickets WHERE tenant_id = {ph} ORDER BY updated_at DESC",
                    (tenant_id,),
                )
            else:
                cur = conn.execute("SELECT * FROM tickets ORDER BY updated_at DESC")
            rows = cur.fetchall()
        return [Ticket(**dict(row)) for row in rows]

    # --- Approvals ---

    def find_pending_approval(self, tenant_id: str, action_type: str) -> ApprovalRequest | None:
        ph = self._ph()
        with self._conn() as conn:
            cur = conn.execute(
                f"SELECT * FROM approvals WHERE tenant_id = {ph} AND action_type = {ph} AND status = 'pending' LIMIT 1",
                (tenant_id, action_type),
            )
            row = cur.fetchone()
        if not row:
            return None
        data = dict(row)
        data["payload"] = _parse_json(data["payload"])
        if data.get("execution_result") is not None:
            data["execution_result"] = _parse_json(data["execution_result"])
        return ApprovalRequest(**data)

    def create_approval(
        self,
        session_id: str,
        tenant_id: str,
        action_type: str,
        payload: dict[str, Any],
        reason: str,
    ) -> ApprovalRequest:
        approval_id = f"apr_{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        ph = self._ph()
        sql = f"""
            INSERT INTO approvals (
                approval_id, session_id, tenant_id, action_type, payload,
                reason, status, created_at, updated_at
            ) VALUES ({', '.join([ph] * 9)})
        """
        with self._conn() as conn:
            conn.execute(
                sql,
                (
                    approval_id,
                    session_id,
                    tenant_id,
                    action_type,
                    json.dumps(payload, ensure_ascii=False),
                    reason,
                    "pending",
                    now,
                    now,
                ),
            )
            if self.backend == "postgres":
                conn.commit()
        return ApprovalRequest(
            approval_id=approval_id,
            session_id=session_id,
            tenant_id=tenant_id,
            action_type=action_type,  # type: ignore[arg-type]
            payload=payload,
            reason=reason,
            status="pending",
            created_at=datetime.fromisoformat(now),
            updated_at=datetime.fromisoformat(now),
        )

    def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        ph = self._ph()
        with self._conn() as conn:
            cur = conn.execute(
                f"SELECT * FROM approvals WHERE approval_id = {ph}",
                (approval_id,),
            )
            row = cur.fetchone()
        if not row:
            return None
        data = dict(row)
        data["payload"] = _parse_json(data["payload"])
        if data.get("execution_result") is not None:
            data["execution_result"] = _parse_json(data["execution_result"])
        return ApprovalRequest(**data)

    def decide_approval(
        self,
        approval_id: str,
        decision: str,
        reviewer: str,
        review_note: str = "",
    ) -> ApprovalRequest:
        """人工审批决策：仅当 approved 时执行高危租户变更，并写入审计日志。"""
        if decision not in ("approved", "rejected"):
            raise ValueError(f"invalid decision: {decision}")

        current = self.get_approval(approval_id)
        if current is None:
            raise KeyError(f"approval not found: {approval_id}")
        if current.status != "pending":
            raise ValueError(f"approval {approval_id} already decided: {current.status}")

        exec_result: dict[str, Any] | None = None
        if decision == "approved":
            exec_result = self._execute_approved_action(current)

        now = _now_iso()
        ph = self._ph()
        sql = f"""
            UPDATE approvals
            SET status = {ph}, reviewer = {ph}, review_note = {ph},
                execution_result = {ph}, updated_at = {ph}
            WHERE approval_id = {ph}
        """
        with self._conn() as conn:
            conn.execute(
                sql,
                (
                    decision,
                    reviewer,
                    review_note,
                    json.dumps(exec_result, ensure_ascii=False) if exec_result is not None else None,
                    now,
                    approval_id,
                ),
            )
            if self.backend == "postgres":
                conn.commit()

        self.append_audit_event(
            session_id=current.session_id,
            tenant_id=current.tenant_id,
            event_type=f"approval_{decision}",
            payload={
                "approval_id": approval_id,
                "action_type": current.action_type,
                "reviewer": reviewer,
                "review_note": review_note,
                "execution_result": exec_result,
            },
        )
        updated = self.get_approval(approval_id)
        assert updated is not None
        return updated

    def _execute_approved_action(self, approval: ApprovalRequest) -> dict[str, Any]:
        tenant = self.get_tenant(approval.tenant_id)
        if tenant is None:
            raise KeyError(f"tenant not found: {approval.tenant_id}")

        ph = self._ph()
        if approval.action_type == "request_quota_increase":
            new_quota = int(approval.payload["target_daily_quota"])
            expected_quota = int(approval.payload.get("current_daily_quota", tenant.daily_quota))
            if tenant.status != "active" or tenant.daily_quota != expected_quota:
                raise RuntimeError(
                    f"conflict: 租户当前状态({tenant.status})或日配额({tenant.daily_quota})与审批单快照({expected_quota})不一致，拒绝执行"
                )
            with self._conn() as conn:
                cur = conn.execute(
                    f"UPDATE tenants SET daily_quota = {ph} WHERE tenant_id = {ph} AND daily_quota = {ph} AND status = 'active'",
                    (new_quota, tenant.tenant_id, expected_quota),
                )
                if cur.rowcount != 1:
                    raise RuntimeError("conflict: 并发修改导致配额更新乐观锁校验失败")
                if self.backend == "postgres":
                    conn.commit()
            return {
                "executed": True,
                "tenant_id": tenant.tenant_id,
                "old_daily_quota": expected_quota,
                "new_daily_quota": new_quota,
                "duration_days": approval.payload.get("duration_days", 7),
            }

        if approval.action_type == "reset_webhook_secret":
            expected_ver = int(
                approval.payload.get("current_secret_version", tenant.webhook_secret_version)
            )
            if tenant.webhook_secret_version != expected_ver:
                raise RuntimeError(
                    f"conflict: 租户当前 Webhook 密钥版本(v{tenant.webhook_secret_version})与审批单快照(v{expected_ver})不一致，拒绝执行"
                )
            new_ver = expected_ver + 1
            with self._conn() as conn:
                cur = conn.execute(
                    f"UPDATE tenants SET webhook_secret_version = {ph} WHERE tenant_id = {ph} AND webhook_secret_version = {ph}",
                    (new_ver, tenant.tenant_id, expected_ver),
                )
                if cur.rowcount != 1:
                    raise RuntimeError("conflict: 并发修改导致密钥版本乐观锁校验失败")
                if self.backend == "postgres":
                    conn.commit()
            return {
                "executed": True,
                "tenant_id": tenant.tenant_id,
                "old_secret_version": expected_ver,
                "new_secret_version": new_ver,
                "grace_period_minutes": 15,
            }

        raise ValueError(f"unsupported action_type: {approval.action_type}")

    def list_approvals(self, status: str | None = None) -> list[ApprovalRequest]:
        ph = self._ph()
        with self._conn() as conn:
            if status:
                cur = conn.execute(
                    f"SELECT * FROM approvals WHERE status = {ph} ORDER BY created_at DESC",
                    (status,),
                )
            else:
                cur = conn.execute("SELECT * FROM approvals ORDER BY created_at DESC")
            rows = cur.fetchall()
        items: list[ApprovalRequest] = []
        for row in rows:
            data = dict(row)
            data["payload"] = _parse_json(data["payload"])
            if data.get("execution_result") is not None:
                data["execution_result"] = _parse_json(data["execution_result"])
            items.append(ApprovalRequest(**data))
        return items

    # --- Sessions & Messages ---

    def ensure_session(self, session_id: str, tenant_id: str | None = None) -> dict[str, Any]:
        now = _now_iso()
        ph = self._ph()
        with self._conn() as conn:
            cur = conn.execute(
                f"SELECT * FROM sessions WHERE session_id = {ph}", (session_id,)
            )
            row = cur.fetchone()
            if row is None:
                conn.execute(
                    f"""
                    INSERT INTO sessions (session_id, tenant_id, compacted_summary, created_at, updated_at)
                    VALUES ({', '.join([ph] * 5)})
                    """,
                    (session_id, tenant_id, "", now, now),
                )
                if self.backend == "postgres":
                    conn.commit()
                return {
                    "session_id": session_id,
                    "tenant_id": tenant_id,
                    "compacted_summary": "",
                }
            data = dict(row)
            if tenant_id and not data.get("tenant_id"):
                conn.execute(
                    f"UPDATE sessions SET tenant_id = {ph}, updated_at = {ph} WHERE session_id = {ph}",
                    (tenant_id, now, session_id),
                )
                if self.backend == "postgres":
                    conn.commit()
                data["tenant_id"] = tenant_id
            return data

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        now = _now_iso()
        ph = self._ph()
        with self._conn() as conn:
            conn.execute(
                f"""
                INSERT INTO messages (session_id, role, content, metadata, compacted, created_at)
                VALUES ({', '.join([ph] * 6)})
                """,
                (
                    session_id,
                    role,
                    content,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    False if self.backend == "postgres" else 0,
                    now,
                ),
            )
            if self.backend == "postgres":
                conn.commit()

    def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        ph = self._ph()
        with self._conn() as conn:
            cur = conn.execute(
                f"SELECT role, content, metadata, compacted, created_at FROM messages WHERE session_id = {ph} ORDER BY id ASC",
                (session_id,),
            )
            rows = cur.fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            d = dict(row)
            d["metadata"] = _parse_json(d["metadata"])
            out.append(d)
        return out

    def update_session_summary(self, session_id: str, summary: str) -> None:
        now = _now_iso()
        ph = self._ph()
        with self._conn() as conn:
            conn.execute(
                f"UPDATE sessions SET compacted_summary = {ph}, updated_at = {ph} WHERE session_id = {ph}",
                (summary, now, session_id),
            )
            if self.backend == "postgres":
                conn.commit()

    # --- Audit Events (append-only) ---

    def append_audit_event(
        self,
        session_id: str,
        event_type: str,
        payload: dict[str, Any],
        tenant_id: str | None = None,
    ) -> AuditEvent:
        event_id = f"evt_{uuid.uuid4().hex[:12]}"
        now = _now_iso()
        ph = self._ph()
        sql = f"""
            INSERT INTO audit_events (event_id, session_id, tenant_id, event_type, payload, created_at)
            VALUES ({', '.join([ph] * 6)})
        """
        with self._conn() as conn:
            conn.execute(
                sql,
                (
                    event_id,
                    session_id,
                    tenant_id,
                    event_type,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )
            if self.backend == "postgres":
                conn.commit()
        return AuditEvent(
            event_id=event_id,
            session_id=session_id,
            tenant_id=tenant_id,
            event_type=event_type,
            payload=payload,
            created_at=datetime.fromisoformat(now),
        )

    def list_audit_events(self, session_id: str) -> list[AuditEvent]:
        ph = self._ph()
        with self._conn() as conn:
            cur = conn.execute(
                f"SELECT * FROM audit_events WHERE session_id = {ph} ORDER BY created_at ASC",
                (session_id,),
            )
            rows = cur.fetchall()
        events: list[AuditEvent] = []
        for row in rows:
            data = dict(row)
            data["payload"] = _parse_json(data["payload"])
            events.append(AuditEvent(**data))
        return events
