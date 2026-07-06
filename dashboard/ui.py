"""Dashboard for EURC/USDC Aerodrome Slipstream LP strategy."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

try:
    import streamlit as st
except ModuleNotFoundError:
    class _NullColumn:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    class _NullStreamlit:
        def title(self, *_args, **_kwargs):
            return None

        def subheader(self, *_args, **_kwargs):
            return None

        def columns(self, count: int):
            return tuple(_NullColumn() for _ in range(count))

        def metric(self, *_args, **_kwargs):
            return None

        def caption(self, *_args, **_kwargs):
            return None

    st = _NullStreamlit()

def _templates() -> dict[str, Any]:
    from almanak.framework.dashboard.templates import (
        get_aerodrome_config,
        prepare_lp_session_state,
        render_lp_dashboard,
    )

    return {
        "get_aerodrome_config": get_aerodrome_config,
        "prepare_lp_session_state": prepare_lp_session_state,
        "render_lp_dashboard": render_lp_dashboard,
    }


def _as_decimal(value: Any, default: str = "0") -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _format_percent(value: Any, precision: int = 2) -> str:
    pct = _as_decimal(value) * Decimal("100")
    return f"{pct:.{precision}f}%"


def _format_bps(value: Any) -> str:
    return f"{_as_decimal(value):.0f} bps"


def _token_address(strategy_config: dict[str, Any], symbol: str) -> str:
    for item in strategy_config.get("token_funding", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("symbol", "")).upper() == symbol.upper():
            return str(item.get("address", "n/a"))
    return "n/a"


def _pool_tokens(strategy_config: dict[str, Any]) -> tuple[str, str]:
    base = str(strategy_config.get("base_token", "")).strip()
    quote = str(strategy_config.get("quote_token", "")).strip()
    if base and quote:
        return base, quote

    pool_parts = [part.strip() for part in str(strategy_config.get("pool", "EURC/USDC/10")).split("/") if part.strip()]
    if len(pool_parts) >= 2:
        return pool_parts[0], pool_parts[1]

    return "EURC", "USDC"


def _build_lp_config(strategy_config: dict[str, Any]):
    token0, token1 = _pool_tokens(strategy_config)
    template_funcs = _templates()
    return template_funcs["get_aerodrome_config"](
        token0=token0,
        token1=token1,
        pool_type=str(strategy_config.get("pool_type", "stable")),
        chain=str(strategy_config.get("chain", "base")),
        timeframe=str(strategy_config.get("timeframe", "1h")),
    )


def _render_strategy_controls(strategy_config: dict[str, Any]) -> None:
    token0, token1 = _pool_tokens(strategy_config)

    st.subheader("Strategy controls")

    allocation_col, risk_col, exits_col = st.columns(3)
    with allocation_col:
        st.metric("Portfolio allocation", _format_percent(strategy_config.get("portfolio_pct", "0.07")))
        st.metric("Max exposure", _format_percent(strategy_config.get("max_exposure_pct", "0.10")))
        st.metric("Deploy buffer", _format_percent(strategy_config.get("deploy_buffer_pct", "0.95")))
        st.metric("Max position", f"${_as_decimal(strategy_config.get('max_position_usd', 10000)):,}")
        st.metric("Min position", f"${_as_decimal(strategy_config.get('min_position_usd', 100)):,}")

    with risk_col:
        st.metric("Range width", _format_percent(strategy_config.get("range_width_pct", "0.006")))
        st.metric("Off-peg gate", _format_bps(strategy_config.get("max_slippage_bps", "25")))
        st.metric("Stop loss", _format_percent(strategy_config.get("stop_loss_pct", "-0.05")))

    with exits_col:
        take_profit = str(strategy_config.get("take_profit_pcts", "0.10,0.20"))
        formatted_targets = ", ".join(_format_percent(level.strip()) for level in take_profit.split(",") if level.strip())
        st.metric("Take-profit targets", formatted_targets or "n/a")
        st.metric("Time horizon", f"{_as_decimal(strategy_config.get('time_horizon_hours', '720')):.0f}h")
        st.metric("Force action", str(strategy_config.get("force_action", "") or "none"))

    st.caption(
        " • ".join(
            [
                f"Chain: {strategy_config.get('chain', 'base')}",
                f"Protocol: {strategy_config.get('protocol', 'aerodrome_slipstream')}",
                f"Pool: {strategy_config.get('pool', 'EURC/USDC/10')}",
                f"Pool address: {strategy_config.get('pool_address', 'n/a')}",
                f"{token0}: {_token_address(strategy_config, token0)}",
                f"{token1}: {_token_address(strategy_config, token1)}",
            ]
        )
    )


def render_custom_dashboard(
    deployment_id: str,
    strategy_config: dict[str, Any],
    api_client: Any,
    session_state: dict[str, Any],
) -> None:
    st.title("EURC-USDC Slipstream LP Strategy")

    _render_strategy_controls(strategy_config)

    config = _build_lp_config(strategy_config)

    template_funcs = _templates()

    try:
        session_state = template_funcs["prepare_lp_session_state"](
            api_client,
            session_state=session_state,
            config=config,
            deployment_id=deployment_id,
        )
    except Exception:
        session_state = session_state or {}

    template_funcs["render_lp_dashboard"](
        deployment_id,
        strategy_config,
        session_state,
        config,
        api_client=api_client,
    )
