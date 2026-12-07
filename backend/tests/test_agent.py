import asyncio
import json
import math
import time
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from eth_account import Account
from hexbytes import HexBytes
from backend.config import Settings
from backend.engine import PolicyEngine, Policy
from backend.executor import ExecutorAdapter, RestrictedSigner, READ_EXECUTOR, classify_failure
from backend.model_health import ModelHealth, binomial_upper
from backend.quotes import QuoteCoordinator
from backend.store import Store
from backend.strategies import StrategyManager


def cfg(**kw):
    return Settings(_env_file=None,executor='0x'+'11'*20,operator='0x'+'22'*20,
                    adapter_a='0x'+'33'*20,adapter_b='0x'+'44'*20,**kw)


def row():
    return dict(strategy='test:10000',route_id='test',block=100,hash='0x'+'aa'*32,parent_hash='0x'+'bb'*32,
                timestamp=int(time.time()),loan='10000',proceeds='10350',premium='5',cost='3',
                token_decimals=6,eth_usd='3000',token_usd='1',amount_in_raw='10000000000',
                amount_out_a_raw='1000000000000000000',amount_out_b_raw='10350000000',
                data_a='11',data_b='22',gas_units=300000,priority_fee_wei=1000000000,
                decision={'status':'SIMULATION_REQUIRED','risk_reserve':'5','samples':30})


def coordinator(settings, fail=False):
    c=QuoteCoordinator(settings)
    factory=c.w3.eth.contract
    block={'number':100,'timestamp':int(time.time()),'hash':HexBytes('0x'+'aa'*32),'baseFeePerGas':1000000000}
    eth=SimpleNamespace(get_block=AsyncMock(return_value=block),get_code=AsyncMock(return_value=b'bytecode'),
                        get_transaction_count=AsyncMock(return_value=7),call=AsyncMock(),estimate_gas=AsyncMock(return_value=200000))
    if fail: eth.call.side_effect=ValueError('execution reverted')
    c.w3=SimpleNamespace(eth=eth)
    class Functions:
        def __getattr__(self,name):
            values={'pool':settings.aave_pool,'profitRecipient':settings.operator,'owner':settings.operator,'isKeeper':True}
            return lambda *args:SimpleNamespace(call=AsyncMock(return_value=values[name]))
    c.contract=lambda address,abi:SimpleNamespace(functions=Functions()) if abi==READ_EXECUTOR else factory(address=address,abi=abi)
    return c


def test_exact_simulation_builds_shadow_intent_once_and_covers_cost_risk(tmp_path):
    settings=cfg()
    store=Store(str(tmp_path/'db.sqlite3'))
    executor=ExecutorAdapter(store,settings)
    c=coordinator(settings)
    item=row()
    async def run():
        result=await executor.process(item,c,settings,ModelHealth(store))
        assert result['status']=='SHADOW_READY'
        assert c.w3.eth.call.await_count==2
        tx=store.attempts()[0]['transaction']
        assert tx['nonce']==7 and tx['value']==0
        assert 'signing_key' not in json.dumps(store.attempts())
        assert (await executor.process(item,c,settings,ModelHealth(store)))['status']=='REJECTED'
        assert len(store.attempts())==1
    asyncio.run(run())


def test_simulation_revert_requests_recovery_without_signing(tmp_path):
    settings=cfg()
    store=Store(str(tmp_path/'db.sqlite3'))
    c=coordinator(settings,fail=True)
    result=asyncio.run(ExecutorAdapter(store,settings).process(row(),c,settings,ModelHealth(store)))
    assert result['status']=='SIMULATION_FAILED'
    assert store.attempts()[0]['failure_class']=='EXECUTION'


def test_gas_repricing_rejects_marginal_candidate(tmp_path):
    settings=cfg()
    store=Store(str(tmp_path/'db.sqlite3'))
    item=row(); item['proceeds']='10110'
    result=asyncio.run(ExecutorAdapter(store,settings).process(item,coordinator(settings),settings,ModelHealth(store)))
    assert result['status']=='RETRY_SIZE'


def test_nonce_reservation_and_gas_budget_survive_restart(tmp_path):
    path=str(tmp_path/'db.sqlite3')
    store=Store(path)
    assert store.claim({'id':'a','opportunity':'a','strategy':'s','sender':'operator','nonce':7,'created':time.time(),'reserved_wei':100})
    store.update_attempt('a','SIGNED',reserved_wei=200,tx_hash='0x123')
    store.db.close()
    store=Store(path)
    assert not store.claim({'id':'b','opportunity':'b','strategy':'s','sender':'operator','created':time.time()})
    assert store.gas_committed(0)==200
    store.update_attempt('a','FINALIZED',actual_gas_wei=80)
    assert store.gas_committed(0)==80
    assert store.claim({'id':'b','opportunity':'b','strategy':'s','sender':'operator','created':time.time()})


