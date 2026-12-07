"""Mainnet USDC -> token (V3) -> USDC (Sushi V2), pinned to one block."""
import asyncio
import time
from decimal import Decimal, ROUND_CEILING
from web3 import AsyncWeb3, AsyncHTTPProvider, Web3

D = Decimal


def abi(name, inputs, outputs, mutability="view"):
    return {"type": "function", "name": name, "stateMutability": mutability,
            "inputs": [{"name": key, "type": kind} for key, kind in inputs],
            "outputs": [{"name": "", "type": kind} for kind in outputs]}


TOKEN = [abi("decimals", [], ["uint8"])]
POOL = [abi("FLASHLOAN_PREMIUM_TOTAL", [], ["uint128"])]
QUOTER = [abi("quoteExactInput", [("path", "bytes"), ("amountIn", "uint256")],
              ["uint256", "uint160[]", "uint32[]", "uint256"], "nonpayable")]
ROUTER = [abi("getAmountsOut", [("amountIn", "uint256"), ("path", "address[]")], ["uint256[]"])]
FEED = [abi("decimals", [], ["uint8"]), abi("latestRoundData", [], ["uint80", "int256", "uint256", "uint256", "uint80"])]
PARAMS = [("tokenIn", "address"), ("tokenOut", "address"), ("dexA", "address"), ("dexB", "address"),
          ("amount", "uint256"), ("minOutA", "uint256"), ("minOutB", "uint256"),
          ("minProfit", "uint256"), ("deadline", "uint256"), ("dexAData", "bytes"), ("dexBData", "bytes")]
EXECUTOR = [abi("executeArbitrage", [], [], "nonpayable")]
EXECUTOR[0]["inputs"] = [{"name": "p", "type": "tuple", "components": [{"name": n, "type": t} for n, t in PARAMS]}]


