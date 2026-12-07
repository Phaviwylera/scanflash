import asyncio
import hashlib
import json
import time
import uuid
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from web3 import Web3
from .engine import Policy, PolicyEngine, RecoveryController
from .model_health import ModelHealth
from .quotes import QuoteCoordinator


class Route(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,60}$')
    token_in: str
    token_out: str
    symbol: str = 'USDC'
    token_usd_feed: str
    mode_a: Literal['v2','v3']='v3'
    mode_b: Literal['v2','v3']='v2'
    quoter_a: str = ''
    quoter_b: str = ''
    router_a: str = ''
    router_b: str = ''
    fee_a: int = Field(500,gt=0,lt=2**24)
    fee_b: int = Field(500,gt=0,lt=2**24)
    loans: list[D] = Field(min_length=1,max_length=3)
    minimum_profit: D = Field(D('100'),gt=0)
    maximum_risk: D = Field(D('100'),gt=0)
    adapter_a: str = ''
    adapter_b: str = ''
    @model_validator(mode='after')
    def valid(self):
        addresses=[self.token_in,self.token_out,self.token_usd_feed]
        for side in ('a','b'):
            addresses.append(getattr(self,('quoter_' if getattr(self,'mode_'+side)=='v3' else 'router_')+side))
        addresses += [v for v in (self.adapter_a,self.adapter_b) if v]
        if any(not Web3.is_address(v) for v in addresses): raise ValueError('Invalid route contract address')
        if self.token_in.lower()==self.token_out.lower(): raise ValueError('Route assets must differ')
        if any(v<=0 or not v.is_finite() for v in self.loans): raise ValueError('Invalid loan sizes')
        if len(set(self.loans))!=len(self.loans): raise ValueError('Duplicate loan sizes')
        return self


