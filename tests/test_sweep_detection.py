from datetime import datetime, timezone

from web.sweep_detection import detect_sweep


NOW = datetime(2026, 12, 5, 21, 0, tzinfo=timezone.utc)


def trade(side, price, quantity, level, *, seconds_ago=1, aggressor=True):
    stamp = NOW.replace(second=max(0, NOW.second - seconds_ago))
    return {
        "aggressor_side": side,
        "is_aggressor": aggressor,
        "price": price,
        "quantity": quantity,
        "price_level": level,
        "timestamp": stamp.isoformat(),
    }


def test_crypto_buy_sweep_requires_multiple_executed_levels():
    result = detect_sweep(
        [trade("buy", 100, 6, 100), trade("buy", 101, 6, 101)],
        market_type="crypto",
        market_id="BTC-USD",
        min_notional=1000,
        now=NOW,
    )
    assert result["ok"] is True
    assert result["detected"] is True
    alert = result["alerts"][0]
    assert alert["alert_type"] == "BUY_SWEEP"
    assert alert["levels_touched"] == 2
    assert alert["evidence"] == "executed_aggressor_trades"


def test_prediction_market_sell_sweep_is_supported():
    result = detect_sweep(
        [trade("sell", 0.62, 1000, 0.62), trade("sell", 0.60, 1000, 0.60)],
        market_type="prediction_market",
        market_id="game-yes-contract",
        min_notional=1000,
        now=NOW,
    )
    assert result["detected"] is True
    assert result["alerts"][0]["alert_type"] == "SELL_SWEEP"
    assert result["alerts"][0]["market_type"] == "prediction_market"


def test_quote_movement_or_non_aggressor_trades_do_not_create_sweep():
    result = detect_sweep(
        [trade("buy", 100, 100, 100, aggressor=False)],
        market_type="crypto",
        market_id="ETH-USD",
        min_notional=100,
        now=NOW,
    )
    assert result == {
        "ok": True,
        "detected": False,
        "reason": "insufficient_executed_flow",
    }


def test_single_price_level_is_not_a_sweep():
    result = detect_sweep(
        [trade("buy", 100, 10, 100), trade("buy", 100, 10, 100)],
        market_type="crypto",
        market_id="BTC-USD",
        min_notional=100,
        now=NOW,
    )
    assert result["detected"] is False


def test_stale_trades_are_ignored():
    result = detect_sweep(
        [
            trade("sell", 100, 10, 100, seconds_ago=20),
            trade("sell", 101, 10, 101, seconds_ago=20),
        ],
        market_type="crypto",
        market_id="BTC-USD",
        min_notional=100,
        window_seconds=10,
        now=NOW,
    )
    assert result["detected"] is False


def test_invalid_market_type_and_threshold_are_rejected():
    assert detect_sweep([], market_type="sportsbook", market_id="x", min_notional=1)["reason"] == "unsupported_market_type"
    assert detect_sweep([], market_type="crypto", market_id="x", min_notional=0)["reason"] == "invalid_threshold"
