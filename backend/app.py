import asyncio
import hashlib
import json
import secrets
import time
from decimal import Decimal
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from .config import Settings
from .engine import Policy, PolicyEngine, RecoveryController
from .quotes import QuoteCoordinator
from .store import Store


def create_app(settings=None):
    cfg = settings or Settings()
    policy = Policy(cfg.minimum_profit, cfg.maximum_risk, cfg.minimum_observations, cfg.quantile, cfg.max_age_seconds)
    # Namespace all economic settings; never reuse history after a route/config change.
    public = cfg.model_dump(mode="json", exclude={"api_token", "rpc_url", "db_path"})
    namespace = hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()[:16]

    @asynccontextmanager
    async def lifespan(app):
        store = Store(cfg.db_path)
        app.state.store = store
        app.state.health = {"status": "STARTING", "last_success": None, "error": None}
        initial = store.history(f"{namespace}:{cfg.loan}", 1)
        app.state.latest = initial[-1] if initial else None
        coordinator = QuoteCoordinator(cfg) if cfg.rpc_url else None

        async def observe():
            while True:
                try:
                    if store.paused():
                        app.state.health["status"] = "PAUSED"
                    else:
                        head = await coordinator.w3.eth.get_block("latest")
                        # Warm all size histories in parallel over time, before needing recovery.
                        for multiplier in (1, 0.75, 0.5):
                            loan = cfg.loan * Decimal(str(multiplier))
                            key = f"{namespace}:{loan}"
                            history = store.history(key)
                            if history and history[-1]["block"] > head["number"]:
                                store.rewind(key, 0)
                                store.event(time.time(), "REORG", key)
                                history = []
                            if history:
                                last = history[-1]
                                canonical = await coordinator.w3.eth.get_block(last["block"])
                                if canonical["hash"].to_0x_hex() != last["hash"]:
                                    # Clear the whole calibration window after a fork; a deeper
                                    # reorg must not leave noncanonical observations in the sample.
                                    store.rewind(key, 0)
                                    store.event(time.time(), "REORG", key)
                                    history = store.history(key)
                            if history and history[-1]["block"] == head["number"]:
                                continue
                            snapshot = await coordinator.collect(loan, head["number"])
                            decision = PolicyEngine().evaluate(snapshot, history, policy, time.time())
                            snapshot["decision"] = decision
                            snapshot["strategy"] = key
                            snapshot["recovery"] = RecoveryController().plan(decision["status"], loan)
                            store.add(key, snapshot)
                            if multiplier == 1:
                                app.state.latest = snapshot
                            app.state.health.update(status="OBSERVING", last_success=time.time(), error=None)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    # RPC errors can contain authenticated URLs. Expose only a safe error class.
                    code = type(error).__name__
                    app.state.health.update(status="DEGRADED", error=code)
                    store.event(time.time(), "COLLECTION_FAILED", code)
                await asyncio.sleep(cfg.poll_seconds)

        task = asyncio.create_task(observe()) if coordinator else None
        if not coordinator:
            app.state.health.update(status="NOT_CONFIGURED", error="DPI_RPC_URL is required")
        try:
            yield
        finally:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            store.db.close()

    app = FastAPI(title="ScanFlash DPI observer", lifespan=lifespan)

    def authorize(authorization: str = Header(default="")):
        if not cfg.api_token:
            raise HTTPException(503, "DPI_API_TOKEN is not configured")
        if not secrets.compare_digest(authorization, f"Bearer {cfg.api_token}"):
            raise HTTPException(401, "Unauthorized")

    @app.get("/health")
    def health():
        return {"service": "scanflash-dpi", "mode": "read_only"}

    @app.get("/v1/dashboard", dependencies=[Depends(authorize)])
    async def dashboard():
        latest = app.state.latest
        now = time.time()
        stale = not latest or now - latest["timestamp"] > cfg.max_age_seconds
        status = "PAUSED" if app.state.store.paused() else "STALE" if stale and latest else app.state.health["status"]
        candidates = [app.state.store.history(f"{namespace}:{cfg.loan * ratio}", 1)
                      for ratio in (Decimal('0.75'), Decimal('0.5'))]
        selected = latest
        if latest and latest["decision"]["status"] == "HIGH_RISK":
            for rows in candidates:
                if (rows and rows[-1]["hash"] == latest["hash"] and
                        rows[-1]["decision"]["status"] in ("GO", "SIMULATION_REQUIRED")):
                    selected = rows[-1]
                    break
        effective = dict(selected["decision"]) if selected else None
        if effective and status != "OBSERVING":
            effective.update(status="PAUSED" if status == "PAUSED" else "NO_GO",
                             reason="Current service health or freshness blocks admission")
        return {"health": {**app.state.health, "status": status}, "latest": latest,
                "selected": selected, "effective_decision": effective,
                "history": app.state.store.history(f"{namespace}:{cfg.loan}", 60),
                "execution_enabled": False, "stale": stale, "server_time": now,
                "config": {"chain_id": cfg.chain_id, "loan": str(cfg.loan), "minimum_profit": str(cfg.minimum_profit),
                           "minimum_observations": cfg.minimum_observations, "max_age_seconds": cfg.max_age_seconds},
                "recovery_candidates": candidates}

    @app.post("/v1/pause", dependencies=[Depends(authorize)])
    async def pause():
        app.state.store.pause(True)
        app.state.store.event(time.time(), "OPERATOR_PAUSE", "API bearer credential")
        return {"status": "PAUSED", "execution_enabled": False}

    @app.post("/v1/resume", dependencies=[Depends(authorize)])
    async def resume():
        app.state.store.pause(False)
        app.state.store.event(time.time(), "OPERATOR_RESUME", "API bearer credential")
        return {"status": "RESUMING", "execution_enabled": False}

    return app


app = create_app()
