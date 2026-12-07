"""Fail-closed mandate, independent admission and versioned execution policy."""
import hashlib
import json
import time
from decimal import Decimal as D
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, model_validator
from web3 import Web3

TREASURY='0xE4754d8237C9528FC23E81F9BB8F0aEE9B646bF8'

class ExecutionMandate(BaseModel):
    model_config=ConfigDict(extra='forbid', frozen=True)
    treasury: str=TREASURY
    chain_id: int=1
    strategy: str='atomic_arbitrage'
    max_notional_usd: D=Field(D('50000'),gt=0,le=50000)
    max_leverage: D=Field(D('2.5'),gt=0,le=D('2.5'))
    collateral_buffer: D=Field(D('.15'),ge=D('.15'),le=1)
    daily_drawdown: D=Field(D('.05'),gt=0,le=D('.05'))
    gas_notional_fraction: D=Field(D('.15'),gt=0,le=D('.15'))
    absolute_daily_gas_eth: D=Field(D('0'),ge=0)
    per_tx_gas_eth: D=Field(D('0'),ge=0)
    emergency_reserve_eth: D=Field(D('0'),ge=0)
    max_fee_gwei: D=Field(D('0'),ge=0)
    max_gas_units: int=Field(600000,gt=0,le=2000000)
    max_expiry_seconds: int=Field(30,gt=0,le=60)
    max_slippage_bps: int=Field(10,ge=0,le=100)
    equity_max_age_seconds: int=Field(60,gt=0,le=300)
    # No interpretation of leverage/collateral is silently invented for flash loans.
    exposure_basis: str='UNAPPROVED'
    approved: bool=False
    @model_validator(mode='after')
    def validate_scope(self):
        if self.chain_id!=1 or self.strategy!='atomic_arbitrage': raise ValueError('UNSUPPORTED_MANDATE')
        if self.treasury.lower()!=TREASURY.lower(): raise ValueError('TREASURY_MISMATCH')
        if self.exposure_basis not in ('UNAPPROVED','gross_flash_notional_over_scoped_equity'): raise ValueError('EXPOSURE_BASIS')
        return self
    @property
    def version(self):
        return '0x'+hashlib.sha256(self.model_dump_json().encode()).hexdigest()
    def collateral_required(self,notional):
        return max(D(notional)/self.max_leverage,D(notional)*self.collateral_buffer)
    def ready(self):
        return self.approved and self.exposure_basis!='UNAPPROVED' and min(self.absolute_daily_gas_eth,self.per_tx_gas_eth,self.max_fee_gwei)>0


def load_manifest(path):
    data=json.loads(Path(path).read_text())
    mandate=ExecutionMandate.model_validate(data['mandate'])
    # All approved contract/path values live in the independently mounted manifest.
    if not Web3.is_address(data['executor']) or not Web3.is_address(data['operator']): raise ValueError('INVALID_OPERATOR_OR_EXECUTOR')
    if not data.get('routes'): raise ValueError('NO_APPROVED_ROUTES')
    for r in data['routes']:
        for k in ('token_in','token_out','adapter_a','adapter_b','token_usd_feed'):
            if not Web3.is_address(r[k]): raise ValueError('INVALID_ROUTE')
        if int(r['minimum_profit_raw'])<=0 or not 0<=int(r['decimals'])<=36: raise ValueError('INVALID_FLOOR')
        for k in ('data_a','data_b'): bytes.fromhex(r[k].removeprefix('0x'))
    version='0x'+hashlib.sha256(json.dumps(data,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return data,mandate,version


def reconcile_discrepancy(observed,reconstructed,notional):
    n=D(notional)
    if not n.is_finite() or n<=0: raise ValueError('MISSING_EXECUTED_NOTIONAL')
    value=D(10000)*abs(D(observed)-D(reconstructed))/n
    if not value.is_finite(): raise ValueError('INVALID_RECONCILIATION')
    return value,'HALTED' if value>20 else 'ALERT' if value>5 else 'MATCHED'
