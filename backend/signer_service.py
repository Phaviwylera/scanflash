"""Isolated signer: separate process, DB, manifest, proposal and equity credentials.
No signer key belongs in the collector or Vercel. This service has no public proxy.
"""
import asyncio
import json
import os
import secrets
import time
from decimal import Decimal as D
from types import SimpleNamespace
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_abi import encode
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict
from web3 import Web3
from .governance import load_manifest
from .quotes import QuoteCoordinator, EXECUTOR, abi
from .store import Store
from .config import Settings
from .settlement import settled_pnl
from web3.exceptions import TransactionNotFound

PARAM_TYPE='(address,address,address,address,uint256,uint256,uint256,uint256,uint256,bytes,bytes)'
AUTH_ABI=[{'type':'function','name':'executeAuthorized','stateMutability':'nonpayable','inputs':[
    EXECUTOR[0]['inputs'][0],{'name':'intent','type':'bytes32'},{'name':'version','type':'bytes32'},{'name':'signature','type':'bytes'}],'outputs':[]}]
# Obtain the struct definition by name rather than relying on ABI ordering.
AUTH_ABI[0]['inputs'][0]=next(x for x in EXECUTOR if x['name']=='executeArbitrage')['inputs'][0]
READ_POLICY=[abi('configVersion',[],['bytes32']),abi('policySigner',[],['address']),abi('profitRecipient',[],['address'])]


def param_tuple(p):
    return tuple(p[k] if k not in ('dexAData','dexBData') else bytes(p[k]) for k in
                 ('tokenIn','tokenOut','dexA','dexB','amount','minOutA','minOutB','minProfit','deadline','dexAData','dexBData'))


def authorization_digest(chain,executor,p,intent,version):
    return Web3.keccak(encode(['uint256','address','bytes32','bytes32','bytes32'],
        [chain,executor,Web3.keccak(encode([PARAM_TYPE],[param_tuple(p)])),bytes.fromhex(intent),bytes.fromhex(version.removeprefix('0x'))]))


class Proposal(BaseModel):
    model_config=ConfigDict(extra='forbid')
    attempt_id: str
    transaction: dict


class EquityInput(BaseModel):
    scope: str
    start: str
    current: str
    flows: str
    observed: float


