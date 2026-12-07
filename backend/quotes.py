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
        if (data[1] <= 0 or data[3] == 0 or data[3] > block["timestamp"]
                or block["timestamp"] - data[3] > self.cfg.feed_max_age_seconds or data[4] < data[0]):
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
        if decimals != 6:
            raise ValueError("UNEXPECTED_USDC_DECIMALS")
        scale = D(10)**decimals
        raw_amount = loan * scale
        if raw_amount != raw_amount.to_integral_value():
            raise ValueError("LOAN_PRECISION_EXCEEDS_TOKEN_DECIMALS")
        amount = int(raw_amount)
        path = bytes.fromhex(c.token_in[2:]) + c.fee_a.to_bytes(3, "big") + bytes.fromhex(c.token_out[2:])
        first = await self.contract(c.quoter_a, QUOTER).functions.quoteExactInput(path, amount).call(block_identifier=number)
        second = await self.contract(c.router_b, ROUTER).functions.getAmountsOut(
            first[0], [Web3.to_checksum_address(c.token_out), Web3.to_checksum_address(c.token_in)]).call(block_identifier=number)
        if first[0] <= 0 or second[-1] <= 0:
            raise ValueError("EMPTY_QUOTE")
        # Conservative upward rounding; actual premium remains lender-controlled.
        premium = int((D(amount) * D(premium_bps) / 10000).to_integral_value(rounding=ROUND_CEILING))
        rewards = sorted(int(row[0]) for row in fees["reward"] if row)
        tip = rewards[len(rewards)//2] if rewards else 0
        base_fee = int(fees["baseFeePerGas"][-1])  # next-block estimate
        gas_price = base_fee + tip
        gas_units = c.gas_units
        simulation_ok = False
        simulation_status = "EXECUTOR_NOT_CONFIGURED"
        args = None
        if all([c.executor, c.operator, c.adapter_a, c.adapter_b]):
            # Independent floor covers target profit and the configured gas budget.
            reserve = D(gas_units) * D(gas_price) / D(10)**18 * eth_usd / token_usd + c.builder_payment
            floor = int(((c.minimum_profit + reserve) * scale).to_integral_value(rounding=ROUND_CEILING))
            args = (Web3.to_checksum_address(c.token_in), Web3.to_checksum_address(c.token_out),
                    Web3.to_checksum_address(c.adapter_a), Web3.to_checksum_address(c.adapter_b), amount,
                    first[0] * (10000-c.slippage_bps)//10000, second[-1] * (10000-c.slippage_bps)//10000,
                    floor, block["timestamp"] + 60, path,
                    self.w3.codec.encode(["address[]"], [[Web3.to_checksum_address(c.token_out), Web3.to_checksum_address(c.token_in)]]))
            call = self.contract(c.executor, EXECUTOR).functions.executeArbitrage(args)
            try:
                await call.call({"from": Web3.to_checksum_address(c.operator)}, block_identifier=number)
                estimated = await call.estimate_gas({"from": Web3.to_checksum_address(c.operator)}, block_identifier=number)
                gas_units = max(gas_units, estimated)
                simulation_ok = True
                simulation_status = "EXACT_CALL_PASSED"
            except Exception:
                simulation_status = "EXACT_CALL_FAILED"
        after = await self.w3.eth.get_block(number)
        if after["hash"] != block["hash"]:
            raise ValueError("REORG_DURING_QUOTE")
        cost = D(gas_units) * D(gas_price) / D(10)**18 * eth_usd / token_usd + c.builder_payment
        return {"block": number, "hash": block["hash"].to_0x_hex(), "parent_hash": block["parentHash"].to_0x_hex(),
                "timestamp": block["timestamp"], "observed_at": time.time(), "loan": str(loan),
                "amount_in_raw": str(amount), "amount_out_a_raw": str(first[0]), "amount_out_b_raw": str(second[-1]),
                "proceeds": str(D(second[-1])/scale), "premium": str(D(premium)/scale), "premium_bps": str(premium_bps),
                "cost": str(cost), "gas_units": gas_units, "gas_gwei": str(D(gas_price)/D(10)**9),
                "builder_payment": str(c.builder_payment), "eth_usd": str(eth_usd), "token_usd": str(token_usd),
                "cost_source": "simulated gas or configured conservative gas budget; next-block fee forecast",
                "simulation_ok": simulation_ok, "simulation_status": simulation_status}
