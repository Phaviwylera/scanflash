"""One atomic transaction, durable intent, bounded signer, receipt reconciliation.

Shadow mode never signs or broadcasts. No MetaMask auto-approval is attempted.
"""
import asyncio
import hashlib
import json
import time
from decimal import Decimal as D, ROUND_CEILING

from eth_account import Account
from web3 import AsyncWeb3, AsyncHTTPProvider, Web3
from web3.exceptions import TransactionNotFound
from .quotes import EXECUTOR, abi
import httpx
from .governance import load_manifest
from .settlement import settled_pnl

READ_EXECUTOR=[abi('pool',[],['address']),abi('profitRecipient',[],['address']),
               abi('owner',[],['address']),abi('isKeeper',[('account','address')],['bool'])]
PROFIT_TOPIC=Web3.keccak(text='ProfitSent(address,address,uint256)').to_0x_hex()
FATAL=['NotKeeper()','NotOwner()','NotPool()','Paused()','SameDex()','SameToken()',
       'PolicyDenied()','InvalidInitiator(address)','UnexpectedAsset(address,address)','UnexpectedAmount(uint256,uint256)']


def classify_failure(error):
    text=str(error)
    for signature in FATAL:
        if signature.split('(')[0] in text or Web3.keccak(text=signature)[:4].hex() in text:
            return 'CONFIGURATION'
    if 'InsufficientProfit' in text or 'ProfitBelowMinimum' in text or 'revert' in text.lower():
        return 'EXECUTION'
    return 'INFRASTRUCTURE'


class RestrictedSigner:
    def __init__(self,cfg):
        self.cfg=cfg
        self.account=Account.from_key(cfg.signing_key) if cfg.signing_key else None

    def ready(self):
        c=self.cfg
        return bool(c.execution_mode=='live' and self.account and c.operator
                    and self.account.address.lower()==c.operator.lower() and c.max_daily_gas_eth>0
                    and c.max_gas_gwei>0 and c.max_loan_usd>0 and c.profit_recipient
                    and c.submission_rpc_url.startswith('https://'))

    def sign(self,tx,executor,loan_usd):
        if not self.ready(): raise ValueError('SIGNER_OR_LIMITS_NOT_CONFIGURED')
        if tx['chainId']!=self.cfg.chain_id or tx['to'].lower()!=executor.lower() or tx['value']!=0:
            raise ValueError('SIGNER_POLICY_VIOLATION')
        if D(loan_usd)>self.cfg.max_loan_usd or D(tx['maxFeePerGas'])/D(10)**9>self.cfg.max_gas_gwei:
            raise ValueError('SIGNER_LIMIT_EXCEEDED')
        if not tx['data'].startswith('0x'+Web3.keccak(text='executeArbitrage((address,address,address,address,uint256,uint256,uint256,uint256,uint256,bytes,bytes))')[:4].hex()):
            raise ValueError('SIGNER_SELECTOR_DENIED')
        return self.account.sign_transaction(tx)


class RemoteSigner:
    """Collector holds only a scoped service credential, never the trading key."""
    def __init__(self,cfg): self.cfg=cfg
    def ready(self):
        return bool(self.cfg.execution_mode=='live' and self.cfg.signer_url and self.cfg.signer_token and self.cfg.mandate_path and not self.cfg.signing_key)
    async def request(self,path,body):
        if not self.ready(): raise ValueError('INDEPENDENT_SIGNER_NOT_CONFIGURED')
        # Internal loopback/private service only; no browser or public proxy.
        async with httpx.AsyncClient(timeout=40) as client:
            result=await client.post(self.cfg.signer_url.rstrip('/')+path,json=body,headers={'Authorization':'Bearer '+self.cfg.signer_token})
            result.raise_for_status()
            return result.json()


