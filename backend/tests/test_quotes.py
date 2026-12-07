import asyncio
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from hexbytes import HexBytes
from backend.config import Settings
from backend.quotes import QuoteCoordinator, TOKEN, POOL, QUOTER, ROUTER


def test_quote_pipeline_pins_both_legs_and_does_not_double_count_fees():
    cfg = Settings(_env_file=None)
    coordinator = QuoteCoordinator(cfg)
    block = {'number': 42, 'timestamp': 1000, 'hash': HexBytes('0x'+'12'*32), 'parentHash': HexBytes('0x'+'11'*32)}

    class Eth:
        @property
        def chain_id(self):
            async def value(): return 1
            return value()
        get_block = AsyncMock(return_value=block)
        fee_history = AsyncMock(return_value={'reward': [[2_000_000_000]], 'baseFeePerGas': [13_000_000_000]})

    original_codec = coordinator.w3.codec
    coordinator.w3 = SimpleNamespace(eth=Eth(), codec=original_codec)
    coordinator.feed = AsyncMock(side_effect=[D('3000'), D('1')])
    calls = []

    class Functions:
        def __init__(self, kind): self.kind = kind
        def __getattr__(self, name):
            def method(*args):
                async def call(*, block_identifier):
                    assert block_identifier == 42
                    calls.append((name, args))
                    if name == 'decimals': return 6
                    if name == 'FLASHLOAN_PREMIUM_TOTAL': return 5
                    if name == 'quoteExactInput':
                        assert args[1] == 10_000_000_000
                        return [3_000_000_000_000_000_000, [], [], 100000]
                    if name == 'getAmountsOut':
                        assert args[0] == 3_000_000_000_000_000_000
                        return [args[0], 10_300_000_000]
                    raise AssertionError(name)
                return SimpleNamespace(call=call)
            return method

    coordinator.contract = lambda address, contract_abi: SimpleNamespace(functions=Functions(contract_abi))
    result = asyncio.run(coordinator.collect(D('10000'), 42))
    assert result['proceeds'] == '10300'
    assert result['premium'] == '5'
    assert D(result['cost']) == D('13.5')
    assert result['simulation_ok'] is False
    assert result['simulation_status'] == 'SIMULATION_NOT_REQUESTED'
    assert result['hash'] == block['hash'].to_0x_hex()


def test_configuration_rejects_wrong_chain_and_non_usdc():
    with pytest.raises(ValueError): Settings(_env_file=None, chain_id=137)
    with pytest.raises(ValueError): Settings(_env_file=None, token_in='0x'+'11'*20)
