from backend.cli.backfill_strategy_ideas import group_setups
from backend.api.services.strategy_ideas import setup_parameters


def test_backfill_groups_options_across_underlyings_and_isolates_ambiguity():
    def setup(sid, name, sha, structures=(), *, builder=False):
        return {
            "id": sid, "owner_id": "app:o", "name": name, "source_sha256": sha,
            "structures": structures, "builder_source": builder,
        }

    groups = group_setups([
        setup("nifty", "NIFTY straddle", "builder-new", ("short_straddle",), builder=True),
        setup("bank", "BANKNIFTY straddle", "builder-old", ("short_straddle",), builder=True),
        setup("unknown", "Unclear builder setup", "builder-old", ("short_straddle", "iron_condor"), builder=True),
        setup("code-1", "Trend Script", "same"),
        setup("code-2", "trend   script ", "same"),
        setup("code-3", "Trend script", "different"),
    ])
    by_label = {row["name"]: row for row in groups}
    assert by_label["Short Straddle"]["setup_ids"] == ["bank", "nifty"]
    assert by_label["Unclear builder setup"]["structure"] is None
    assert by_label["Unclear builder setup"]["setup_ids"] == ["unknown"]
    assert by_label["Trend Script"]["setup_ids"] == ["code-1", "code-2"]
    assert by_label["Trend script"]["setup_ids"] == ["code-3"]


def test_setup_match_distinguishes_default_exit_families():
    params = {"structure": "bull_call_spread", "underlying": "NIFTY"}
    assert setup_parameters(params) != setup_parameters({**params, "exits": {}})
