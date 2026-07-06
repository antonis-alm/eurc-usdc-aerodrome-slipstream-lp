"""EURC/USDC Aerodrome Slipstream LP strategy on Base."""

import logging
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any

from almanak.framework.data import MarketSnapshotError, PriceUnavailableError
from almanak.framework.data.market_snapshot import LiquidityDepthUnavailableError
from almanak.framework.intents import Intent
from almanak.framework.market import MarketSnapshot
from almanak.framework.strategies import IntentStrategy, almanak_strategy

logger = logging.getLogger(__name__)

_DATA_UNAVAILABLE_ERRORS = (
    PriceUnavailableError,
    MarketSnapshotError,
    LiquidityDepthUnavailableError,
    ValueError,
    KeyError,
)
_EXPECTED_POOL_ADDRESS = "0x2E63586D8e385ABA0800b061FDD0eB65d23b87E7"


@almanak_strategy(
    name="eurc_usdc_aerodrome_slipstream_lp",
    description="EURC/USDC stablecoin LP on Aerodrome Slipstream with risk exits",
    version="1.0.0",
    author="Almanak",
    tags=["lp", "aerodrome", "slipstream", "base", "stablecoin"],
    supported_chains=["base"],
    supported_protocols=["aerodrome_slipstream"],
    intent_types=["LP_OPEN", "LP_CLOSE", "HOLD"],
    default_chain="base",
    quote_asset="USD",
)
class EurcUsdcAerodromeSlipstreamLpStrategy(IntentStrategy):
    """Open and manage a single EURC/USDC Slipstream LP position."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        self.chain_name = str(self.get_config("chain", "base"))
        self.protocol = str(self.get_config("protocol", "aerodrome_slipstream"))
        self.pool = str(self.get_config("pool", "EURC/USDC/10"))
        self.pool_address = str(self.get_config("pool_address", _EXPECTED_POOL_ADDRESS))

        self.base_token = str(self.get_config("base_token", "EURC"))
        self.quote_token = str(self.get_config("quote_token", "USDC"))

        self.portfolio_pct = Decimal(str(self.get_config("portfolio_pct", "0.07")))
        self.max_exposure_pct = Decimal(str(self.get_config("max_exposure_pct", "0.10")))
        self.max_position_usd = Decimal(str(self.get_config("max_position_usd", "10000")))
        self.min_position_usd = Decimal(str(self.get_config("min_position_usd", "100")))
        self.min_position_pct = Decimal(str(self.get_config("min_position_pct", "0.01")))

        self.range_width_pct = Decimal(str(self.get_config("range_width_pct", "0.006")))
        self.deploy_buffer_pct = Decimal(str(self.get_config("deploy_buffer_pct", "0.95")))

        self.stop_loss_pct = Decimal(str(self.get_config("stop_loss_pct", "-0.05")))
        self.max_slippage_bps = Decimal(str(self.get_config("max_slippage_bps", "25")))
        self.take_profit_pcts = self._parse_take_profit_pcts(self.get_config("take_profit_pcts", "0.10,0.20"))
        self.time_horizon_hours = Decimal(str(self.get_config("time_horizon_hours", "720")))

        self.force_action = str(self.get_config("force_action", "")).strip().lower()
        self.force_position_id = self.get_config("force_position_id", None)

        self._position_id: str | None = None
        self._entry_price: Decimal | None = None
        self._range_lower: Decimal | None = None
        self._range_upper: Decimal | None = None
        self._opened_at: datetime | None = None
        self._next_take_profit_index: int = 0

    def _parse_take_profit_pcts(self, raw: Any) -> list[Decimal]:
        if isinstance(raw, str):
            values = [v.strip() for v in raw.split(",") if v.strip()]
        elif isinstance(raw, list):
            values = [str(v).strip() for v in raw if str(v).strip()]
        else:
            values = []
        if not values:
            return [Decimal("0.10")]
        return [Decimal(v) for v in values]

    def _max_deviation_pct(self) -> Decimal:
        return self.max_slippage_bps / Decimal("10000")

    def _validate_runtime_contract(self) -> str | None:
        if self.chain_name != "base":
            return "Strategy requires chain=base"
        if self.protocol != "aerodrome_slipstream":
            return "Strategy requires protocol=aerodrome_slipstream"
        if self.pool_address.lower() != _EXPECTED_POOL_ADDRESS.lower():
            return "Pool address mismatch from approved spec"
        return None

    def _get_pair_prices(self, market: MarketSnapshot) -> tuple[Decimal, Decimal, Decimal]:
        base_price = Decimal(str(market.price(self.base_token)))
        quote_price = Decimal(str(market.price(self.quote_token)))
        if base_price <= 0 or quote_price <= 0:
            raise PriceUnavailableError(
                f"Non-positive price {self.base_token}={base_price} {self.quote_token}={quote_price}"
            )
        pair_price = base_price / quote_price
        return base_price, quote_price, pair_price

    def _close_intent(self, position_id: str) -> Intent:
        return Intent.lp_close(
            position_id=position_id,
            pool=self.pool,
            collect_fees=True,
            protocol=self.protocol,
            chain=self.chain_name,
        )

    def _pool_tick_spacing(self) -> int:
        parts = self.pool.split("/")
        if len(parts) < 3:
            return 1
        try:
            spacing = int(parts[2])
        except ValueError:
            return 1
        return max(1, spacing)

    def _pool_tick_context(self, market: MarketSnapshot) -> tuple[int, int]:
        depth = market.liquidity_depth(self.pool_address, chain=self.chain_name)
        current_tick = int(depth.current_tick)

        tick_spacing = int(getattr(depth, "tick_spacing", 0) or 0)
        if tick_spacing <= 0:
            tick_spacing = self._pool_tick_spacing()

        return current_tick, max(1, tick_spacing)

    def _build_tick_range(self, market: MarketSnapshot) -> tuple[int, int]:
        current_tick, tick_spacing = self._pool_tick_context(market)

        half_width = self.range_width_pct / Decimal("2")
        half_ticks = int((half_width / Decimal("0.0001")).to_integral_value(rounding=ROUND_CEILING))
        half_steps = max(1, (half_ticks + tick_spacing - 1) // tick_spacing)

        center_tick = (current_tick // tick_spacing) * tick_spacing
        tick_lower = center_tick - (half_steps * tick_spacing)
        tick_upper = center_tick + ((half_steps + 1) * tick_spacing)

        if tick_upper <= current_tick:
            tick_upper = current_tick + tick_spacing
            tick_upper = ((tick_upper + tick_spacing - 1) // tick_spacing) * tick_spacing
        if tick_lower > current_tick:
            tick_lower = (current_tick // tick_spacing) * tick_spacing

        return tick_lower, tick_upper

    def _open_intent(
        self,
        market: MarketSnapshot,
        amount0: Decimal,
        amount1: Decimal,
        pair_price: Decimal,
    ) -> Intent:
        range_lower, range_upper = self._build_tick_range(market)

        self._range_lower = Decimal(str(range_lower))
        self._range_upper = Decimal(str(range_upper))
        self._entry_price = pair_price

        return Intent.lp_open(
            pool=self.pool,
            amount0=amount0,
            amount1=amount1,
            range_lower=range_lower,
            range_upper=range_upper,
            protocol=self.protocol,
            chain=self.chain_name,
        )

    def _forced_intent(self, market: MarketSnapshot) -> Intent:
        if self.force_action == "close":
            position_id = str(self.force_position_id or self._position_id or "")
            if not position_id:
                return Intent.hold(reason="force_action=close requires force_position_id or open position")
            return self._close_intent(position_id)

        if self.force_action == "open":
            try:
                base_price, quote_price, pair_price = self._get_pair_prices(market)
                amount0, amount1 = self._compute_open_amounts(market, base_price, quote_price)
            except _DATA_UNAVAILABLE_ERRORS as exc:
                return Intent.hold(reason=f"Cannot force open: {exc}")
            if amount0 <= 0 or amount1 <= 0:
                return Intent.hold(reason="force_action=open has insufficient balances")
            return self._open_intent(
                market=market,
                amount0=amount0,
                amount1=amount1,
                pair_price=pair_price,
            )

        return Intent.hold(reason=f"Unknown force_action '{self.force_action}'")

    def _compute_open_amounts(
        self,
        market: MarketSnapshot,
        base_price: Decimal,
        quote_price: Decimal,
    ) -> tuple[Decimal, Decimal]:
        base_balance = market.balance(self.base_token, price=base_price)
        quote_balance = market.balance(self.quote_token, price=quote_price)

        base_usd = Decimal(str(base_balance.balance_usd))
        quote_usd = Decimal(str(quote_balance.balance_usd))
        total_usd = base_usd + quote_usd

        target_from_portfolio = total_usd * self.portfolio_pct
        target_from_exposure = total_usd * self.max_exposure_pct
        deploy_usd = min(self.max_position_usd, target_from_portfolio, target_from_exposure)

        minimum_required = max(self.min_position_usd, total_usd * self.min_position_pct)
        if deploy_usd < minimum_required:
            return Decimal("0"), Decimal("0")

        target_leg_usd = deploy_usd / Decimal("2")

        max_amount0 = Decimal(str(base_balance.balance)) * self.deploy_buffer_pct
        max_amount1 = Decimal(str(quote_balance.balance)) * self.deploy_buffer_pct

        amount0 = min(max_amount0, target_leg_usd / base_price)
        amount1 = min(max_amount1, target_leg_usd / quote_price)
        return amount0, amount1

    def _position_return(self, pair_price: Decimal) -> Decimal:
        if self._entry_price is None or self._entry_price <= 0:
            return Decimal("0")
        return (pair_price - self._entry_price) / self._entry_price

    def _manage_open_position(self, pair_price: Decimal) -> Intent:
        if not self._position_id:
            return Intent.hold(reason="No tracked LP position")

        if abs(pair_price - Decimal("1")) > self._max_deviation_pct():
            return self._close_intent(self._position_id)

        pnl_pct = self._position_return(pair_price)
        if pnl_pct <= self.stop_loss_pct:
            return self._close_intent(self._position_id)

        if self.take_profit_pcts:
            idx = min(self._next_take_profit_index, len(self.take_profit_pcts) - 1)
            if pnl_pct >= self.take_profit_pcts[idx]:
                self._next_take_profit_index = min(idx + 1, len(self.take_profit_pcts) - 1)
                return self._close_intent(self._position_id)

        if self._opened_at is not None:
            elapsed = datetime.now(UTC) - self._opened_at
            if elapsed >= timedelta(hours=float(self.time_horizon_hours)):
                return self._close_intent(self._position_id)

        return Intent.hold(reason="Position healthy; no exit trigger")

    def decide(self, market: MarketSnapshot) -> Intent | None:
        runtime_error = self._validate_runtime_contract()
        if runtime_error:
            return Intent.hold(reason=runtime_error)

        if self.force_action:
            return self._forced_intent(market)

        try:
            base_price, quote_price, pair_price = self._get_pair_prices(market)
        except _DATA_UNAVAILABLE_ERRORS as exc:
            return Intent.hold(reason=f"Price data unavailable: {exc}")

        if self._position_id:
            return self._manage_open_position(pair_price)

        if abs(pair_price - Decimal("1")) > self._max_deviation_pct():
            return Intent.hold(reason="Pair off-peg beyond max_slippage_bps gate")

        try:
            amount0, amount1 = self._compute_open_amounts(market, base_price, quote_price)
        except _DATA_UNAVAILABLE_ERRORS as exc:
            return Intent.hold(reason=f"Balance data unavailable: {exc}")

        if amount0 <= 0 or amount1 <= 0:
            return Intent.hold(reason="Computed deploy size below minimum constraints")

        return self._open_intent(
            market=market,
            amount0=amount0,
            amount1=amount1,
            pair_price=pair_price,
        )

    def on_intent_executed(self, intent: Intent, success: bool, result: Any) -> None:
        if not success:
            return

        intent_type = getattr(getattr(intent, "intent_type", None), "value", "")
        if intent_type == "LP_OPEN":
            position_id = getattr(result, "position_id", None)
            self._position_id = str(position_id) if position_id is not None else None
            lower = getattr(intent, "range_lower", None)
            upper = getattr(intent, "range_upper", None)
            self._range_lower = Decimal(str(lower)) if lower is not None else None
            self._range_upper = Decimal(str(upper)) if upper is not None else None
            if self._entry_price is None and lower is not None and upper is not None:
                midpoint_tick = (int(lower) + int(upper)) // 2
                self._entry_price = Decimal(str(1.0001**midpoint_tick))
            self._opened_at = datetime.now(UTC)
            self._next_take_profit_index = 0

        if intent_type == "LP_CLOSE":
            self._position_id = None
            self._entry_price = None
            self._range_lower = None
            self._range_upper = None
            self._opened_at = None
            self._next_take_profit_index = 0

    def get_persistent_state(self) -> dict[str, Any]:
        return {
            "position_id": self._position_id,
            "entry_price": str(self._entry_price) if self._entry_price is not None else None,
            "range_lower": str(self._range_lower) if self._range_lower is not None else None,
            "range_upper": str(self._range_upper) if self._range_upper is not None else None,
            "opened_at": self._opened_at.isoformat() if self._opened_at is not None else None,
            "next_take_profit_index": self._next_take_profit_index,
        }

    def load_persistent_state(self, state: dict[str, Any]) -> None:
        if not state:
            return

        self._position_id = str(state["position_id"]) if state.get("position_id") else None
        self._entry_price = Decimal(state["entry_price"]) if state.get("entry_price") else None
        self._range_lower = Decimal(state["range_lower"]) if state.get("range_lower") else None
        self._range_upper = Decimal(state["range_upper"]) if state.get("range_upper") else None

        opened_at_raw = state.get("opened_at")
        if opened_at_raw:
            self._opened_at = datetime.fromisoformat(str(opened_at_raw))
        else:
            self._opened_at = None

        self._next_take_profit_index = int(state.get("next_take_profit_index", 0))

    def get_open_positions(self):
        from almanak.framework.teardown import (
            PositionInfo,
            PositionType,
            TeardownPositionSummary,
        )

        positions: list[PositionInfo] = []
        if self._position_id:
            positions.append(
                PositionInfo(
                    position_type=PositionType.LP,
                    position_id=self._position_id,
                    chain=self.chain_name,
                    protocol=self.protocol,
                    value_usd=Decimal("0"),
                    details={
                        "pool": self.pool,
                        "pool_address": self.pool_address,
                        "range_lower": str(self._range_lower) if self._range_lower is not None else None,
                        "range_upper": str(self._range_upper) if self._range_upper is not None else None,
                    },
                )
            )

        return TeardownPositionSummary(
            deployment_id=getattr(self, "deployment_id", "eurc_usdc_aerodrome_slipstream_lp"),
            timestamp=datetime.now(UTC),
            positions=positions,
        )

    def generate_teardown_intents(self, mode=None, market=None) -> list[Intent]:
        if not self._position_id:
            return []
        return [self._close_intent(self._position_id)]