class QuoteCoordinator:
    def __init__(self, settings):
        self.cfg = settings
        self.w3 = AsyncWeb3(AsyncHTTPProvider(settings.rpc_url, request_kwargs={"timeout": 12}))

    def contract(self, address, contract_abi):
        return self.w3.eth.contract(address=Web3.to_checksum_address(address), abi=contract_abi)

    async def feed(self, address, block):
        feed = self.contract(address, FEED)
        decimals, data = await asyncio.gather(feed.functions.decimals().call(block_identifier=block["number"]),
                                              feed.functions.latestRoundData().call(block_identifier=block["number"]))
        maximum_age=self.cfg.feed_max_age_seconds
        if address.lower()==self.cfg.eth_usd_feed.lower():
            maximum_age=min(maximum_age,self.cfg.eth_feed_max_age_seconds)
        if (data[1] <= 0 or data[3] == 0 or data[3] > block["timestamp"]
                or block["timestamp"] - data[3] > maximum_age or data[4] < data[0]):
            raise ValueError("STALE_PRICE_REFERENCE")
        return D(data[1]) / D(10)**decimals

    async def collect(self, loan, block_number=None):
        c = self.cfg
        if await self.w3.eth.chain_id != c.chain_id:
            raise ValueError("CHAIN_MISMATCH")
        block = await self.w3.eth.get_block(block_number if block_number is not None else "latest")
        number = block["number"]
        token = self.contract(c.token_in, TOKEN)
        decimals, premium_bps, eth_usd, token_usd, fees = await asyncio.gather(
            token.functions.decimals().call(block_identifier=number),
            self.contract(c.aave_pool, POOL).functions.FLASHLOAN_PREMIUM_TOTAL().call(block_identifier=number),
            self.feed(c.eth_usd_feed, block), self.feed(c.token_usd_feed, block),
            self.w3.eth.fee_history(5, number, [75]))
        if not 0 <= decimals <= 36:
            raise ValueError("INVALID_TOKEN_DECIMALS")
        scale = D(10)**decimals
        raw_amount = loan * scale
        if raw_amount != raw_amount.to_integral_value():
            raise ValueError("LOAN_PRECISION_EXCEEDS_TOKEN_DECIMALS")
        amount = int(raw_amount)
        out_a, data_a = await self.quote_leg('a', c.token_in, c.token_out, amount, number)
        out_b, data_b = await self.quote_leg('b', c.token_out, c.token_in, out_a, number)
        if out_a <= 0 or out_b <= 0:
            raise ValueError("EMPTY_QUOTE")
        # Conservative upward rounding; actual premium remains lender-controlled.
        premium = int((D(amount) * D(premium_bps) / 10000).to_integral_value(rounding=ROUND_CEILING))
        rewards = sorted(int(row[0]) for row in fees["reward"] if row)
        tip = rewards[len(rewards)//2] if rewards else 0
        base_fee = int(fees["baseFeePerGas"][-1])  # next-block estimate
        gas_price = base_fee + tip
        gas_units = c.gas_units
        after = await self.w3.eth.get_block(number)
        if after["hash"] != block["hash"]:
            raise ValueError("REORG_DURING_QUOTE")
        cost = D(gas_units) * D(gas_price) / D(10)**18 * eth_usd / token_usd + c.builder_payment
        return {"block": number, "hash": block["hash"].to_0x_hex(), "parent_hash": block["parentHash"].to_0x_hex(),
                "timestamp": block["timestamp"], "observed_at": time.time(), "loan": str(loan),
                "amount_in_raw": str(amount), "amount_out_a_raw": str(out_a), "amount_out_b_raw": str(out_b),
                "proceeds": str(D(out_b)/scale), "premium": str(D(premium)/scale), "premium_bps": str(premium_bps),
                "cost": str(cost), "gas_units": gas_units, "gas_gwei": str(D(gas_price)/D(10)**9),
                "builder_payment": str(c.builder_payment), "eth_usd": str(eth_usd), "token_usd": str(token_usd),
                "cost_source": "simulated gas or configured conservative gas budget; next-block fee forecast",
                "token_decimals": decimals, "data_a": data_a.hex(), "data_b": data_b.hex(),
                "gas_price_wei": gas_price, "priority_fee_wei": tip,
                "simulation_ok": False, "simulation_status": "SIMULATION_NOT_REQUESTED"}

    async def quote_leg(self, side, token_in, token_out, amount, block):
        c=self.cfg
        mode=getattr(c, f'mode_{side}', 'v3' if side=='a' else 'v2')
        path=[Web3.to_checksum_address(token_in),Web3.to_checksum_address(token_out)]
        if mode=='v3':
            data=bytes.fromhex(token_in[2:])+getattr(c,f'fee_{side}').to_bytes(3,'big')+bytes.fromhex(token_out[2:])
            result=await self.contract(getattr(c,f'quoter_{side}'),QUOTER).functions.quoteExactInput(data,amount).call(block_identifier=block)
            return result[0],data
        result=await self.contract(getattr(c,f'router_{side}'),ROUTER).functions.getAmountsOut(amount,path).call(block_identifier=block)
        return result[-1],self.w3.codec.encode(['address[]'],[path])

    async def marginal_rate(self, side, token_in, token_out, block):
        """Return raw output/input rate, fee factor, and reproducible pool state."""
        c = self.cfg
        mode = getattr(c, f'mode_{side}')
        fee = getattr(c, f'fee_{side}') if mode == 'v3' else 3000
        venue = getattr(c, f'quoter_{side}' if mode == 'v3' else f'router_{side}')
        if mode == 'v2' and venue.lower() != '0xd9e1ce17f2641f24ae83637ab66a2cca9c378b9f':
            raise ValueError('Unsupported V2 fee schedule')
        if not hasattr(self, '_spot_pools'):
            self._spot_pools = {}
        key = (venue, token_in, token_out, fee)
        if key not in self._spot_pools:
            factory = await self.contract(venue, [abi('factory', [], ['address'])]).functions.factory().call(block_identifier=block)
            inputs = [('a','address'),('b','address')]
            if mode == 'v3':
                inputs.append(('fee','uint24'))
            method = 'getPool' if mode == 'v3' else 'getPair'
            args = [Web3.to_checksum_address(token_in), Web3.to_checksum_address(token_out)]
            if mode == 'v3':
                args.append(fee)
            pool = await getattr(self.contract(factory, [abi(method, inputs, ['address'])]).functions, method)(*args).call(block_identifier=block)
            token0 = await self.contract(pool, [abi('token0', [], ['address'])]).functions.token0().call(block_identifier=block)
            self._spot_pools[key] = (pool, token0)
        pool, token0 = self._spot_pools[key]
        if mode == 'v3':
            types = ['uint160','int24','uint16','uint16','uint16','uint8','bool']
            sqrt_price = (await self.contract(pool, [abi('slot0', [], types)]).functions.slot0().call(block_identifier=block))[0]
            rate = (D(sqrt_price) / D(2)**96)**2
            state = {'sqrt_price_x96': str(sqrt_price)}
        else:
            a, b, _ = await self.contract(pool, [abi('getReserves', [], ['uint112','uint112','uint32'])]).functions.getReserves().call(block_identifier=block)
            if min(a, b) <= 0:
                raise ValueError('Empty spot pool')
            rate = D(b) / D(a)
            state = {'reserve0': str(a), 'reserve1': str(b)}
        if rate <= 0:
            raise ValueError('Invalid spot rate')
        if token_in.lower() != token0.lower():
            rate = 1 / rate
        return rate, 1 - D(fee)/1000000, {'pool': pool, 'token0': token0, 'fee_ppm': fee, **state}