def test_unsigned_crash_recovery_releases_reservation(tmp_path):
    store=Store(str(tmp_path/'db.sqlite3'))
    store.claim({'id':'a','opportunity':'a','strategy':'s','sender':'operator','created':time.time()})
    ExecutorAdapter(store,cfg())
    assert store.attempts()[0]['status']=='BLOCKED'


def test_signer_enforces_chain_destination_fee_and_loan_caps():
    account=Account.create()
    settings=Settings(_env_file=None,execution_mode='live',signing_key=account.key.hex(),operator=account.address,
                      max_daily_gas_eth=D('.01'),max_gas_gwei=D('20'),max_loan_usd=D('10000'),
                      profit_recipient=account.address,submission_rpc_url='https://relay.example')
    signer=RestrictedSigner(settings)
    assert signer.ready()
    tx={'chainId':137,'to':'0x'+'11'*20,'value':0,'maxFeePerGas':1,'data':'0x'}
    with pytest.raises(ValueError): signer.sign(tx,tx['to'],D(1))
    tx['chainId']=1; tx['maxFeePerGas']=21000000000
    with pytest.raises(ValueError): signer.sign(tx,tx['to'],D(1))
    tx['maxFeePerGas']=1
    with pytest.raises(ValueError): signer.sign(tx,tx['to'],D(10001))
    with pytest.raises(ValueError): signer.sign(tx,tx['to'],D(1))
    assert 'signing_key' not in repr(settings)


def test_binomial_tail_and_latched_drift(tmp_path):
    expected=sum(math.comb(10,k)*.05**k*.95**(10-k) for k in range(3,11))
    assert abs(binomial_upper(3,10)-expected)<1e-12
    assert binomial_upper(0,100)==1
    store=Store(str(tmp_path/'db.sqlite3'))
    for i in range(100):
        store.forecast(dict(id=str(i),strategy='route',scope='QUOTE',block=i,hash=str(i),lower_bound='100',expected='110'))
        store.resolve_forecast(str(i),'90' if i<30 else '110','OBSERVED')
    health=ModelHealth(store)
    assert health.status('route')['status']=='PAUSED'
    assert health.status('other')['status']=='INSUFFICIENT_DATA'
    assert health.status('route','EXECUTION')['status']=='INSUFFICIENT_DATA'
    # Duplicate resolution cannot change an outcome after observing it.
    store.resolve_forecast('0','200','OBSERVED')
    assert store.forecasts('route','QUOTE',100)[-1]['actual']=='90'


def test_quote_forecast_uses_next_block_only_and_censors_gaps(tmp_path):
    store=Store(str(tmp_path/'db.sqlite3'))
    health=ModelHealth(store)
    item=row()
    health.predict('s',item,{'samples':30,'risk_reserve':'5'})
    health.observe('s',{**item,'block':102,'hash':'h102'})
    assert store.forecasts('s','QUOTE')[0]['outcome']=='CENSORED_GAP_OR_REORG'
    assert store.forecasts('s','QUOTE')[0]['breach'] is None


def test_route_reload_is_atomic_and_histories_are_separate(tmp_path):
    path=tmp_path/'routes.json'
    settings=cfg(routes_path=str(path))
    base={'id':'one','token_in':settings.token_in,'token_out':settings.token_out,
          'token_usd_feed':settings.token_usd_feed,'quoter_a':settings.quoter_a,'router_b':settings.router_b,'loans':['10000','5000']}
    path.write_text(json.dumps([base]))
    store=Store(str(tmp_path/'db.sqlite3'))
    manager=StrategyManager(settings,store,ExecutorAdapter(store,settings))
    route=manager.load_routes()[0]
    assert manager.key(route,D(10000))!=manager.key(route,D(5000))
    path.write_text(json.dumps([base,{**base,'token_in':'invalid'}]))
    with pytest.raises(ValueError): manager.load_routes()
    assert len(manager.routes)==1


def test_route_supports_non_usdc_with_explicit_conversion_feed(tmp_path):
    from backend.strategies import Route
    settings=cfg()
    route=Route(id='dai',token_in='0x'+'55'*20,token_out=settings.token_out,
                token_usd_feed='0x'+'66'*20,quoter_a=settings.quoter_a,router_b=settings.router_b,loans=['1000'],symbol='DAI')
    assert route.symbol=='DAI'
    assert classify_failure(ValueError('NotKeeper'))=='CONFIGURATION'


