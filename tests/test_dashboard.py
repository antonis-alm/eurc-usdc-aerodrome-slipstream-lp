from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from dashboard.ui import _build_lp_config, _pool_tokens, render_custom_dashboard


def _config() -> dict:
    return {
        "chain": "base",
        "protocol": "aerodrome_slipstream",
        "pool": "EURC/USDC/10",
        "pool_address": "0x2E63586D8e385ABA0800b061FDD0eB65d23b87E7",
        "base_token": "EURC",
        "quote_token": "USDC",
        "portfolio_pct": "0.07",
        "max_exposure_pct": "0.10",
        "max_position_usd": 10000,
        "min_position_usd": 100,
        "range_width_pct": "0.006",
        "deploy_buffer_pct": "0.95",
        "stop_loss_pct": "-0.05",
        "max_slippage_bps": "25",
        "take_profit_pcts": "0.10,0.20",
        "time_horizon_hours": "720",
        "token_funding": [
            {"symbol": "EURC", "address": "0xeurc"},
            {"symbol": "USDC", "address": "0xusdc"},
        ],
    }


def test_pool_tokens_fall_back_to_pool_string() -> None:
    token0, token1 = _pool_tokens({"pool": "DAI/USDC/10"})

    assert token0 == "DAI"
    assert token1 == "USDC"


def test_build_lp_config_uses_aerodrome_template() -> None:
    strategy_config = _config()
    mock_get_aerodrome = MagicMock(return_value=SimpleNamespace(name="config"))

    with patch(
        "dashboard.ui._templates",
        return_value={
            "get_aerodrome_config": mock_get_aerodrome,
        },
    ) as mock_templates:
        result = _build_lp_config(strategy_config)

    assert result.name == "config"
    mock_templates.assert_called_once_with()
    mock_get_aerodrome.assert_called_once_with(
        token0="EURC",
        token1="USDC",
        pool_type="stable",
        chain="base",
        timeframe="1h",
    )


def test_render_custom_dashboard_calls_lp_template_pipeline() -> None:
    strategy_config = _config()
    api_client = object()
    lp_config = SimpleNamespace(name="lp")

    mock_prepare = MagicMock(return_value={"prepared": True})
    mock_render = MagicMock()

    with (
        patch("dashboard.ui.st.title") as mock_title,
        patch("dashboard.ui._render_strategy_controls") as mock_controls,
        patch("dashboard.ui._build_lp_config", return_value=lp_config) as mock_build,
        patch(
            "dashboard.ui._templates",
            return_value={
                "prepare_lp_session_state": mock_prepare,
                "render_lp_dashboard": mock_render,
            },
        ) as mock_templates,
    ):
        render_custom_dashboard("dep-1", strategy_config, api_client, {"raw": True})

    mock_title.assert_called_once_with("EURC-USDC Slipstream LP Strategy")
    mock_controls.assert_called_once_with(strategy_config)
    mock_build.assert_called_once_with(strategy_config)
    mock_templates.assert_called_once_with()
    mock_prepare.assert_called_once_with(
        api_client,
        session_state={"raw": True},
        config=lp_config,
        deployment_id="dep-1",
    )
    mock_render.assert_called_once_with(
        "dep-1",
        strategy_config,
        {"prepared": True},
        lp_config,
        api_client=api_client,
    )
