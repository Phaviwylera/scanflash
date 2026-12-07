"""Exact decimal policy, causal risk history, and bounded recovery decisions."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING

D = Decimal


@dataclass(frozen=True)
class Policy:
    minimum_profit: Decimal = D("100")
    maximum_risk: Decimal = D("100")
    minimum_observations: int = 30
    quantile: Decimal = D("0.95")
    max_age_seconds: int = 30


class RiskEstimator:
    def estimate(self, snapshots, policy):
        losses = []
        for previous, current in zip(snapshots, snapshots[1:]):
            # Never label a gap or a fork as a one-block deterioration.
            if (current["block"] == previous["block"] + 1
                    and current["parent_hash"] == previous["hash"]):
                losses.append(max(D(0), D(previous["proceeds"]) - D(current["proceeds"])))
        if not losses:
            return None, 0
        ordered = sorted(losses)
        index = int((D(len(ordered)) * policy.quantile).to_integral_value(rounding=ROUND_CEILING)) - 1
        return ordered[max(index, 0)], len(losses)


class PolicyEngine:
    def evaluate(self, snapshot, history, policy, now, paused=False):
        # History excludes this observation: no look-ahead calibration.
        risk, samples = RiskEstimator().estimate(history, policy)
        net = D(snapshot["proceeds"]) - D(snapshot["loan"]) - D(snapshot["premium"]) - D(snapshot["cost"])
        dpi = None if risk is None else net / (policy.minimum_profit + risk)
        reason, status = "Below risk-adjusted profit target", "NO_GO"
        if paused:
            reason, status = "Operator paused collection", "PAUSED"
        elif now - snapshot["timestamp"] > policy.max_age_seconds:
            reason, status = "Quote or block is stale", "STALE"
        elif samples < policy.minimum_observations:
            reason, status = "Collecting consecutive-block risk observations", "WARMING_UP"
        elif dpi is not None and dpi <= 1:
            reason, status = "Below risk-adjusted profit target", "NO_GO"
        elif risk > policy.maximum_risk:
            reason, status = "Adverse-loss reserve exceeds limit", "HIGH_RISK"
        elif dpi is not None and dpi > 1:
            if snapshot.get("simulation_ok"):
                reason, status = "DPI and exact-call simulation passed; observation only", "GO"
            else:
                reason, status = "DPI passes; exact executor simulation not verified", "SIMULATION_REQUIRED"
        return {"status": status, "reason": reason, "dpi": None if dpi is None else str(dpi),
                "net_profit": str(net), "risk_reserve": None if risk is None else str(risk),
                "samples": samples, "minimum_profit": str(policy.minimum_profit),
                "maximum_risk": str(policy.maximum_risk), "profit_percent": str(net / D(snapshot["loan"]) * 100),
                "calibration": "POC empirical quantile; not production validated", "execution_enabled": False}


class RecoveryController:
    def plan(self, status, loan, available_sizes=None):
        if status == "HIGH_RISK":
            sizes=[loan * ratio for ratio in (D("0.75"),D("0.50"))] if available_sizes is None else sorted({v for v in available_sizes if v<loan},reverse=True)
            return [{"action":"EVALUATE_SIZE","loan":str(value)} for value in sizes[:2]]
        return []


def calculate_friction_cost(loan, proceeds, rates, fee_factors, premium, gas):
    """Decompose one round trip in units of the loan asset."""
    spot = loan * rates[0] * rates[1]
    fee_adjusted = spot * fee_factors[0] * fee_factors[1]
    spread = spot - loan
    swap_fees = spot - fee_adjusted
    impact = fee_adjusted - proceeds
    if spread <= 0:
        status = "NO_POSITIVE_SPREAD"
    elif spread / loan < D("0.000001"):  # 0.01 bp
        status = "SPREAD_TOO_SMALL"
    else:
        status = "RANKED"
    return {
        "status": status,
        "fci": str((swap_fees + impact) / spread) if status == "RANKED" else None,
        "spot_proceeds": str(spot),
        "fee_adjusted_spot_proceeds": str(fee_adjusted),
        "gross_spread": str(spread),
        "swap_fees": str(swap_fees),
        "price_impact": str(impact),
        "quoted_net": str(proceeds - loan - premium - gas),
        "loan_premium": str(premium),
        "gas": str(gas),
    }
