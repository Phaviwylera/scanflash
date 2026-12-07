import asyncio
import hashlib
import json
import time
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_abi import encode
from fastapi.testclient import TestClient
from hexbytes import HexBytes
from web3 import AsyncWeb3, Web3
from backend.config import Settings
from backend.governance import ExecutionMandate, load_manifest, reconcile_discrepancy, TREASURY
from backend.store import Store
from backend.signer_service import create_signer, authorization_digest, AUTH_ABI, READ_POLICY
from backend.quotes import EXECUTOR
from backend.settlement import settled_pnl, ARB_TOPIC, TRANSFER_TOPIC, PROFIT_TOPIC


def mandate(**kw):
    return ExecutionMandate(approved=True,exposure_basis='gross_flash_notional_over_scoped_equity',absolute_daily_gas_eth=D('.01'),per_tx_gas_eth=D('.002'),max_fee_gwei=D('20'),**kw)


def test_mandate_requires_approval_and_more_conservative_collateral():
    assert not ExecutionMandate().ready()
    assert mandate().collateral_required(50000)==20000
    with pytest.raises(ValueError): mandate(max_notional_usd=D('50001'))
    with pytest.raises(ValueError): mandate(max_leverage=D('3'))
    with pytest.raises(ValueError): mandate(treasury='0x'+'11'*20)


def equity(store,current='25000',start='25000',flows='0',now=None):
    now=time.time() if now is None else now
    store.record_equity('treasury+operator',start,current,flows,now)


def test_atomic_reservations_across_connections_and_restart(tmp_path):
    path=str(tmp_path/'db'); a=Store(path); b=Store(path); equity(a)
    a.reserve('a','one',7,40000,10**14,3000,mandate())
    with pytest.raises(ValueError,match='NOTIONAL_LIMIT'): b.reserve('b','two',8,11000,10**14,3000,mandate())
    a.reservation_signed('a','0xabc')
    a.db.close(); a=Store(path)
    with pytest.raises(ValueError,match='OPERATOR_NONCE_RESERVED'): a.reserve('c','one',8,1000,10**14,3000,mandate())
    a.release_unsigned('a')
    assert a.db.execute("SELECT state FROM reservations WHERE id='a'").fetchone()[0]=='SIGNED'
    a.settle_reservation('a',10**14,D('.3'))
    b.reserve('b','two',8,11000,10**14,3000,mandate())


def test_dd_latch_and_stale_equity(tmp_path):
    s=Store(str(tmp_path/'db'))
    equity(s,current='23750') # exactly 5%
    with pytest.raises(ValueError,match='DRAWDOWN_LIMIT'): s.reserve('a','op',1,1000,10**14,3000,mandate())
    s.pause(False)
    assert s.paused() and s.halted()=='DRAWDOWN_LIMIT'
    t=Store(str(tmp_path/'db2')); equity(t,now=time.time()-61)
    with pytest.raises(ValueError,match='EQUITY_MISSING_OR_STALE'): t.reserve('a','op',1,1000,10**14,3000,mandate())


def test_transfers_cannot_hide_drawdown_and_baseline_is_immutable(tmp_path):
    s=Store(str(tmp_path/'db')); now=time.time()
    equity(s,current='25000',now=now)
    with pytest.raises(ValueError,match='BASELINE'): equity(s,start='26000',now=now+1)
    equity(s,current='24700',flows='1000',now=now+1) # inflow masks $1300 loss without adjustment
    with pytest.raises(ValueError,match='DRAWDOWN'): s.reserve('a','op',1,1000,10**14,3000,mandate(),now+1)


def test_gas_budget_includes_old_pending_and_actual_spend(tmp_path):
    s=Store(str(tmp_path/'db')); equity(s)
    m=mandate()
    s.reserve('a','op',1,10000,2*10**14,3000,m)
    s.reservation_signed('a','hash')
    s.settle_reservation('a',2*10**14,D('.6'))
    small=m.model_copy(update={'absolute_daily_gas_eth':D('.00021')})
    with pytest.raises(ValueError,match='DAILY_GAS_LIMIT'): s.reserve('b','op',2,10000,2*10**14,3000,small)
    assert s.halted()=='DAILY_GAS_LIMIT'


