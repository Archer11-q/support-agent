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