def create_signer(cfg=None,manifest_path=None,db_path=None,key=None,proposal_token=None,equity_token=None):
    cfg=cfg or Settings()
    manifest_path=manifest_path or os.environ.get('SIGNER_MANIFEST','')
    db_path=db_path or os.environ.get('SIGNER_DB','signer.sqlite3')
    key=key or os.environ.get('SIGNER_PRIVATE_KEY','')
    proposal_token=proposal_token or os.environ.get('SIGNER_API_TOKEN','')
    equity_token=equity_token or os.environ.get('SIGNER_EQUITY_TOKEN','')
    if proposal_token and proposal_token==equity_token: raise ValueError('PROPOSAL_AND_EQUITY_CREDENTIALS_MUST_DIFFER')
    app=FastAPI(title='ScanFlash independent signer')
    store=Store(db_path)
    app.state.store=store
    lock=asyncio.Lock()
    account=Account.from_key(key) if key else None
    def auth(value,token):
        if not token or not secrets.compare_digest(value,'Bearer '+token): raise HTTPException(401,'Unauthorized')
    def policy():
        if not account or not manifest_path: raise ValueError('SIGNER_NOT_CONFIGURED')
        data,m,version=load_manifest(manifest_path)
        if not data.get('equity_scope'): raise ValueError('EQUITY_SCOPE_MISSING')
        if not m.ready() or data['operator'].lower()!=account.address.lower(): raise ValueError('MANDATE_NOT_APPROVED')
        store.register_mandate(version,data)
        return data,m,version
    async def validate(proposal,authorized=False):
        data,m,version=policy()
        intent=proposal.attempt_id
        if len(intent)!=64: raise ValueError('INVALID_INTENT')
        bytes.fromhex(intent)
        tx=proposal.transaction
        if tx.get('chainId')!=1 or str(tx.get('to','')).lower()!=data['executor'].lower() or tx.get('value')!=0:
            raise ValueError('TRANSACTION_SCOPE')
        c=QuoteCoordinator(cfg)
        abi_list=AUTH_ABI if authorized else EXECUTOR
        contract=c.w3.eth.contract(address=Web3.to_checksum_address(data['executor']),abi=abi_list)
        function,args=contract.decode_function_input(tx['data'])
        if function.fn_name!=('executeAuthorized' if authorized else 'executeArbitrage'): raise ValueError('SELECTOR_DENIED')
        p=args['p']
        route=next((r for r in data['routes'] if all(str(p[k]).lower()==r[v].lower() for k,v in
            [('tokenIn','token_in'),('tokenOut','token_out'),('dexA','adapter_a'),('dexB','adapter_b')])
            and bytes(p['dexAData']).hex()==r['data_a'].removeprefix('0x').lower()
            and bytes(p['dexBData']).hex()==r['data_b'].removeprefix('0x').lower()),None)
        if not route: raise ValueError('ROUTE_DENIED')
        if store.db.execute('SELECT 1 FROM settings WHERE key=?',('route_hold:'+route['id'],)).fetchone(): raise ValueError('ROUTE_RECONCILIATION_HOLD')
        if p['amount']<=0 or p['minProfit']<int(route['minimum_profit_raw']): raise ValueError('AMOUNT_OR_FLOOR')
        block=await c.w3.eth.get_block('latest')
        if not 0<=time.time()-block['timestamp']<=cfg.max_age_seconds or not 0<p['deadline']-block['timestamp']<=m.max_expiry_seconds: raise ValueError('EXPIRY_DENIED')
        actual_chain=await c.w3.eth.chain_id
        if actual_chain!=1: raise ValueError('RPC_CHAIN_MISMATCH')
        bot=c.w3.eth.contract(address=contract.address,abi=READ_POLICY)
        onchain_version,policy_signer,recipient=await asyncio.gather(bot.functions.configVersion().call(),bot.functions.policySigner().call(),bot.functions.profitRecipient().call())
        if bytes(onchain_version).hex()!=version[2:] or policy_signer.lower()!=account.address.lower() or recipient.lower()!=m.treasury.lower(): raise ValueError('ONCHAIN_POLICY_MISMATCH')
        for address in (data['executor'],route['adapter_a'],route['adapter_b']):
            code=await c.w3.eth.get_code(Web3.to_checksum_address(address))
            expected=data.get('code_hashes',{}).get(address.lower())
            if not code or not expected or Web3.keccak(code).to_0x_hex().lower()!=expected.lower(): raise ValueError('CODE_HASH_MISMATCH')
        # Independent RPC quotes and prices; no caller-provided USD valuation.
        values=cfg.model_dump(); values.update({k:v for k,v in route.items() if k not in ('rpc_url','aave_pool','eth_usd_feed','chain_id','signing_key')})
        values['minimum_profit']=D(route['minimum_profit_raw'])/D(10)**int(route['decimals'])
        quote_c=QuoteCoordinator(SimpleNamespace(**values))
        quote=await quote_c.collect(D(p['amount'])/D(10)**int(route['decimals']),block['number'])
        if quote['token_decimals']!=int(route['decimals']): raise ValueError('DECIMALS_MISMATCH')
        for field,quoted in [('minOutA','amount_out_a_raw'),('minOutB','amount_out_b_raw')]:
            if p[field]<int(quote[quoted])*(10000-m.max_slippage_bps)//10000: raise ValueError('OUTPUT_FLOOR_DENIED')
        n=D(quote['loan'])*D(quote['token_usd'])
        gas,fee,tip=int(tx['gas']),int(tx['maxFeePerGas']),int(tx['maxPriorityFeePerGas'])
        if not 0<gas<=m.max_gas_units or not 0<=tip<=fee or D(fee)>m.max_fee_gwei*D(10)**9: raise ValueError('FEE_OR_GAS_CAP')
        cost=D(gas*fee)/D(10)**18*D(quote['eth_usd'])/D(quote['token_usd'])
        required=int(route['minimum_profit_raw'])+int((cost*D(10)**int(route['decimals'])).to_integral_value(rounding='ROUND_CEILING'))
        if p['minProfit']<required: raise ValueError('PROFIT_DOES_NOT_COVER_GAS')
        if D(quote['proceeds'])-D(quote['loan'])-D(quote['premium'])<D(p['minProfit'])/D(10)**int(route['decimals']): raise ValueError('INDEPENDENT_QUOTE_NO_GO')
        if tx['nonce']!=await c.w3.eth.get_transaction_count(account.address,'pending'): raise ValueError('NONCE_MISMATCH')
        if await c.w3.eth.get_balance(account.address)<gas*fee+int(m.emergency_reserve_eth*D(10)**18): raise ValueError('GAS_BALANCE')
        if store.halted(): raise ValueError('HALTED')
        if authorized:
            if bytes(args['intent']).hex()!=intent or bytes(args['version']).hex()!=version[2:]: raise ValueError('AUTHORIZATION_SCOPE')
            digest=authorization_digest(1,data['executor'],p,intent,version)
            if Account.recover_message(encode_defunct(primitive=digest),signature=args['signature']).lower()!=account.address.lower(): raise ValueError('AUTHORIZATION_SIGNATURE')
        return data,m,version,c,contract,p,quote,n
    @app.get('/health')
    async def health(): return {'service':'independent-signer','halted':bool(store.halted()),'configured':bool(account and manifest_path)}
    @app.post('/v1/equity')
    async def equity(body:EquityInput,authorization:str=Header(default='')):
        auth(authorization,equity_token)
        if abs(time.time()-body.observed)>30: raise HTTPException(400,'Stale attestation')
        data,m,version=policy()
        if body.scope!=data['equity_scope']: raise HTTPException(400,'Equity scope mismatch')
        store.record_equity(body.scope,body.start,body.current,body.flows,body.observed)
        return {'recorded':True}
    @app.post('/v1/halt')
    async def halt(authorization:str=Header(default='')):
        auth(authorization,equity_token); store.halt('OPERATOR_HALT'); return {'status':'HALTED'}
    @app.post('/v1/authorize')
    async def authorize(body:Proposal,authorization:str=Header(default='')):
        auth(authorization,proposal_token)
        async with lock:
            try:
                data,m,version,c,contract,p,quote,n=await validate(body)
                # Authorization alone cannot move funds: only the isolated account is keeper.
                digest=authorization_digest(1,data['executor'],p,body.attempt_id,version)
                signature=account.sign_message(encode_defunct(primitive=digest)).signature
                out=c.w3.eth.contract(address=contract.address,abi=AUTH_ABI)
                tx={**body.transaction,'data':out.encode_abi('executeAuthorized',args=[param_tuple(p),bytes.fromhex(body.attempt_id),bytes.fromhex(version[2:]),signature])}
                return {'transaction':tx,'config_version':version}
            except Exception as error: raise HTTPException(409,str(error) if isinstance(error,ValueError) else 'SIGNER_VALIDATION_UNAVAILABLE')
    @app.post('/v1/sign')
    async def sign(body:Proposal,authorization:str=Header(default='')):
        auth(authorization,proposal_token)
        async with lock:
            try:
                saved=store.db.execute('SELECT value FROM settings WHERE key=?',('signed:'+body.attempt_id,)).fetchone()
                if saved:
                    prior=json.loads(saved[0])
                    if store.halted() or prior.get('transaction')!=body.transaction: raise ValueError('INTENT_ALREADY_SIGNED_OR_HALTED')
                    return {'raw_transaction':prior['raw'],'tx_hash':prior['hash'],'config_version':prior['version']}
                data,m,version,c,contract,p,quote,n=await validate(body,True)
                # Signer owns reservation and transaction construction, never trusts additional fields.
                tx={k:body.transaction[k] for k in ('chainId','to','value','data','gas','maxFeePerGas','maxPriorityFeePerGas','nonce')}
                await c.w3.eth.call({**tx,'from':account.address},block_identifier=quote['block'])
                if await c.w3.eth.estimate_gas({**tx,'from':account.address})>tx['gas']: raise ValueError('GAS_TOO_LOW')
                erow=store.db.execute('SELECT scope FROM equity ORDER BY day DESC LIMIT 1').fetchone()
                if not erow or erow[0]!=data['equity_scope']: raise ValueError('EQUITY_SCOPE_MISMATCH')
                store.reserve(body.attempt_id,account.address,tx['nonce'],n,tx['gas']*tx['maxFeePerGas'],quote['eth_usd'],m)
                # A crash after reservation or signing retains the nonce; no automatic release.
                signed=account.sign_transaction(tx)
                store.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",('signed:'+body.attempt_id,json.dumps({'raw':signed.raw_transaction.to_0x_hex(),'hash':signed.hash.to_0x_hex(),'token':p['tokenIn'],'principal':p['amount'],'quote':quote,'recipient':m.treasury,'executor':data['executor'],'transaction':tx,'version':version})))
                store.reservation_signed(body.attempt_id,signed.hash.to_0x_hex())
                return {'raw_transaction':signed.raw_transaction.to_0x_hex(),'tx_hash':signed.hash.to_0x_hex(),'config_version':version}
            except Exception as error: raise HTTPException(409,str(error) if isinstance(error,ValueError) else 'SIGNER_VALIDATION_UNAVAILABLE')
    @app.post('/v1/reconcile')
    async def reconcile(authorization:str=Header(default='')):
        auth(authorization,proposal_token)
        async with lock:
            c=QuoteCoordinator(cfg)
            rows=store.db.execute("SELECT id FROM reservations WHERE state IN ('SIGNED','UNKNOWN')").fetchall()
            completed=[]
            for (intent,) in rows:
                saved=store.db.execute('SELECT value FROM settings WHERE key=?',('signed:'+intent,)).fetchone()
                if not saved: store.halt('MISSING_SIGNED_RECORD'); continue
                item=json.loads(saved[0])
                try:
                    receipt=await c.w3.eth.get_transaction_receipt(item['hash'])
                    block=await c.w3.eth.get_block(receipt['blockNumber'])
                    if block['hash']!=receipt['blockHash']:
                        store.halt('RECEIPT_REORG'); continue
                    final=await c.w3.eth.get_block('finalized')
                    if final['number']<receipt['blockNumber']: continue
                    eth_usd=await c.feed(cfg.eth_usd_feed,block)
                    # Receipt-block token feed is captured from independently approved route metadata.
                    data,m,version=policy()
                    route=next(r for r in data['routes'] if r['token_in'].lower()==item['token'].lower())
                    token_usd=await c.feed(route['token_usd_feed'],block)
                    gas_wei=int(receipt['gasUsed'])*int(receipt['effectiveGasPrice'])
                    gas_token=D(gas_wei)/D(10)**18*eth_usd/token_usd
                    if receipt['status']==0:
                        result={'observed_net':str(-gas_token),'reconciliation_status':'REVERTED'}
                        store.halt('EXECUTION_REVERTED')
                    else:
                        result=settled_pnl(receipt,item['executor'],item['recipient'],item['token'],item['principal'],item['quote']['token_decimals'],gas_token,token_usd)
                        if result['reconciliation_status']=='HALTED': store.halt('RECONCILIATION_GT_20_BPS')
                        elif result['reconciliation_status']=='ALERT':
                            store.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('route_hold:'+route['id'],'1'))
                            store.db.commit()
                    store.settle_reservation(intent,gas_wei,D(gas_wei)/D(10)**18*eth_usd,block['timestamp'])
                    store.event(time.time(),'INDEPENDENT_SETTLEMENT',result,attempt_id=intent,transaction_hash=item['hash'])
                    completed.append({'attempt_id':intent,**result})
                except TransactionNotFound:
                    # Never release a reservation just because the RPC cannot see a transaction.
                    continue
                except Exception:
                    store.halt('SETTLEMENT_INTEGRITY_OR_DATA_FAILURE')
            return {'halted':store.halted(),'completed':completed}
    return app
