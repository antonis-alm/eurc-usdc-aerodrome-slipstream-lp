import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

from strategy import EurcUsdcAerodromeSlipstreamLpStrategy


def _intent_type_name(intent) -> str:
    return getattr(getattr(intent, "intent_type", None), "value", "")


def _market(
    *,
    eurc_price: Decimal = Decimal("1"),
    usdc_price: Decimal = Decimal("1"),
    eurc_balance: Decimal = Decimal("5000"),
    usdc_balance: Decimal = Decimal("5000"),
    current_tick: int = 1043,
    tick_spacing: int = 10,
) -> MagicMock:
    market = MagicMock()

    def price_side_effect(token: str):
        if token == "EURC":
            return eurc_price
        if token == "USDC":
            return usdc_price
        raise ValueError(f"Unexpected token {token}")

    market.price.side_effect = price_side_effect

    def balance_side_effect(token: str, **kwargs):
        bal = MagicMock()
        if token == "EURC":
            bal.balance = eurc_balance
            bal.balance_usd = eurc_balance * eurc_price
            return bal
        if token == "USDC":
            bal.balance = usdc_balance
            bal.balance_usd = usdc_balance * usdc_price
            return bal
        raise ValueError(f"Unexpected token {token}")

    market.balance.side_effect = balance_side_effect

    depth = MagicMock()
    depth.current_tick = current_tick
    depth.tick_spacing = tick_spacing
    market.liquidity_depth.return_value = depth

    return market


def _base_config() -> dict:
    config_path = Path(__file__).parent.parent / "config.json"
    with open(config_path) as f:
        return json.load(f)


def _strategy(config_overrides: dict | None = None) -> EurcUsdcAerodromeSlipstreamLpStrategy:
    cfg = _base_config()
    if config_overrides:
        cfg.update(config_overrides)
    return EurcUsdcAerodromeSlipstreamLpStrategy(
        config=cfg,
        chain="base",
        wallet_address="0x" + "1" * 40,
    )


def test_open_uses_portfolio_sizing_cap() -> None:
    strategy = _strategy()
    market = _market(eurc_balance=Decimal("50000"), usdc_balance=Decimal("50000"))

    intent = strategy.decide(market)

    assert _intent_type_name(intent) == "LP_OPEN"
    amount0 = Decimal(str(intent.amount0))
    amount1 = Decimal(str(intent.amount1))
    assert amount0 == Decimal("3500")
    assert amount1 == Decimal("3500")
    assert int(intent.range_lower) <= 1043 < int(intent.range_upper)
    assert int(intent.range_lower) % 10 == 0
    assert int(intent.range_upper) % 10 == 0


def test_minimum_position_gate_holds() -> None:
    strategy = _strategy(
        {
            "min_position_usd": 100,
            "portfolio_pct": "0.07",
            "max_exposure_pct": "0.10",
            "max_position_usd": 10000,
        }
    )
    market = _market(eurc_balance=Decimal("5"), usdc_balance=Decimal("5"))

    intent = strategy.decide(market)

    assert _intent_type_name(intent) == "HOLD"


def test_stop_loss_triggers_close() -> None:
    strategy = _strategy()
    strategy._position_id = "123"
    strategy._entry_price = Decimal("1")
    strategy._opened_at = datetime.now(UTC)

    market = _market(eurc_price=Decimal("0.95"), usdc_price=Decimal("1"))
    intent = strategy.decide(market)

    assert _intent_type_name(intent) == "LP_CLOSE"
    assert intent.position_id == "123"


def test_take_profit_triggers_close() -> None:
    strategy = _strategy()
    strategy._position_id = "123"
    strategy._entry_price = Decimal("1")
    strategy._opened_at = datetime.now(UTC)
    strategy._next_take_profit_index = 0

    market = _market(eurc_price=Decimal("1.10"), usdc_price=Decimal("1"))
    intent = strategy.decide(market)

    assert _intent_type_name(intent) == "LP_CLOSE"