@pytest.mark.parametrize('success',[True,False])
def test_receipt_reconciliation_accounts_for_gas_and_real_profit(tmp_path,monkeypatch,success):
    from backend.executor import PROFIT_TOPIC
    settings=cfg()
    store=Store(str(tmp_path/'db.sqlite3'))
    item=row()
    attempt={'id':'a','opportunity':'a','strategy':item['strategy'],'created':time.time(),
             'sender':settings.operator.lower(),'snapshot':item,'recipient':settings.operator,
             'route':{key:getattr(settings,key) for key in ('executor','operator','adapter_a','adapter_b','token_in','token_out','token_usd_feed','eth_usd_feed')}}
    store.claim(attempt)
    store.update_attempt('a','SUBMITTED',tx_hash='0x'+'ab'*32)
    store.forecast({'id':'a','strategy':item['strategy'],'scope':'EXECUTION','block':100,'hash':item['hash'],'lower_bound':'300','expected':'305'})
    block_hash=HexBytes('0x'+'cc'*32)
    def topic(address): return HexBytes('0x'+'00'*12+address[2:])
    receipt={'blockNumber':100,'blockHash':block_hash,'gasUsed':300000,'effectiveGasPrice':1000000000,
             'status':1 if success else 0,'logs':[{'address':settings.executor,
             'topics':[HexBytes(PROFIT_TOPIC),topic(settings.operator),topic(settings.token_in)],
             'data':(500_000_000).to_bytes(32,'big')}] if success else []}
    class Eth:
        get_transaction_receipt=AsyncMock(return_value=receipt)
        get_block=AsyncMock(return_value={'number':100,'hash':block_hash,'timestamp':int(time.time())})
        @property
        def block_number(self):
            async def value(): return 105
            return value()
    monkeypatch.setattr(QuoteCoordinator,'feed',AsyncMock(side_effect=[D('3000'),D('1')]))
    asyncio.run(ExecutorAdapter(store,settings).reconcile(SimpleNamespace(eth=Eth()),ModelHealth(store)))
    settled=store.attempts()[0]
    assert settled['status']=='FINALIZED'
    assert D(settled['realized_net'])==D('499.1' if success else '-.9')
    forecast=store.forecasts(item['strategy'],'EXECUTION')[0]
    assert forecast['breach']==(0 if success else None)
    assert store.paused() is (not success)


def test_manager_bounds_concurrency_and_isolates_failing_route(tmp_path):
    settings=cfg(max_concurrency=2)
    store=Store(str(tmp_path/'db.sqlite3'))
    executor=SimpleNamespace(process=AsyncMock(return_value={'status':'BLOCKED'}))
    manager=StrategyManager(settings,store,executor)
    routes=manager.load_routes()
    active=0; peak=0
    async def collect(loan,block):
        nonlocal active,peak
        active+=1; peak=max(peak,active)
        await asyncio.sleep(.001)
        active-=1
        return {**row(),'loan':str(loan),'cost':'3'}
    async def fail(loan,block): raise RuntimeError('isolated failure')
    for route in routes:
        for loan in route.loans:
            manager.coordinators[manager.key(route,loan)]=SimpleNamespace(collect=fail if route.id==routes[-1].id else collect)
    result=asyncio.run(manager.cycle({'number':100,'hash':HexBytes(row()['hash'])}))
    assert len(result)==6
    assert peak<=2
    assert sum(s['decision']['status']=='ERROR' for s in manager.states.values())==3
    assert executor.process.await_count==0 # warmup never signs or simulates


def test_same_block_poll_preserves_execution_intent(tmp_path):
    settings=cfg()
    store=Store(str(tmp_path/'db.sqlite3'))
    executor=SimpleNamespace(process=AsyncMock())
    manager=StrategyManager(settings,store,executor)
    item={**row(),'execution':{'status':'SHADOW_READY','id':'existing'}}
    item['decision']['net_profit']='337'
    route=SimpleNamespace(id='test',loans=[D('10000')])
    manager.load_routes=lambda: [route]
    manager.key=lambda route,loan: 'test'
    manager.evaluate=AsyncMock(return_value=item)
    result=asyncio.run(manager.cycle({'number':100}))
    assert result[0]['execution']['status']=='SHADOW_READY'
    executor.process.assert_not_awaited()


def test_restricted_signer_accepts_only_its_prepared_atomic_transaction():
    account=Account.create()
    settings=Settings(_env_file=None,execution_mode='live',signing_key=account.key.hex(),operator=account.address,
                      executor='0x'+'11'*20,adapter_a='0x'+'33'*20,adapter_b='0x'+'44'*20,
                      max_daily_gas_eth=D('.01'),max_gas_gwei=D('20'),max_loan_usd=D('10000'),
                      profit_recipient=account.address,submission_rpc_url='https://relay.example')
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as directory:
        store=Store(directory+'/db.sqlite3')
        adapter=ExecutorAdapter(store,settings)
        c=QuoteCoordinator(settings)
        tx,cost=adapter.transaction(row(),c,D(5),300000,3000000000,1000000000,7)
        signed=RestrictedSigner(settings).sign(tx,settings.executor,D(10000))
        assert not adapter.signer.ready() # Collector no longer accepts an in-process key
        assert Account.recover_transaction(signed.raw_transaction)==account.address
        assert cost==D('2.7')
