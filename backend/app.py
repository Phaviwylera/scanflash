"""Authenticated read API + single-owner multi-strategy agent worker."""
import asyncio
import secrets
import time
import re
from contextlib import asynccontextmanager
from decimal import Decimal as D
from fastapi import Depends, FastAPI, Header, HTTPException
from .config import Settings
from .governance import load_manifest, ExecutionMandate
from .executor import ExecutorAdapter
from .strategies import StrategyManager
from .store import Store
from pydantic import BaseModel, Field


class WalletSubmission(BaseModel):
    tx_hash: str=Field(pattern=r'^0x[0-9a-fA-F]{64}$')


def create_app(settings=None):
    cfg=settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        store=Store(cfg.db_path)
        if cfg.mandate_path:
            manifest,mandate,version=load_manifest(cfg.mandate_path)
            store.register_mandate(version,manifest)
        else:
            mandate=ExecutionMandate()
            store.register_mandate(mandate.version,mandate.model_dump(mode='json'))
        executor=ExecutorAdapter(store,cfg)
        manager=StrategyManager(cfg,store,executor)
        app.state.store=store
        app.state.manager=manager
        app.state.executor=executor
        app.state.health={'status':'STARTING','last_success':None,'error':None}
        manager.load_routes()
        # Load latest persisted records for immediate restart visibility.
        for route in manager.routes:
            for loan in route.loans:
                key=manager.key(route,loan)
                rows=store.history(key,1)
                if rows: manager.states[key]=rows[-1]

        async def observe():
            from .quotes import QuoteCoordinator
            coordinator=QuoteCoordinator(cfg)
            while True:
                try:
                    # Pending receipts are reconciled even while new trades are paused.
                    await executor.reconcile(coordinator.w3,manager.health)
                    if store.paused():
                        app.state.health['status']='PAUSED'
                    else:
                        block=await coordinator.w3.eth.get_block('latest')
                        rows=await manager.cycle(block)
                        if rows:
                            app.state.health.update(status='OBSERVING',last_success=time.time(),error=None)
                        else:
                            app.state.health.update(status='DEGRADED',error='No valid route observations')
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    app.state.health.update(status='DEGRADED',error=type(error).__name__)
                    store.event(time.time(),'AGENT_CYCLE_FAILED',type(error).__name__)
                await asyncio.sleep(cfg.poll_seconds)

        task=asyncio.create_task(observe()) if cfg.rpc_url else None
        if not task: app.state.health.update(status='NOT_CONFIGURED',error='DPI_RPC_URL is required')
        try:
            yield
        finally:
            if task:
                task.cancel()
                try: await task
                except asyncio.CancelledError: pass
            store.db.close()

    app=FastAPI(title='ScanFlash multi-strategy agent',lifespan=lifespan)

    def authorize(authorization: str=Header(default='')):
        if not cfg.api_token: raise HTTPException(503,'DPI_API_TOKEN is not configured')
        if not secrets.compare_digest(authorization,f'Bearer {cfg.api_token}'):
            raise HTTPException(401,'Unauthorized')

    @app.get('/health')
    def health():
        return {'service':'scanflash-dpi','mode':'read_only' if cfg.execution_mode=='shadow' else 'restricted_live'}

    @app.get('/v1/dashboard',dependencies=[Depends(authorize)])
    async def dashboard():
        manager=app.state.manager
        states=list(manager.states.values())
        valid=[s for s in states if 'timestamp' in s]
        valid.sort(key=lambda r:D(r['decision']['net_profit']),reverse=True)
        # Preserve the original primary panel; all route results are below it.
        primary=next((r for r in valid if r['route_id']=='usdc-v3-500-sushi' and D(r['loan'])==cfg.loan),None)
        selected=primary or (valid[0] if valid else None)
        stale=not selected or time.time()-selected['timestamp']>cfg.max_age_seconds
        status='HALTED' if app.state.store.halted() else 'PAUSED' if app.state.store.paused() else 'STALE' if stale and selected else app.state.health['status']
        decision=dict(selected['decision']) if selected else None
        if decision and status!='OBSERVING':
            decision.update(status=status if status in ('PAUSED','HALTED') else 'NO_GO',reason='Service health or freshness blocks admission')
        # Never return signed raw transactions, signing keys, or RPC URLs to UI.
        attempts=app.state.store.attempts(30)
        public_attempts=[{k:a.get(k) for k in ('id','strategy','status','created','updated','tx_hash','failure_class','reason','realized_net','outcome','payload_hash')} for a in attempts]
        routes=[]
        for s in states:
            item={k:s.get(k) for k in ('strategy','route_id','symbol','loan','block','timestamp','decision','model_health','execution','error')}
            item['stale']='timestamp' not in s or time.time()-s['timestamp']>cfg.max_age_seconds
            if item['stale'] and item['decision']:
                item['decision']={**item['decision'],'status':'STALE'}
            item['execution_model_health']=manager.health.status(s['strategy'],'EXECUTION')
            routes.append(item)
        return {'health':{**app.state.health,'status':status},'latest':selected,'selected':selected,
                'effective_decision':decision,'history':app.state.store.history(selected['strategy'],60) if selected else [],
                'execution_enabled':app.state.executor.signer.ready() and cfg.allow_pilot and not app.state.store.paused(),
                'governance':{'config_version':app.state.store.config_version,'halt_reason':app.state.store.halted(),'treasury':ExecutionMandate().treasury,'funded_submission':'independent signer + fresh scoped equity + approved manifest required'},
                'execution_mode':cfg.execution_mode,'stale':stale,'server_time':time.time(),
                'config':{'chain_id':cfg.chain_id,'loan':str(cfg.loan),'minimum_profit':str(cfg.minimum_profit),
                          'minimum_observations':cfg.minimum_observations,'max_age_seconds':cfg.max_age_seconds},
                'recovery_candidates':[[r] for r in valid if selected and r['route_id']==selected['route_id'] and D(r['loan'])<D(selected['loan'])],
                'strategies':routes,'attempts':public_attempts,
                'model_health':manager.health.status(selected['strategy']) if selected else {'status':'INSUFFICIENT_DATA'},
                'execution_readiness':{'signer_configured':app.state.executor.signer.ready(),'limits_configured':cfg.max_daily_gas_eth>0 and cfg.max_gas_gwei>0 and cfg.max_loan_usd>0,
                    'contracts_configured':bool(cfg.executor and cfg.operator and cfg.adapter_a and cfg.adapter_b),
                    'pilot_authorized':cfg.allow_pilot,'submission_configured':bool(cfg.submission_rpc_url)}}

    @app.post('/v1/pause',dependencies=[Depends(authorize)])
    async def pause():
        app.state.store.pause(True)
        app.state.store.event(time.time(),'OPERATOR_PAUSE','API bearer credential')
        return {'status':'PAUSED','execution_enabled':False}

    def prepared(attempt_id,for_report=False):
        if not re.fullmatch(r'[0-9a-f]{64}',attempt_id): raise HTTPException(400,'Invalid attempt ID')
        record=app.state.store.db.execute('SELECT payload,status FROM attempts WHERE id=?',(attempt_id,)).fetchone()
        if not record: raise HTTPException(404,'Attempt not found')
        import json
        item=json.loads(record[0])
        if cfg.execution_mode!='shadow' or record[1]!='SHADOW_READY' or (app.state.store.paused() and not for_report):
            raise HTTPException(409,'Attempt is not available for manual wallet execution')
        if not for_report and time.time()-item['snapshot']['timestamp']>cfg.max_age_seconds:
            raise HTTPException(409,'Prepared transaction expired; request a new observation')
        return item

    @app.get('/v1/attempts/{attempt_id}/prepared',dependencies=[Depends(authorize)])
    async def prepared_transaction(attempt_id: str):
        item=prepared(attempt_id)
        return {'transaction':item['transaction'],'operator':item['route']['operator'],
                'expires_at':item['snapshot']['timestamp']+cfg.max_age_seconds,'attempt_id':attempt_id,
                'predicted_net':item['predicted_net'],'payload_hash':item['payload_hash']}

    @app.post('/v1/attempts/{attempt_id}/wallet-submission',dependencies=[Depends(authorize)])
    async def wallet_submission(attempt_id: str, submission: WalletSubmission):
        item=prepared(attempt_id,for_report=True)
        from .quotes import QuoteCoordinator
        from web3 import Web3
        from web3.exceptions import TransactionNotFound
        w3=QuoteCoordinator(cfg).w3
        try: tx=await w3.eth.get_transaction(submission.tx_hash)
        except TransactionNotFound: raise HTTPException(409,'Transaction not yet visible; retry reporting its hash')
        expected=item['transaction']
        if (tx['from'].lower()!=item['route']['operator'].lower() or tx['to'].lower()!=expected['to'].lower()
                or tx['input'].to_0x_hex()!=expected['data'] or tx['nonce']!=expected['nonce'] or tx['value']!=0
                or tx['chainId']!=expected['chainId'] or tx['gas']!=expected['gas']
                or tx['maxFeePerGas']!=expected['maxFeePerGas'] or tx['maxPriorityFeePerGas']!=expected['maxPriorityFeePerGas']):
            raise HTTPException(409,'Wallet transaction does not match the simulated intent')
        app.state.store.forecast({'id':attempt_id,'strategy':item['strategy'],'scope':'EXECUTION',
            'block':item['snapshot']['block'],'hash':item['snapshot']['hash'],'expected':item['predicted_net'],
            'lower_bound':item['lower_bound'],'prediction_kind':'conditional_on_success','model_version':'empirical-deterioration-v1'})
        app.state.store.update_attempt(attempt_id,'SUBMITTED',tx_hash=submission.tx_hash,sender=tx['from'].lower())
        return {'status':'SUBMITTED','tx_hash':submission.tx_hash}

    @app.post('/v1/resume',dependencies=[Depends(authorize)])
    async def resume():
        if app.state.store.halted(): raise HTTPException(409,'HALTED requires independently reviewed recovery; resume cannot clear it')
        app.state.store.pause(False)
        app.state.store.event(time.time(),'OPERATOR_RESUME','API bearer credential')
        return {'status':'RESUMING','execution_enabled':False}

    return app


app=create_app()