def test_audit_links_form_hash_chain_and_do_not_edit_events(tmp_path):
    s=Store(str(tmp_path/'db')); s.config_version='version'
    s.event(time.time(),'GO',{'dpi':'2'},decision_id='decision')
    s.event(time.time(),'SIGNED','',decision_id='decision',attempt_id='attempt',transaction_hash='0xabc')
    rows=s.db.execute('SELECT payload,previous_hash,hash FROM audit ORDER BY seq').fetchall()
    assert rows[1][1]==rows[0][2]
    for payload,previous,digest in rows:
        assert hashlib.sha256((previous+payload).encode()).hexdigest()==digest
        assert json.loads(payload)['config_version']=='version'


@pytest.mark.parametrize('difference,status',[(5,'MATCHED'),(D('5.01'),'ALERT'),(20,'ALERT'),(D('20.01'),'HALTED')])
def test_discrepancy_boundaries(difference,status):
    assert reconcile_discrepancy(difference,0,10000)[1]==status
    with pytest.raises(ValueError): reconcile_discrepancy(0,0,0)


def test_authorization_domain_binds_every_parameter():
    account=Account.create(); executor='0x'+'11'*20
    p=dict(tokenIn='0x'+'22'*20,tokenOut='0x'+'33'*20,dexA='0x'+'44'*20,dexB='0x'+'55'*20,amount=100,minOutA=10,minOutB=110,minProfit=5,deadline=123,dexAData=b'a',dexBData=b'b')
    d=authorization_digest(1,executor,p,'ab'*32,'0x'+'cd'*32)
    sig=account.sign_message(encode_defunct(primitive=d)).signature
    assert Account.recover_message(encode_defunct(primitive=d),signature=sig)==account.address
    assert authorization_digest(1,executor,{**p,'amount':101},'ab'*32,'0x'+'cd'*32)!=d
    assert authorization_digest(137,executor,p,'ab'*32,'0x'+'cd'*32)!=d


def test_settlement_compares_transfer_against_reconstructed_swap_profit():
    executor='0x'+'11'*20; recipient='0x'+'22'*20; token='0x'+'33'*20
    def topic(a): return HexBytes('0x'+'00'*12+a[2:])
    logs=[{'address':executor,'topics':[ARB_TOPIC,topic(token),topic('0x'+'44'*20)],'data':encode(['uint256']*5,[10000,20,10350,5,345])},
          {'address':executor,'topics':[PROFIT_TOPIC,topic(recipient),topic(token)],'data':(345).to_bytes(32,'big')},
          {'address':token,'topics':[TRANSFER_TOPIC,topic(executor),topic(recipient)],'data':(345).to_bytes(32,'big')}]
    result=settled_pnl({'logs':logs},executor,recipient,token,10000,0,D('3'),D('1'))
    assert result['observed_net']=='342' and result['reconciliation_status']=='MATCHED'
    logs[0]['data']=encode(['uint256']*5,[10000,20,10400,5,395])
    assert settled_pnl({'logs':logs},executor,recipient,token,10000,0,D('3'),D('1'))['reconciliation_status']=='HALTED'
    logs[2]['data']=(344).to_bytes(32,'big')
    with pytest.raises(ValueError,match='TRANSFER'): settled_pnl({'logs':logs},executor,recipient,token,10000,0,3,1)