class ExecutorAdapter:
    def __init__(self,store,cfg):
        self.store,self.cfg=store,cfg
        self.lock=asyncio.Lock()
        self.signer=RemoteSigner(cfg)
        for item in store.attempts(10000):
            if item['status']=='PREPARED' and not item.get('tx_hash'):
                store.update_attempt(item['id'],'BLOCKED',reason='Recovered unsigned intent after restart')

    def prerequisites(self,coordinator):
        c=coordinator.cfg
        return all(Web3.is_address(v) for v in (c.executor,c.operator,c.adapter_a,c.adapter_b))

    def transaction(self,row,coordinator,risk,gas,fee,tip,nonce):
        c=coordinator.cfg
        scale=D(10)**row['token_decimals']
        cost=D(gas)*D(fee)/D(10)**18*D(row['eth_usd'])/D(row['token_usd'])+c.builder_payment
        floor=int(((c.minimum_profit+cost+risk)*scale).to_integral_value(rounding=ROUND_CEILING))
        args=(Web3.to_checksum_address(c.token_in),Web3.to_checksum_address(c.token_out),
              Web3.to_checksum_address(c.adapter_a),Web3.to_checksum_address(c.adapter_b),
              int(row['amount_in_raw']),int(row['amount_out_a_raw'])*(10000-c.slippage_bps)//10000,
              int(row['amount_out_b_raw'])*(10000-c.slippage_bps)//10000,floor,
              row['timestamp']+c.max_age_seconds,bytes.fromhex(row['data_a']),bytes.fromhex(row['data_b']))
        data=coordinator.contract(c.executor,EXECUTOR).encode_abi('executeArbitrage',args=[args])
        return {'chainId':c.chain_id,'to':Web3.to_checksum_address(c.executor),'value':0,
                'data':data,'gas':gas,'maxFeePerGas':fee,'maxPriorityFeePerGas':tip,'nonce':nonce},cost

    async def process(self,row,coordinator,cfg,health):
        if self.store.paused() or time.time()-row['timestamp']>cfg.max_age_seconds:
            return {'status':'REJECTED','reason':'Paused or stale'}
        decision=row['decision']
        if decision['status'] not in ('SIMULATION_REQUIRED','GO'):
            return {'status':'REJECTED','reason':'Economic/risk gate failed'}
        if not self.prerequisites(coordinator):
            return {'status':'BLOCKED','reason':'Executor/operator/adapters not configured'}
        if health.status(row['strategy'])['status']=='PAUSED':
            return {'status':'BLOCKED','reason':'Model drift pause'}
        if health.status(row['strategy'],'EXECUTION')['status']=='PAUSED':
            return {'status':'BLOCKED','reason':'Execution forecast drift pause'}
        if self.store.db.execute('SELECT 1 FROM settings WHERE key=?',('executor_pause:'+row['route_id'],)).fetchone():
            return {'status':'BLOCKED','reason':'Executor configuration quarantined'}
        async with self.lock:
            return await self._process(row,coordinator,cfg,health)

    async def _process(self,row,c,cfg,health):
        operator=Web3.to_checksum_address(c.cfg.operator)
        opportunity=hashlib.sha256((row['strategy']+':'+row['hash']).encode()).hexdigest()
        now=time.time()
        attempt={'config_version':self.store.config_version,'id':opportunity,'opportunity':opportunity,'strategy':row['strategy'],'created':now,
                 'sender':operator.lower() if cfg.execution_mode=='live' else '', 'snapshot':row,
                 'route':{key:getattr(c.cfg,key) for key in ('executor','operator','adapter_a','adapter_b','token_in','token_out','token_usd_feed','eth_usd_feed')},
                 'reserved_wei':0}
        if not self.store.claim(attempt): return {'status':'REJECTED','reason':'Duplicate opportunity or pending operator nonce'}
        try:
            block=await c.w3.eth.get_block('latest')
            if block['hash'].to_0x_hex()!=row['hash']: raise ValueError('STALE_BLOCK')
            for address in (c.cfg.executor,c.cfg.adapter_a,c.cfg.adapter_b):
                if not await c.w3.eth.get_code(Web3.to_checksum_address(address),block_identifier=block['number']):
                    raise ValueError('CONFIGURATION_MISSING_BYTECODE')
            bot=c.contract(c.cfg.executor,READ_EXECUTOR)
            pool,recipient,owner,keeper=await asyncio.gather(
                bot.functions.pool().call(block_identifier=block['number']),
                bot.functions.profitRecipient().call(block_identifier=block['number']),
                bot.functions.owner().call(block_identifier=block['number']),
                bot.functions.isKeeper(operator).call(block_identifier=block['number']))
            if pool.lower()!=c.cfg.aave_pool.lower() or not (keeper or owner.lower()==operator.lower()):
                raise ValueError('CONFIGURATION_OPERATOR_OR_LENDER')
            if cfg.execution_mode=='live' and recipient.lower()!=cfg.profit_recipient.lower():
                raise ValueError('CONFIGURATION_BENEFICIARY')
            nonce=await c.w3.eth.get_transaction_count(operator,'pending')
            fee=int(block['baseFeePerGas'])*2+int(row['priority_fee_wei'])
            gas=row['gas_units']
            risk=D(row['decision']['risk_reserve'])
            tx,cost=self.transaction(row,c,risk,gas,fee,int(row['priority_fee_wei']),nonce)
            if cfg.execution_mode=='live':
                if not self.signer.ready(): raise ValueError('CONFIGURATION_INDEPENDENT_SIGNER_REQUIRED')
                auth=await self.signer.request('/v1/authorize',{'attempt_id':opportunity,'transaction':tx})
                tx=auth['transaction']
                if auth['config_version']!=self.store.config_version: raise ValueError('CONFIGURATION_MANDATE_MISMATCH')
            call={**tx,'from':operator}
            await c.w3.eth.call(call,block_identifier=block['number'])
            estimated=await c.w3.eth.estimate_gas(call,block_identifier=block['number'])
            gas=max(gas,(estimated*120+99)//100)
            # Final payload/floor must be simulated again after changing gas.
            tx,cost=self.transaction(row,c,risk,gas,fee,int(row['priority_fee_wei']),nonce)
            if cfg.execution_mode=='live':
                auth=await self.signer.request('/v1/authorize',{'attempt_id':opportunity,'transaction':tx})
                tx=auth['transaction']
                if auth['config_version']!=self.store.config_version: raise ValueError('CONFIGURATION_MANDATE_MISMATCH')
            net=D(row['proceeds'])-D(row['loan'])-D(row['premium'])-cost
            if net<=c.cfg.minimum_profit+risk:
                self.store.update_attempt(opportunity,'REJECTED',reason='DPI failed after gas repricing')
                return {'status':'RETRY_SIZE','reason':'Updated gas cost fails DPI'}
            await c.w3.eth.call({**tx,'from':operator},block_identifier=block['number'])
            if (await c.w3.eth.get_block('latest'))['hash']!=block['hash']:
                raise ValueError('STALE_BLOCK')
            digest=Web3.keccak(text=json.dumps(tx,sort_keys=True)).to_0x_hex()
            row.update(cost=str(cost),gas_units=gas,simulation_ok=True,simulation_status='EXACT_CALL_PASSED')
            row['decision'].update(status='GO',reason='Exact payload simulation passed; signer mode governs submission',
                net_profit=str(net),dpi=str(net/(c.cfg.minimum_profit+risk)),profit_percent=str(net/D(row['loan'])*100))
            self.store.update_attempt(opportunity,'PREPARED',transaction=tx,payload_hash=digest,nonce=nonce,
                                      predicted_net=str(net),lower_bound=str(net-risk),reserved_wei=gas*fee,recipient=recipient)
            self.store.event(time.time(),'EXACT_SIMULATION_PASSED',opportunity)
            if cfg.execution_mode=='shadow':
                self.store.update_attempt(opportunity,'SHADOW_READY',reason='Prepared and simulated; signing disabled')
                return {'status':'SHADOW_READY','attempt_id':opportunity,'payload_hash':digest}
            if not self.signer.ready() or cfg.builder_payment!=0:
                self.store.update_attempt(opportunity,'BLOCKED',reason='Signer, limits, or submission configuration missing')
                return {'status':'BLOCKED','reason':'Signer, limits, or submission configuration missing'}
            # Diagnostics do not authorize capital. A bounded pilot requires
            # explicit operator configuration; no automatic promotion to live.
            if not cfg.allow_pilot:
                self.store.update_attempt(opportunity,'BLOCKED',reason='Explicit pilot authorization required')
                return {'status':'BLOCKED','reason':'Explicit pilot authorization required'}
            day=int(now//86400)*86400
            maximum=int(cfg.max_daily_gas_eth*D(10)**18)
            if self.store.gas_committed(day,exclude=opportunity)+gas*fee>maximum:
                self.store.update_attempt(opportunity,'BLOCKED',reason='Daily gas budget exhausted')
                return {'status':'BLOCKED','reason':'Daily gas budget exhausted'}
            if await c.w3.eth.get_balance(operator)<gas*fee: raise ValueError('INSUFFICIENT_GAS_FUNDS')
            if self.store.paused() or time.time()-row['timestamp']>cfg.max_age_seconds:
                self.store.update_attempt(opportunity,'REJECTED',reason='Pause/freshness gate changed before signing')
                return {'status':'REJECTED','reason':'Pause/freshness gate changed before signing'}
            self.store.update_attempt(opportunity,'UNKNOWN',reason='Independent signature request in progress; nonce retained')
            signed=await self.signer.request('/v1/sign',{'attempt_id':opportunity,'transaction':tx})
            raw=bytes.fromhex(signed['raw_transaction'].removeprefix('0x'))
            tx_hash=Web3.keccak(raw).to_0x_hex()
            if tx_hash!=signed['tx_hash'] or Account.recover_transaction(raw).lower()!=operator.lower():
                self.store.halt('SIGNER_RESPONSE_INTEGRITY')
                raise ValueError('SIGNER_RESPONSE_INTEGRITY')
            # Persist bytes before any network IO; nonce remains reserved on uncertainty.
            self.store.update_attempt(opportunity,'SIGNED',tx_hash=tx_hash,raw_transaction='0x'+raw.hex(),recipient=recipient)
            self.store.forecast({'id':opportunity,'strategy':row['strategy'],'scope':'EXECUTION',
                'block':row['block'],'hash':row['hash'],'lower_bound':str(net-risk),'expected':str(net),
                'prediction_kind':'conditional_on_success','model_version':'empirical-deterioration-v1'})
            submission=AsyncWeb3(AsyncHTTPProvider(cfg.submission_rpc_url,request_kwargs={'timeout':10}))
            try:
                returned=await submission.eth.send_raw_transaction(raw)
                if returned.to_0x_hex()!=tx_hash: raise ValueError('HASH_MISMATCH')
                self.store.update_attempt(opportunity,'SUBMITTED')
            except Exception:
                self.store.update_attempt(opportunity,'UNKNOWN',reason='Submission acknowledgment unavailable; nonce remains reserved')
            return {'status':'SUBMITTED_OR_PENDING','attempt_id':opportunity,'tx_hash':tx_hash}
        except Exception as error:
            state=self.store.db.execute('SELECT status FROM attempts WHERE id=?',(opportunity,)).fetchone()
            if state and state[0] in ('SIGNED','SUBMITTED','UNKNOWN','MINED','CONFIRMED'):
                self.store.update_attempt(opportunity,'UNKNOWN',reason='Post-signing uncertainty; retain nonce')
                return {'status':'SUBMITTED_OR_PENDING','attempt_id':opportunity}
            kind='CONFIGURATION' if 'CONFIGURATION' in str(error) else classify_failure(error)
            self.store.update_attempt(opportunity,'SIMULATION_FAILED',failure_class=kind)
            self.store.event(time.time(),'EXECUTOR_FAILURE',opportunity+':'+kind)
            if kind=='CONFIGURATION':
                self.store.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('executor_pause:'+row['route_id'],'1'))
                self.store.db.commit()
            return {'status':'SIMULATION_FAILED' if kind=='EXECUTION' else 'BLOCKED','failure_class':kind,'attempt_id':opportunity}

    async def reconcile(self,w3,health):
        if self.signer.ready():
            try:
                governance=await self.signer.request('/v1/reconcile',{})
                if governance.get('halted'): self.store.halt('SIGNER_'+governance['halted'])
            except Exception:
                self.store.halt('SIGNER_RECONCILIATION_UNAVAILABLE')
        for item in self.store.attempts(pending=True):
            try:
                if not item.get('tx_hash'):
                    if not self.signer.ready() or time.time()-item['created']>=self.cfg.max_age_seconds:
                        continue # uncertain signature remains reserved for investigation
                    recovered=await self.signer.request('/v1/sign',{'attempt_id':item['id'],'transaction':item['transaction']})
                    raw=bytes.fromhex(recovered['raw_transaction'].removeprefix('0x'))
                    if Account.recover_transaction(raw).lower()!=item['sender'] or Web3.keccak(raw).to_0x_hex()!=recovered['tx_hash']:
                        self.store.halt('SIGNATURE_RECOVERY_INTEGRITY'); continue
                    item=self.store.update_attempt(item['id'],'SIGNED',tx_hash=recovered['tx_hash'],raw_transaction='0x'+raw.hex())
                receipt=await w3.eth.get_transaction_receipt(item['tx_hash'])
                block=await w3.eth.get_block(receipt['blockNumber'])
                if block['hash']!=receipt['blockHash']:
                    self.store.update_attempt(item['id'],'UNKNOWN',reason='Receipt reorg; awaiting canonical inclusion')
                    continue
                head=await w3.eth.block_number
                gas_wei=int(receipt['gasUsed'])*int(receipt['effectiveGasPrice'])
                status='CONFIRMED' if head-receipt['blockNumber']+1>=self.cfg.confirmations else 'MINED'
                finalized=await w3.eth.get_block('finalized')
                if finalized['number']<receipt['blockNumber']:
                    self.store.update_attempt(item['id'],status,actual_gas_wei=gas_wei,mined_block=receipt['blockNumber'])
                    continue
                row=item['snapshot']
                # Value gas at independent receipt-block feeds, not entry prices.
                from types import SimpleNamespace
                from .quotes import QuoteCoordinator
                c=QuoteCoordinator(SimpleNamespace(**{**self.cfg.model_dump(),**item['route']}))
                eth_usd,token_usd=await asyncio.gather(c.feed(item['route']['eth_usd_feed'],block),c.feed(item['route']['token_usd_feed'],block))
                gas_token=D(gas_wei)/D(10)**18*eth_usd/token_usd
                profit_raw=0
                if receipt['status']==1:
                    matches=[log for log in receipt['logs'] if log['address'].lower()==item['route']['executor'].lower()
                             and log['topics'] and log['topics'][0].to_0x_hex()==PROFIT_TOPIC
                             and '0x'+log['topics'][1].hex()[-40:]==item['recipient'].lower()
                             and '0x'+log['topics'][2].hex()[-40:]==item['route']['token_in'].lower()]
                    if len(matches)!=1: raise ValueError('PROFIT_EVENT_RECONCILIATION_FAILED')
                    profit_raw=int.from_bytes(matches[0]['data'],'big')
                reconciliation={}
                if receipt['status']==1 and self.cfg.execution_mode=='live':
                    reconciliation=settled_pnl(receipt,item['route']['executor'],item['recipient'],item['route']['token_in'],int(row['amount_in_raw']),row['token_decimals'],gas_token,token_usd)
                    if reconciliation['reconciliation_status']=='HALTED': self.store.halt('RECONCILIATION_GT_20_BPS')
                    elif reconciliation['reconciliation_status']=='ALERT':
                        self.store.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('executor_pause:'+row['route_id'],'1'))
                        self.store.db.commit()
                        self.store.event(time.time(),'RECONCILIATION_ALERT',reconciliation,attempt_id=item['id'])
                net=D(profit_raw)/D(10)**row['token_decimals']-gas_token
                outcome='SUCCESS' if receipt['status']==1 else 'REVERTED'
                self.store.update_attempt(item['id'],'FINALIZED',outcome=outcome,actual_gas_wei=gas_wei,
                    reconciliation=reconciliation,realized_net=str(net),mined_block=receipt['blockNumber'],receipt_hash=receipt['blockHash'].to_0x_hex())
                self.store.resolve_forecast(item['id'],net if outcome=='SUCCESS' else None,outcome)
                self.store.event(time.time(),'SETTLEMENT_'+outcome,item['id'])
                if outcome=='REVERTED':
                    self.store.halt('EXECUTION_REVERTED')
            except TransactionNotFound:
                if item['status'] in ('MINED','CONFIRMED'):
                    self.store.update_attempt(item['id'],'UNKNOWN',reason='Receipt disappeared after reorg')
                    self.store.pause(True)
                elif (item.get('raw_transaction') and self.signer.ready() and not self.store.paused()
                      and time.time()-item['created']<self.cfg.max_age_seconds):
                    raw=bytes.fromhex(item['raw_transaction'].removeprefix('0x'))
                    if Account.recover_transaction(raw).lower()!=item['sender']:
                        self.store.pause(True)
                        continue
                    # Idempotent rebroadcast of the exact persisted bytes only.
                    relay=AsyncWeb3(AsyncHTTPProvider(self.cfg.submission_rpc_url,request_kwargs={'timeout':10}))
                    try:
                        await relay.eth.send_raw_transaction(raw)
                        self.store.update_attempt(item['id'],'SUBMITTED')
                    except Exception:
                        self.store.event(time.time(),'REBROADCAST_PENDING',item['id'])
                # Unknown broadcasts retain their nonce until investigated.
            except Exception as error:
                if self.cfg.execution_mode=='live': self.store.halt('RECONCILIATION_INTEGRITY_OR_DATA_FAILURE')
                self.store.event(time.time(),'RECONCILIATION_PENDING',item['id']+':'+type(error).__name__)
