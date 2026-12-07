"""Cross-check venue execution events against actual ERC20 transfer receipts."""
from decimal import Decimal as D
from eth_abi import decode
from web3 import Web3
from .governance import reconcile_discrepancy

ARB_TOPIC=Web3.keccak(text='ArbitrageExecuted(address,address,uint256,uint256,uint256,uint256,uint256)')
TRANSFER_TOPIC=Web3.keccak(text='Transfer(address,address,uint256)')
PROFIT_TOPIC=Web3.keccak(text='ProfitSent(address,address,uint256)')

def settled_pnl(receipt,executor,recipient,token,principal,decimals,gas_token,token_usd):
    def same(a,b): return a.lower()==b.lower()
    def addr(t): return '0x'+bytes(t).hex()[-40:]
    trades=[x for x in receipt['logs'] if same(x['address'],executor) and x['topics'] and bytes(x['topics'][0])==ARB_TOPIC and len(x['topics'])==3 and same(addr(x['topics'][1]),token)]
    profits=[x for x in receipt['logs'] if same(x['address'],executor) and x['topics'] and bytes(x['topics'][0])==PROFIT_TOPIC and len(x['topics'])==3 and same(addr(x['topics'][1]),recipient) and same(addr(x['topics'][2]),token)]
    transfers=[x for x in receipt['logs'] if same(x['address'],token) and len(x['topics'])==3 and bytes(x['topics'][0])==TRANSFER_TOPIC and same(addr(x['topics'][1]),executor) and same(addr(x['topics'][2]),recipient)]
    if len(trades)!=1 or len(profits)!=1 or not transfers: raise ValueError('UNRECONCILED_PROFIT_OR_TRANSFER')
    amount,a,b,premium,reported=decode(['uint256']*5,bytes(trades[0]['data']))
    paid=int.from_bytes(bytes(profits[0]['data']),'big')
    transferred=sum(int.from_bytes(bytes(x['data']),'big') for x in transfers)
    if amount!=principal or transferred!=paid: raise ValueError('PRINCIPAL_OR_TRANSFER_MISMATCH')
    scale=D(10)**decimals
    observed=D(transferred)/scale-D(gas_token)
    reconstructed=D(b-amount-premium)/scale-D(gas_token)
    bps,status=reconcile_discrepancy(observed*D(token_usd),reconstructed*D(token_usd),D(amount)/scale*D(token_usd))
    return {'observed_net':str(observed),'reconstructed_net':str(reconstructed),'discrepancy_bps':str(bps),'reconciliation_status':status}