def test_independent_service_validates_authorizes_signs_and_reserves(tmp_path,monkeypatch):
    import httpx
    import backend.signer_service as service
    account=Account.create(); executor='0x'+'11'*20
    cfg=Settings(_env_file=None)
    route=dict(id='approved',token_in=cfg.token_in,token_out=cfg.token_out,adapter_a='0x'+'33'*20,adapter_b='0x'+'44'*20,
               token_usd_feed=cfg.token_usd_feed,decimals=6,minimum_profit_raw='100000000',data_a='11',data_b='22')
    addresses=[executor,route['adapter_a'],route['adapter_b']]
    data=dict(mandate=mandate().model_dump(mode='json'),executor=executor,operator=account.address,
              equity_scope='treasury+operator',routes=[route],code_hashes={a.lower():Web3.keccak(b'code').to_0x_hex() for a in addresses})
    path=tmp_path/'manifest.json'; path.write_text(json.dumps(data))
    version=load_manifest(path)[2]
    now=int(time.time())
    real=AsyncWeb3()
    class Functions:
        def __getattr__(self,name):
            value={'configVersion':HexBytes(version),'policySigner':account.address,'profitRecipient':TREASURY}[name]
            return lambda:SimpleNamespace(call=AsyncMock(return_value=value))
    class Eth:
        get_block=AsyncMock(return_value={'number':100,'timestamp':now,'hash':HexBytes('0x'+'aa'*32)})
        get_code=AsyncMock(return_value=b'code')
        get_transaction_count=AsyncMock(return_value=7)
        get_balance=AsyncMock(return_value=10**18)
        call=AsyncMock(return_value=b'')
        estimate_gas=AsyncMock(return_value=200000)
        @property
        def chain_id(self):
            async def value(): return 1
            return value()
        def contract(self,address,abi):
            if abi==READ_POLICY: return SimpleNamespace(functions=Functions())
            return real.eth.contract(address=address,abi=abi)
    quote=dict(loan='10000',proceeds='10350',premium='5',token_usd='1',eth_usd='3000',token_decimals=6,
               amount_out_a_raw='1000000000000000000',amount_out_b_raw='10350000000',block=100)
    fake=SimpleNamespace(w3=SimpleNamespace(eth=Eth()),collect=AsyncMock(return_value=quote))
    monkeypatch.setattr(service,'QuoteCoordinator',lambda cfg:fake)
    app=create_signer(cfg,str(path),str(tmp_path/'signer.db'),account.key.hex(),'proposal','equity')
    p=(cfg.token_in,cfg.token_out,route['adapter_a'],route['adapter_b'],10000_000000,10**18,10350_000000,200_000000,now+25,b'\x11',b'\x22')
    contract=real.eth.contract(address=executor,abi=EXECUTOR)
    tx=dict(chainId=1,to=executor,value=0,nonce=7,gas=300000,maxFeePerGas=1_000000000,maxPriorityFeePerGas=1_000000000,
            data=contract.encode_abi('executeArbitrage',args=[p]))
    headers={'Authorization':'Bearer proposal'}
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://signer') as client:
            assert (await client.post('/v1/equity',json=dict(scope=data['equity_scope'],start='25000',current='25000',flows='0',observed=time.time()),headers=headers)).status_code==401
            response=await client.post('/v1/equity',json=dict(scope=data['equity_scope'],start='25000',current='25000',flows='0',observed=time.time()),headers={'Authorization':'Bearer equity'})
            assert response.status_code==200,response.text
            bad=await client.post('/v1/authorize',json={'attempt_id':'ab'*32,'transaction':{**tx,'to':'0x'+'99'*20}},headers=headers)
            assert bad.status_code==409
            response=await client.post('/v1/authorize',json={'attempt_id':'ab'*32,'transaction':tx},headers=headers)
            assert response.status_code==200,response.text
            approved=response.json()['transaction']
            # Modifying a nested amount while retaining its authorization must be rejected.
            ac=real.eth.contract(address=executor,abi=AUTH_ABI)
            fn,args=ac.decode_function_input(approved['data']); args['p']['amount']+=1
            tampered=ac.encode_abi('executeAuthorized',args=[service.param_tuple(args['p']),args['intent'],args['version'],args['signature']])
            assert (await client.post('/v1/sign',json={'attempt_id':'ab'*32,'transaction':{**approved,'data':tampered}},headers=headers)).status_code==409
            response=await client.post('/v1/sign',json={'attempt_id':'ab'*32,'transaction':approved},headers=headers)
            assert response.status_code==200,response.text
            assert Account.recover_transaction(response.json()['raw_transaction'])==account.address
            # Same nonce/intent never gets a second independently budgeted signature.
            retry=await client.post('/v1/sign',json={'attempt_id':'ab'*32,'transaction':approved},headers=headers)
            assert retry.status_code==200 and retry.json()['tx_hash']==response.json()['tx_hash']
            assert app.state.store.db.execute('SELECT count(*) FROM reservations').fetchone()[0]==1
            assert app.state.store.db.execute('SELECT state FROM reservations').fetchone()[0]=='SIGNED'
    asyncio.run(run())


