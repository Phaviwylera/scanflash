"""Read-only ScanFlash service for market intelligence."""
import asyncio
import secrets
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException

from .config import Settings
from .quotes import QuoteCoordinator
from .store import Store
from .strategies import StrategyManager


def create_app(settings=None):
    cfg=settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        store=Store(cfg.db_path)
        manager=StrategyManager(cfg,store)
        app.state.manager=manager
        app.state.health={'status':'STARTING' if cfg.rpc_url else 'NOT_CONFIGURED','last_success':None}
        manager.load_routes()
        for route in manager.routes:
            for loan in route.loans:
                key=manager.key(route,loan)
                rows=store.history(key,1)
                if rows and 'friction' in rows[-1]:
                    manager.states[key]=rows[-1]

        app.state.published_states = dict(manager.states)

        async def observe():
            provider=QuoteCoordinator(cfg).w3
            try:
                while True:
                    try:
                        block=await provider.eth.get_block('latest')
                        rows=await manager.cycle(block)
                        app.state.published_states = dict(manager.states)
                        if rows:
                            app.state.health.update(status='OBSERVING',last_success=time.time())
                        else:
                            app.state.health['status']='DEGRADED'
                    except Exception:
                        app.state.health['status']='DEGRADED'
                    await asyncio.sleep(cfg.poll_seconds)
            finally:
                await provider.provider.disconnect()

        task=asyncio.create_task(observe()) if cfg.rpc_url else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            for coordinator in manager.coordinators.values():
                await coordinator.w3.provider.disconnect()
            store.db.close()

    app=FastAPI(title='ScanFlash market intelligence',lifespan=lifespan)

    def authorize(authorization: str=Header(default='')):
        if not cfg.api_token:
            raise HTTPException(503,'API token is not configured')
        if not secrets.compare_digest(authorization,f'Bearer {cfg.api_token}'):
            raise HTTPException(401,'Unauthorized')

    @app.get('/health')
    def health():
        return {'service':'scanflash-intelligence','mode':'read_only'}

    @app.get('/v1/dashboard',dependencies=[Depends(authorize)])
    async def dashboard():
        manager=app.state.manager
        now=time.time()
        rows=[]
        for route in manager.routes:
            for loan in route.loans:
                key=manager.key(route,loan)
                row=app.state.published_states.get(key,{})
                item={k:row[k] for k in ('block','hash','timestamp','friction','spot_inputs','forecast_uncertainty','error') if k in row}
                item.update(route_id=route.id,loan=str(loan),symbol=route.symbol,strategy=key,
                            stale=now-row.get('timestamp',0)>cfg.max_age_seconds)
                rows.append(item)
        blocks=[r['block'] for r in rows if not r['stale'] and 'block' in r]
        comparison_block=max(blocks,default=None)
        return {'health':app.state.health,'strategies':rows,'comparison_block':comparison_block,
                'server_time':now,'max_age_seconds':cfg.max_age_seconds,'execution_enabled':False}

    return app


app=create_app()