def test_time_horizon_triggers_close() -> None:
    strategy = _strategy()
    strategy._position_id = "123"
    strategy._entry_price = Decimal("1")
    strategy._opened_at = datetime.now(UTC) - timedelta(hours=721)

    market = _market(eurc_price=Decimal("1.01"), usdc_price=Decimal("1"))
    intent = strategy.decide(market)

    assert _intent_type_name(intent) == "LP_CLOSE"


def test_off_peg_gate_blocks_open() -> None:
    strategy = _strategy()

    market = _market(eurc_price=Decimal("1.01"), usdc_price=Decimal("1"))
    intent = strategy.decide(market)

    assert _intent_type_name(intent) == "HOLD"


def test_force_open_bypasses_off_peg_gate() -> None:
    strategy = _strategy({"force_action": "open"})

    market = _market(eurc_price=Decimal("1.01"), usdc_price=Decimal("1"))
    intent = strategy.decide(market)

    assert _intent_type_name(intent) == "LP_OPEN"


def test_build_tick_range_straddles_current_tick() -> None:
    strategy = _strategy()
    market = _market(current_tick=1043, tick_spacing=10)

    lower, upper = strategy._build_tick_range(market)

    assert lower <= 1043 < upper
    assert lower % 10 == 0
    assert upper % 10 == 0


def test_build_tick_range_uses_pool_tick_spacing_fallback() -> None:
    strategy = _strategy({"pool": "EURC/USDC/10"})
    market = _market(current_tick=1043, tick_spacing=0)

    lower, upper = strategy._build_tick_range(market)

    assert lower <= 1043 < upper
    assert lower % 10 == 0
    assert upper % 10 == 0


def test_force_close_uses_override_position_id() -> None:
    strategy = _strategy({"force_action": "close", "force_position_id": "777"})

    intent = strategy.decide(_market())

    assert _intent_type_name(intent) == "LP_CLOSE"
    assert intent.position_id == "777"


def test_teardown_methods_return_position_and_close_intent() -> None:
    strategy = _strategy()
    strategy._position_id = "999"

    summary = strategy.get_open_positions()
    teardown_intents = strategy.generate_teardown_intents(mode=None)

    assert len(summary.positions) == 1
    assert summary.positions[0].position_id == "999"
    assert len(teardown_intents) == 1
    assert _intent_type_name(teardown_intents[0]) == "LP_CLOSE"


def test_persistence_round_trip() -> None:
    strategy = _strategy()
    strategy._position_id = "321"
    strategy._entry_price = Decimal("1.001")
    strategy._range_lower = Decimal("0.997")
    strategy._range_upper = Decimal("1.003")
    strategy._opened_at = datetime.now(UTC)
    strategy._next_take_profit_index = 1

    state = strategy.get_persistent_state()

    fresh = _strategy()
    fresh.load_persistent_state(state)

    assert fresh._position_id == strategy._position_id
    assert fresh._entry_price == strategy._entry_price
    assert fresh._range_lower == strategy._range_lower
    assert fresh._range_upper == strategy._range_upper
    assert fresh._next_take_profit_index == strategy._next_take_profit_index


def test_on_intent_executed_tracks_position_lifecycle() -> None:
    strategy = _strategy()

    open_intent = MagicMock()
    open_intent.intent_type.value = "LP_OPEN"
    open_intent.range_lower = Decimal("0.997")
    open_intent.range_upper = Decimal("1.003")
    open_result = MagicMock()
    open_result.position_id = 12345

    strategy.on_intent_executed(open_intent, success=True, result=open_result)
    assert strategy._position_id == "12345"
    assert strategy._entry_price is not None

    close_intent = MagicMock()
    close_intent.intent_type.value = "LP_CLOSE"
    strategy.on_intent_executed(close_intent, success=True, result=MagicMock())

    assert strategy._position_id is None
    assert strategy._entry_price is None
