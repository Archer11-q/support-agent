from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from support_agent import __version__
from support_agent.core.config import Settings, get_settings
from support_agent.rag.retriever import HybridRetriever, SearchMode
from support_agent.router.intent_router import IntentRouter
from support_agent.storage.db import SupportStore
from support_agent.storage.seed import seed_demo_data


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    store = SupportStore(cfg)
    retriever = HybridRetriever(settings=cfg)
    router = IntentRouter(settings=cfg)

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

    @app.get("/api/rag/search")
    def rag_search(q: str, top_k: int = 5, mode: SearchMode = "hybrid_rerank"):
        hits = retriever.search(q, top_k=top_k, mode=mode)
        return {"query": q, "mode": mode, "items": [h.model_dump(mode="json") for h in hits]}

    @app.get("/api/router/classify")
    def classify_intent(q: str, tenant_id: str | None = None):
        decision = router.route(q, session_tenant_id=tenant_id)
        return decision.model_dump(mode="json")

    return app


app = create_app()