class StrategyManager:
    def __init__(self,cfg,store,executor):
        self.cfg,self.store,self.executor=cfg,store,executor
        self.health=ModelHealth(store,cfg.drift_window,cfg.drift_alpha)
        self.semaphore=asyncio.Semaphore(cfg.max_concurrency)
        self.coordinators={}
        self.states={}
        self.routes=[]

    def load_routes(self):
        if self.cfg.routes_path:
            raw=json.loads(Path(self.cfg.routes_path).read_text())
        else:
            c=self.cfg
            base=dict(token_in=c.token_in,token_out=c.token_out,token_usd_feed=c.token_usd_feed,
                      quoter_a=c.quoter_a,quoter_b=c.quoter_a,router_a=c.router_b,router_b=c.router_b,
                      loans=[str(c.loan),str(c.loan*D('.75')),str(c.loan*D('.5'))],
                      minimum_profit=str(c.minimum_profit),maximum_risk=str(c.maximum_risk))
            raw=[dict(base,id='usdc-v3-500-sushi',adapter_a=c.adapter_a,adapter_b=c.adapter_b),
                 dict(base,id='usdc-sushi-v3-500',mode_a='v2',mode_b='v3'),
                 dict(base,id='usdc-v3-3000-sushi',fee_a=3000)]
        if not isinstance(raw,list) or not 1<=len(raw)<=12: raise ValueError('Configure 1 to 12 routes')
        routes=[Route.model_validate(v) for v in raw]
        if len({r.id for r in routes})!=len(routes): raise ValueError('Duplicate strategy IDs')
        # Validate the entire replacement before changing active configuration.
        self.routes=routes
        return routes

    def settings(self,route):
        values=self.cfg.model_dump()
        values.update(route.model_dump(exclude={'id','loans','symbol'}))
        return SimpleNamespace(**values)

    def key(self,route,loan):
        fingerprint=hashlib.sha256(route.model_dump_json().encode()).hexdigest()[:12]
        return f'{self.cfg.chain_id}:{route.id}:{fingerprint}:{loan.normalize()}'

    async def cycle(self,block):
        routes=self.load_routes()
        active={self.key(route,loan) for route in routes for loan in route.loans}
        for key in list(self.coordinators):
            if key not in active:
                old=self.coordinators.pop(key)
                self.states.pop(key,None)
                if hasattr(old,'w3'): await old.w3.provider.disconnect()
        work=[self.evaluate(route,loan,block) for route in routes for loan in route.loans]
        results=await asyncio.gather(*work,return_exceptions=True)
        # Economic ranking is followed by one centralized execution/nonce owner.
        valid=[r for r in results if isinstance(r,dict)]
        valid.sort(key=lambda r:D(r['decision']['net_profit']),reverse=True)
        attempted=set()
        count=0
        recovery_root=None
        failed_route=None
        for item in valid:
            item.setdefault('decision_id',str(uuid.uuid4()))
            if item.get('execution') or item['route_id'] in attempted: continue
            if self.store.paused(): break
            quarantine=self.store.db.execute('SELECT value FROM settings WHERE key=?',('quarantine:'+item['route_id'],)).fetchone()
            if quarantine and float(quarantine[0])>time.time(): continue
            if item['decision']['status'] not in ('SIMULATION_REQUIRED','GO'): continue
            if count>=self.cfg.recovery_max_attempts: break
            if recovery_root:
                step='EVALUATE_SMALLER_SIZE' if item['route_id']==failed_route else 'EVALUATE_APPROVED_ROUTE'
                self.store.event(time.time(),'RECOVERY_STEP',{'step':step,'iteration':count+1},decision_id=item['decision_id'],parent_attempt_id=recovery_root,strategy_id=item['strategy'])
            result=await self.executor.process(item,self.coordinators[item['strategy']],self.cfg,self.health)
            count+=1
            item['execution']=result
            self.store.event(time.time(),'EXECUTION_OUTCOME',result,decision_id=item['decision_id'],attempt_id=result.get('attempt_id'),parent_attempt_id=recovery_root,strategy_id=item['strategy'])
            self.store.db.execute('UPDATE observations SET payload=? WHERE strategy=? AND block=?',(json.dumps(item),item['strategy'],item['block']))
            self.store.db.commit()
            if result['status'] in ('SIMULATION_FAILED','RETRY_SIZE') or (result['status']=='BLOCKED' and result.get('failure_class')=='INFRASTRUCTURE'):
                recovery_root=recovery_root or result.get('attempt_id') or item['decision_id']
                failed_route=item['route_id']
                self.store.event(time.time(),'RECOVERY_CLASSIFY',result,decision_id=item['decision_id'],parent_attempt_id=recovery_root)
                # Re-evaluate original only on a NEW block; never retry stale intent/nonce.
                c=self.coordinators[item['strategy']]
                fresh=await c.w3.eth.get_block('latest')
                if fresh['hash'].to_0x_hex()!=item['hash'] and count<self.cfg.recovery_max_attempts:
                    route=next(r for r in routes if r.id==item['route_id'])
                    refreshed=await self.evaluate(route,D(item['loan']),fresh)
                    self.store.event(time.time(),'RECOVERY_REFRESH',{'iteration':count+1},parent_attempt_id=recovery_root)
                    if refreshed and refreshed['decision']['status'] in ('SIMULATION_REQUIRED','GO'):
                        refreshed['execution']=await self.executor.process(refreshed,c,self.cfg,self.health)
                        count+=1
                        self.store.db.execute('UPDATE observations SET payload=? WHERE strategy=? AND block=?',(json.dumps(refreshed),refreshed['strategy'],refreshed['block']))
                        self.store.db.commit()
                        if refreshed['execution']['status'] not in ('SIMULATION_FAILED','RETRY_SIZE','BLOCKED','REJECTED'):
                            attempted.add(item['route_id']); recovery_root=None
            elif result.get('failure_class')=='CONFIGURATION':
                self.store.event(time.time(),'RECOVERY_ABORT_INTEGRITY',result,decision_id=item['decision_id'])
                attempted.add(item['route_id'])
            else:
                attempted.add(item['route_id'])
        if recovery_root and failed_route:
            self.store.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('quarantine:'+failed_route,str(time.time()+self.cfg.quarantine_seconds)))
            self.store.db.commit()
            self.store.event(time.time(),'RECOVERY_ABORT_QUARANTINE',{'route':failed_route,'attempts':count},parent_attempt_id=recovery_root)
        return valid

    async def evaluate(self,route,loan,block):
        key=self.key(route,loan)
        async with self.semaphore:
            try:
                async with asyncio.timeout(self.cfg.strategy_timeout_seconds):
                    if key not in self.coordinators:
                        self.coordinators[key]=QuoteCoordinator(self.settings(route))
                    c=self.coordinators[key]
                    history=self.store.history(key)
                    if history and history[-1]['block']>=block['number']:
                        if history[-1]['hash']==block['hash'].to_0x_hex():
                            self.states[key]=history[-1]
                            return history[-1]
                        self.store.rewind(key,0)
                        history=[]
                    elif history:
                        old=await c.w3.eth.get_block(history[-1]['block'])
                        if old['hash'].to_0x_hex()!=history[-1]['hash']:
                            self.store.rewind(key,0)
                            history=[]
                            self.store.event(time.time(),'REORG_RESET',key)
                    row=await c.collect(loan,block['number'])
                    self.health.observe(key,row)
                    model=self.health.status(key)
                    policy=Policy(route.minimum_profit,route.maximum_risk,self.cfg.minimum_observations,
                                  self.cfg.quantile,self.cfg.max_age_seconds)
                    decision=PolicyEngine().evaluate(row,history,policy,time.time(),self.store.paused())
                    if model['status']=='PAUSED': decision.update(status='PAUSED',reason='Drift checkpoint breached')
                    row['decision_id']=str(uuid.uuid4())
                    row['config_version']=self.store.config_version
                    row.update(strategy=key,route_id=route.id,symbol=route.symbol,decision=decision,model_health=model)
                    row['recovery']=RecoveryController().plan(decision['status'],loan,route.loans)
                    self.health.predict(key,row,decision)
                    self.store.add(key,row)
                    self.store.event(time.time(),'CANDIDATE_'+decision['status'],decision,decision_id=row['decision_id'],strategy_id=key,block_hash=row['hash'])
                    self.states[key]=row
                    return row
            except Exception as error:
                self.states[key]={'strategy':key,'route_id':route.id,'loan':str(loan),'error':type(error).__name__,
                                  'decision':{'status':'ERROR','reason':'Route collection failed; no admission'}}
                self.store.event(time.time(),'STRATEGY_ERROR',key+':'+type(error).__name__)
                return None
