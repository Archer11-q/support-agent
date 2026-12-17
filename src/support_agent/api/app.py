from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from support_agent import __version__
from support_agent.agent.runner import SupportAgentRunner
from support_agent.core.config import Settings, get_settings
from support_agent.rag.retriever import HybridRetriever, SearchMode
from support_agent.router.intent_router import IntentRouter
from support_agent.storage.db import SupportStore
from support_agent.storage.seed import seed_demo_data


class ChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    tenant_id: str | None = None


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reviewer: str = Field(..., min_length=1)
    review_note: str = ""


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    store = SupportStore(cfg)
    retriever = HybridRetriever(settings=cfg)
    router = IntentRouter(settings=cfg)
    runner = SupportAgentRunner(store=store, retriever=retriever, router=router, settings=cfg)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.init_schema()
        seed_demo_data(store)
        if cfg.docs_dir.exists():
            retriever.index_directory(cfg.docs_dir)
        yield

    app = FastAPI(
        title="support-agent",
        version=__version__,
        description="CloudPulse B 端技术支持与工单闭环 Agent 服务",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.settings = cfg
    app.state.store = store
    app.state.retriever = retriever
    app.state.runner = runner

    @app.get("/healthz")
    def healthz():
        db_ok, db_msg = store.check_db()
        redis_ok, redis_msg = store.check_redis()
        status = "ok" if db_ok else "degraded"
        return {
            "status": status,
            "version": __version__,
            "backend": cfg.storage_backend,
            "db": db_msg,
            "redis": redis_msg,
            "redis_ok": redis_ok,
        }

    @app.get("/api/tenants")
    def list_tenants():
        return {"items": [t.model_dump(mode="json") for t in store.list_tenants()]}

    @app.get("/api/tickets")
    def list_tickets(tenant_id: str | None = None):
        return {"items": [t.model_dump(mode="json") for t in store.list_tickets(tenant_id)]}

    @app.get("/api/approvals")
    def list_approvals(status: str | None = None):
        return {"items": [a.model_dump(mode="json") for a in store.list_approvals(status)]}

    @app.post("/api/approvals/{approval_id}/decide")
    def decide_approval(approval_id: str, req: ApprovalDecisionRequest):
        try:
            updated = store.decide_approval(
                approval_id=approval_id,
                decision=req.decision,
                reviewer=req.reviewer,
                review_note=req.review_note,
            )
            return updated.model_dump(mode="json")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sessions/{session_id}/audit")
    def session_audit(session_id: str):
        events = store.list_audit_events(session_id)
        return {"session_id": session_id, "items": [e.model_dump(mode="json") for e in events]}

    @app.get("/api/rag/search")
    def rag_search(q: str, top_k: int = 5, mode: SearchMode = "hybrid_rerank"):
        hits = retriever.search(q, top_k=top_k, mode=mode)
        return {"query": q, "mode": mode, "items": [h.model_dump(mode="json") for h in hits]}

    @app.get("/api/router/classify")
    def classify_intent(q: str, tenant_id: str | None = None):
        decision = router.route(q, session_tenant_id=tenant_id)
        return decision.model_dump(mode="json")

    @app.post("/api/chat")
    def chat(req: ChatRequest):
        result = runner.run_turn(
            session_id=req.session_id,
            user_message=req.message,
            tenant_id=req.tenant_id,
        )
        return result.model_dump(mode="json")

    @app.post("/api/chat/stream")
    async def chat_stream(req: ChatRequest):
        return StreamingResponse(
            runner.stream_turn(
                session_id=req.session_id,
                user_message=req.message,
                tenant_id=req.tenant_id,
            ),
            media_type="text/event-stream",
        )

    return app


app = create_app()
