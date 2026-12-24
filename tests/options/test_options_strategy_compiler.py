from tests.support.test_support import install_dependency_stubs

install_dependency_stubs(stub_kite_orders=False)

from backend.options.strategy.compiler import compile_option_strategy_preview
from backend.options.strategy.models import SelectedOptionLeg


def test_compile_short_straddle_uses_combined_premium_primary_metric():
    preview = compile_option_strategy_preview(
        underlying="NIFTY",
        template_id="short_straddle",
        strategy_type="short_straddle",
        current_spot=25000,
        legs=[
            SelectedOptionLeg(
                instrument_token=1,
                tradingsymbol="NIFTY26MAY25000CE",
                strike=25000,
                option_type="CE",
                transaction_type="SELL",
                ltp=120,
                lot_size=75,
                lots=1,
            ),
            SelectedOptionLeg(
                instrument_token=2,
                tradingsymbol="NIFTY26MAY25000PE",
                strike=25000,
                option_type="PE",
                transaction_type="SELL",
                ltp=130,
                lot_size=75,
                lots=1,
            ),
        ],
    )

    assert preview.primary_metric.value == "combined_premium"
    assert preview.inferred_family.value == "neutral-short-premium"


def test_preview_rules_use_live_premium_units_and_signs():
    import asyncio
    from datetime import datetime, timezone

    from backend.options.execution.models import OptionRunState
    from backend.options.protection.live_metrics import derive_live_option_protection_metrics
    from backend.options.protection.models import OptionProtectionConfigUpdateRequest
    from backend.options.protection.runtime import evaluate_option_protection_state
    from backend.options.strategy.models import StrategyProtectionPreferences

    now = datetime.now(timezone.utc)
    for side, structure, entry, stop, target, losing, winning in (
        ("SELL", "short_straddle", 100, 110, 80, 55, 40),
        ("BUY", "long_straddle", -100, -90, -120, 45, 60),
    ):
        legs = [
            SelectedOptionLeg(
                instrument_token=token, tradingsymbol=kind, strike=100,
                transaction_type=side, option_type=kind, ltp=50, quantity=30, lot_size=10,
            )
            for token, kind in enumerate(("CE", "PE"), 1)
        ]
        preview = compile_option_strategy_preview(
            underlying="NIFTY", template_id=structure, strategy_type=structure,
            current_spot=100,
            protection_preferences=StrategyProtectionPreferences(
                index_lower_boundary=80, index_upper_boundary=120,
                combined_premium_stoploss=10, combined_premium_target=20,
                basket_mtm_stoploss=300, basket_mtm_target=600,
            ),
            legs=legs,
        )
        assert preview.entry_combined_premium_points == entry
        assert preview.estimated_entry_cost_rupees == 3000
        assert preview.combined_premium_entry_type == ("credit" if side == "SELL" else "debit")
        config = preview.model_dump(mode="json")
        OptionProtectionConfigUpdateRequest.model_validate(
            {"rules": config["rules"], "precedence": config["precedence"]}
        )
        by_metric_role = {(rule["metric"], rule["role"]): rule for rule in config["rules"]}
        for metric, role, threshold, operator in (
            ("combined_premium", "hard_stop", stop, "gte"),
            ("combined_premium", "profit_target", target, "lte"),
            ("strategy_mtm", "hard_stop", -300, "lte"),
            ("strategy_mtm", "profit_target", 600, "gte"),
        ):
            rule = by_metric_role[metric, role]
            assert (rule["threshold"], rule["operator"]) == (threshold, operator)

        state = OptionRunState(
            strategy_run_id="test", strategy_name=structure, product="NRML",
            status="entered", metadata={"underlying": "NIFTY"}, protection=config,
            legs=[{**leg.model_dump(), "leg_id": leg.option_type} for leg in legs],
            trades=[
                {"leg_id": leg.option_type, "price": 50, "quantity": 30, "transaction_type": side}
                for leg in legs
            ],
        )

        async def spot_token(_underlying, _exchange):
            return 3

        marks = [
            (50, 100, entry, 0, None),
            (losing, 100, stop, -300, "hard_stop"),
            (winning, 100, target, 600, "profit_target"),
        ]
        if side == "SELL":
            marks.append((50, 80, entry, 0, "emergency_guard"))
        for price, spot, premium, mtm, expected in marks:
            async def tick(token):
                return {"last_price": spot if token == 3 else price, "received_at": now}

            metrics, errors = asyncio.run(derive_live_option_protection_metrics(
                state, index_token_resolver=spot_token, index_tick_loader=tick, option_tick_loader=tick, now=now,
            ))
            assert errors == {}
            assert (metrics["index_ltp"], metrics["combined_premium"], metrics["strategy_mtm"]) == (spot, premium, mtm)
            verdict = evaluate_option_protection_state(run=state, metric_snapshot=metrics)
            assert (verdict["matched_rule"] or {}).get("role") == expected