def test_halt_cannot_be_cleared_by_public_resume(tmp_path):
    from backend.app import create_app
    cfg=Settings(_env_file=None,rpc_url='',api_token='api',db_path=str(tmp_path/'api.db'))
    with TestClient(create_app(cfg)) as client:
        # TestClient's running app owns its database on the portal thread.
        client.portal.call(lambda: client.app.state.store.halt('TEST_DRAWDOWN'))
        headers={'Authorization':'Bearer api'}
        assert client.post('/v1/resume',headers=headers).status_code==409
        dashboard=client.get('/v1/dashboard',headers=headers).json()
        assert dashboard['health']['status']=='HALTED' and not dashboard['execution_enabled']


def test_audit_export_detects_corruption(tmp_path):
    from backend.export_audit import export
    path=str(tmp_path/'audit.db'); s=Store(path)
    s.event(time.time(),'GO','public',decision_id='d')
    result=export(path,str(tmp_path/'audit.jsonl'))
    assert result['events']==1
    s.db.execute("UPDATE audit SET payload='tampered'"); s.db.commit()
    with pytest.raises(ValueError,match='AUDIT_CHAIN'): export(path,str(tmp_path/'bad.jsonl'))


def test_signer_rejects_shared_equity_and_proposal_credentials(tmp_path):
    with pytest.raises(ValueError,match='CREDENTIALS_MUST_DIFFER'):
        create_signer(Settings(_env_file=None),db_path=str(tmp_path/'db'),proposal_token='same',equity_token='same')


def test_recovery_is_bounded_and_quarantines_failed_route(tmp_path):
    from backend.strategies import StrategyManager
    from backend.tests.test_agent import row
    settings=Settings(_env_file=None,recovery_max_attempts=2)
    store=Store(str(tmp_path/'db'))
    executor=SimpleNamespace(process=AsyncMock(return_value={'status':'SIMULATION_FAILED','failure_class':'EXECUTION'}))
    manager=StrategyManager(settings,store,executor)
    route=manager.load_routes()[0]
    manager.load_routes=lambda:[route]
    async def evaluate(route,loan,block):
        return {**row(),'loan':str(loan),'route_id':route.id,'strategy':manager.key(route,loan),'decision_id':str(loan),'decision':{'status':'SIMULATION_REQUIRED','net_profit':'300'}}
    manager.evaluate=evaluate
    block={'number':100,'hash':HexBytes(row()['hash'])}
    for loan in route.loans:
        manager.coordinators[manager.key(route,loan)]=SimpleNamespace(w3=SimpleNamespace(eth=SimpleNamespace(get_block=AsyncMock(return_value=block))))
    asyncio.run(manager.cycle(block))
    assert executor.process.await_count==2
    assert store.db.execute('SELECT value FROM settings WHERE key=?',('quarantine:'+route.id,)).fetchone()
    assert any(json.loads(r[0])['kind']=='RECOVERY_ABORT_QUARANTINE' for r in store.db.execute('SELECT payload FROM audit'))
