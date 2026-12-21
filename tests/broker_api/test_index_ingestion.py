import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.broker_api.instruments.index_ingestion import (  # noqa: E402
    NIFTY50_MANUAL_BASELINES,
    NIFTYBANK_MANUAL_BASELINES,
    SOURCE_LIST_NIFTY50,
    SOURCE_LIST_NIFTYBANK,
    SOURCE_LIST_NIFTY500,
    compute_baseline_ff_factor,
    compute_live_weight,
    compute_points_contribution,
    index_refresh_is_due,
    get_index_refresh_state,
    get_worker_index_snapshot,
    get_worker_index_status,
    is_tradable_constituent,
    normalize_source_list,
    parse_constituent_csv,
    _resolve_nse_instrument_map,
    _validate_constituents,
    mask_unavailable_weights,
)


class IndexIngestionHelpersTests(unittest.TestCase):
    def test_index_size_and_duplicate_identifiers_are_rejected(self):
        items = [dict(symbol=f"S{n}", isin_code=f"INE{n:09}", series="EQ", company_name=f"Share {n}") for n in range(50)]
        _validate_constituents(SOURCE_LIST_NIFTY50, items)
        for rows in (items[:-1], items + [items[0]], [*items[:-1], items[0]]):
            with self.assertRaisesRegex(ValueError, "50 unique"):
                _validate_constituents(SOURCE_LIST_NIFTY50, rows)
        self.assertEqual(_resolve_nse_instrument_map([{"symbol": "BAJAJ"}], [("BAJAJ-AUTO", 123, "NSE")]), {})

    def test_nifty500_never_needs_weight_review(self):
        rows = [dict(index_weight=10, points_contribution=3, needs_weight_review=True)]
        result = mask_unavailable_weights(rows, SOURCE_LIST_NIFTY500)[0]
        self.assertFalse(result["needs_weight_review"])
        self.assertIsNone(result["index_weight"])
        self.assertIsNone(result["points_contribution"])

    def test_undated_defaults_and_duplicate_manual_entries_are_rejected(self):
        from fastapi import HTTPException
        from backend.api.routers import ingestion

        with self.assertRaises(HTTPException) as error:
            asyncio.run(ingestion.seed_default_baseline())
        self.assertEqual(error.exception.status_code, 409)
        entry = ingestion.ManualBaselineItem(symbol="S1", weight=50)
        payload = ingestion.ManualBaselineRequest(entries=[entry, entry])
        with self.assertRaises(HTTPException) as error:
            asyncio.run(ingestion.seed_index_baseline_endpoint("Nifty50", payload))
        self.assertEqual(error.exception.status_code, 422)

    def test_nse_series_symbol_wins_over_exact_bse_symbol(self):
        resolved = _resolve_nse_instrument_map(
            [{"symbol": "SCHNEIDER", "series": "EQ"}],
            [
                ("SCHNEIDER", 136739588, "BSE"),
                ("SCHNEIDER-BE", 7996929, "NSE"),
            ],
        )

        self.assertEqual(
            resolved["SCHNEIDER"],
            {
                "tradingsymbol": "SCHNEIDER-BE",
                "instrument_token": 7996929,
                "exchange": "NSE",
            },
        )

    def test_ambiguous_nse_series_symbols_fail_closed(self):
        with self.assertRaisesRegex(RuntimeError, "Ambiguous NSE instrument mapping"):
            _resolve_nse_instrument_map(
                [{"symbol": "DEMO", "series": "EQ"}],
                [
                    ("DEMO-BE", 101, "NSE"),
                    ("DEMO-SM", 202, "NSE"),
                ],
            )

    def test_newer_nse_series_symbol_replaces_stale_exact_symbol(self):
        resolved = _resolve_nse_instrument_map(
            [{"symbol": "HEG", "series": "EQ"}],
            [
                ("HEG", 342017, "NSE", datetime(2026, 5, 8, tzinfo=timezone.utc)),
                ("HEG-BE", 1886209, "NSE", datetime(2026, 9, 5, tzinfo=timezone.utc)),
            ],
        )

        self.assertEqual(
            resolved["HEG"],
            {
                "tradingsymbol": "HEG-BE",
                "instrument_token": 1886209,
                "exchange": "NSE",
            },
        )

    def test_parse_constituent_csv_extracts_official_fields(self):
        rows = parse_constituent_csv(
            "Company Name,Industry,Symbol,Series,ISIN Code\n"
            "HDFC Bank Ltd.,Financial Services,HDFCBANK,EQ,INE040A01034\n"
            "ICICI Bank Ltd.,Financial Services,ICICIBANK,EQ,INE090A01021\n"
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["symbol"], "HDFCBANK")
        self.assertEqual(rows[0]["series"], "EQ")
        self.assertEqual(rows[1]["isin_code"], "INE090A01021")

    def test_nse_dummy_corporate_action_row_is_not_tradable(self):
        self.assertFalse(
            is_tradable_constituent(
                {
                    "symbol": "DUMMYHEG",
                    "company_name": "Dummy HEG Ltd.",
                    "isin_code": "DUM545A01024",
                }
            )
        )
        self.assertTrue(
            is_tradable_constituent(
                {
                    "symbol": "HEG",
                    "company_name": "H.E.G. Ltd.",
                    "isin_code": "INE545A01024",
                }
            )
        )

    def test_compute_baseline_ff_factor(self):
        self.assertAlmostEqual(compute_baseline_ff_factor(1245.26, 797.7), 1.5610630563, places=10)

    def test_compute_live_weight(self):
        self.assertAlmostEqual(compute_live_weight(11000.0, 1232.0), 11.2, places=4)

    def test_points_contribution_uses_index_previous_close(self):
        self.assertAlmostEqual(compute_points_contribution(24050.6, 0.18), 43.2911, places=4)

    def test_normalize_source_list_accepts_aliases(self):
        self.assertEqual(normalize_source_list("nifty50"), SOURCE_LIST_NIFTY50)
        self.assertEqual(normalize_source_list("banknifty"), SOURCE_LIST_NIFTYBANK)

    def test_default_nifty50_manual_baseline_contains_hdfcbank(self):
        self.assertEqual(NIFTY50_MANUAL_BASELINES["HDFCBANK"]["weight"], 11.52)
        self.assertEqual(NIFTY50_MANUAL_BASELINES["HDFCBANK"]["freefloat_marketcap"], 1245.26)

    def test_default_niftybank_manual_baseline_contains_hdfcbank(self):
        self.assertEqual(NIFTYBANK_MANUAL_BASELINES["HDFCBANK"]["weight"], 25.77)

    def test_nifty500_failure_is_due_even_when_nifty50_succeeded_this_month(self):
        now_month = "2026-08"
        nifty50 = {"last_success_at": datetime(2026, 8, 1, tzinfo=timezone.utc), "complete": True, "last_error": None}
        nifty500 = {"last_success_at": None, "complete": False, "last_error": "download failed"}
        self.assertFalse(index_refresh_is_due(nifty50, month_key=now_month))
        self.assertTrue(index_refresh_is_due(nifty500, month_key=now_month))

    def test_status_lookup_never_runs_runtime_schema_ddl(self):
        connection = Mock()
        expected = {"source_list": "Nifty500", "complete": False}
        with (
            patch(
                "backend.broker_api.instruments.index_ingestion.get_db_connection",
                return_value=connection,
            ),
            patch(
                "backend.broker_api.instruments.index_ingestion._load_refresh_state_row",
                return_value=expected,
            ),
        ):
            self.assertEqual(get_index_refresh_state("Nifty500"), expected)
        connection.close.assert_called_once()

    def test_nifty500_readiness_does_not_require_legacy_weight_review(self):
        base = {
            "last_success_at": datetime(2026, 8, 29, tzinfo=timezone.utc),
            "complete": True,
            "last_error": None,
            "needs_review": True,
            "pending_review_count": 500,
        }
        with patch(
            "backend.broker_api.instruments.index_ingestion.get_index_refresh_state",
            return_value=base,
        ):
            self.assertTrue(get_worker_index_status(SOURCE_LIST_NIFTY500)["complete"])
            self.assertFalse(get_worker_index_status(SOURCE_LIST_NIFTY50)["complete"])

    def test_worker_snapshot_selects_and_preserves_nullable_sector(self):
        rows = [
            {
                "exchange": "NSE",
                "tradingsymbol": "HDFCBANK",
                "instrument_token": 101,
                "company_name": "HDFC Bank Ltd.",
                "sector": "Financial Services",
                "series": "EQ",
                "source_url": "https://example.test/nifty500.csv",
                "last_refreshed_at": datetime(2026, 9, 6, tzinfo=timezone.utc),
            },
            {
                "exchange": "NSE",
                "tradingsymbol": "SECTORLESS",
                "instrument_token": 202,
                "company_name": "Sectorless Ltd.",
                "sector": None,
                "series": "EQ",
                "source_url": "https://example.test/nifty500.csv",
                "last_refreshed_at": datetime(2026, 9, 6, tzinfo=timezone.utc),
            },
        ]

        class _Cursor:
            def __init__(self):
                self.query = ""

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, query, _params):
                self.query = query

            def fetchall(self):
                return rows

        class _Connection:
            def __init__(self):
                self.cursor_instance = _Cursor()

            def cursor(self, **_kwargs):
                return self.cursor_instance

            def close(self):
                return None

        connection = _Connection()
        status = {
            "source": "nse_official_constituent_csv",
            "source_as_of": "2026-09-06T00:00:00+00:00",
            "complete": True,
            "checksum": "a" * 64,
        }
        with (
            patch(
                "backend.broker_api.instruments.index_ingestion.get_db_connection",
                return_value=connection,
            ),
            patch(
                "backend.broker_api.instruments.index_ingestion.get_worker_index_status",
                return_value=status,
            ),
        ):
            snapshot = get_worker_index_snapshot(SOURCE_LIST_NIFTY500)

        self.assertIn("sector", connection.cursor_instance.query)
        self.assertEqual(snapshot["members"][0]["sector"], "Financial Services")
        self.assertIsNone(snapshot["members"][1]["sector"])


if __name__ == "__main__":
    unittest.main()


def test_monthly_report_matches_wrapped_weight_and_rejects_bad_data():
    from datetime import date
    import pytest
    from backend.broker_api.instruments.index_monthly import parse_report

    month = date(2026, 11, 30)
    report = "Constituents of NIFTY Bank\nNovember 30, 2026\n"
    report += "  Long Company Name     7.14\n S1  Finance  55.00   5000\n"
    report += "".join(f" S{i}   Company   Finance  90.00   5000    7.14\n" for i in range(2, 15))
    day, rows = parse_report(report, "NiftyBank", month)
    assert day == month
    assert rows["S1"]["close"] == 55
    assert sum(r["weight"] for r in rows.values()) == pytest.approx(100)
    for bad in (
        report.replace("S14 ", "S12 "),
        report.replace("7.14", "8.14", 1),
        report.replace("November", "October"),
        report.replace("NIFTY Bank", "NIFTY 50"),
        report.replace(" 55.00", " 0.00"),
        report.rsplit(" S14", 1)[0],
    ):
        with pytest.raises(ValueError):
            parse_report(bad, "NiftyBank", month)
