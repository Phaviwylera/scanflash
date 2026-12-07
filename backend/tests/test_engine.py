from decimal import Decimal as D
from backend.engine import Policy, PolicyEngine, RecoveryController, RiskEstimator
from backend.store import Store


def snapshot(block, proceeds="10300", loan="10000"):
    return {"block": block, "hash": f"h{block}", "parent_hash": f"h{block-1}",
            "timestamp": block * 12, "loan": loan, "proceeds": proceeds,
            "premium": "5", "cost": "18", "simulation_ok": True}


def test_poc_100_synthetic_transitions_reconcile_without_lookahead():
    # Deterministic synthetic replay: integration proof, NOT historical market evidence.
    policy = Policy()
    history = []
    for block in range(1, 102):
        row = snapshot(block, str(10350 - (block % 7)*5))
        result = PolicyEngine().evaluate(row, history, policy, row["timestamp"])
        if len(history) < 31:
            assert result["status"] == "WARMING_UP"
        else:
            losses = sorted(max(D(0), D(a["proceeds"])-D(b["proceeds"])) for a, b in zip(history, history[1:]))
            from decimal import ROUND_CEILING
            r = losses[int((D(len(losses))*D('.95')).to_integral_value(rounding=ROUND_CEILING))-1]
            expected = (D(row["proceeds"])-D('10000')-D('5')-D('18'))/(D('100')+r)
            assert D(result["dpi"]) == expected
            assert result["status"] == "GO"
        history.append(row)
    assert len(history)-1 == 100


def test_gaps_reorgs_and_zero_deterioration():
    rows = [snapshot(1), snapshot(3), {**snapshot(4), "parent_hash": "fork"}, snapshot(5)]
    reserve, samples = RiskEstimator().estimate(rows, Policy())
    assert reserve == 0 and samples == 1


def test_stale_and_missing_simulation_fail_closed():
    history = [snapshot(n) for n in range(1, 32)]
    row = snapshot(32, "11000")
    engine = PolicyEngine()
    assert engine.evaluate(row, history, Policy(), 99999)["status"] == "STALE"
    row["simulation_ok"] = False
    assert engine.evaluate(row, history, Policy(), row["timestamp"])["status"] == "SIMULATION_REQUIRED"
    assert engine.evaluate(row, history, Policy(), row["timestamp"], paused=True)["status"] == "PAUSED"


def test_high_risk_recovery_and_negative_profit():
    history = [snapshot(n, str(20000-n*200)) for n in range(1, 32)]
    row = snapshot(32, "11000")
    result = PolicyEngine().evaluate(row, history, Policy(), row["timestamp"])
    assert result["status"] == "HIGH_RISK"
    assert RecoveryController().plan("HIGH_RISK", D("10000")) == [
        {"action": "EVALUATE_SIZE", "loan": "7500.00"}, {"action": "EVALUATE_SIZE", "loan": "5000.00"}]
    row["proceeds"] = "9990"
    flat = [snapshot(n) for n in range(1, 32)]
    assert PolicyEngine().evaluate(row, flat, Policy(), row["timestamp"])["status"] == "NO_GO"


def test_store_isolates_size_and_persists_pause(tmp_path):
    store = Store(str(tmp_path / "test.sqlite3"))
    store.add("route:10000", snapshot(1))
    assert store.history("route:5000") == []
    store.pause(True)
    assert store.paused()
    store.rewind("route:10000", 0)
    assert store.history("route:10000") == []
    store.db.close()

def test_friction_uses_quoted_execution_and_handles_spread_edges():
    from backend.engine import calculate_friction_cost
    from decimal import Decimal as D
    args = (D(5000),D('4753.025433'))
    for rates, status in [(('1','1'),'NO_POSITIVE_SPREAD'),(('1','0.999'),'NO_POSITIVE_SPREAD'),
                          (('1','1.0000001'),'SPREAD_TOO_SMALL'),(('1','1.000433487'),'RANKED')]:
        result = calculate_friction_cost(*args, tuple(map(D,rates)),(D('.9995'),D('.997')),D('2.5'),D('.5720853732'))
        assert result['status'] == status
        assert D(result['quoted_net']).quantize(D('.01')) == D('-250.05')
        assert (result['fci'] is not None) == (status=='RANKED')
        assert D(result['swap_fees']) + D(result['price_impact']) == D(result['spot_proceeds']) - args[1]
