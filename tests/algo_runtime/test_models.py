import unittest

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.algo_runtime.models import CandleSeriesSpec, OrderIntent  # noqa: E402


class AlgoRuntimeModelTests(unittest.TestCase):
    def test_candle_series_normalizes_values(self):
        spec = CandleSeriesSpec(token="256265", timeframe=" 5Minute ", lookback=25)

        self.assertEqual(spec.token, 256265)
        self.assertEqual(spec.timeframe, "5minute")
        self.assertEqual(spec.lookback, 25)

    def test_order_intent_preserves_payload_and_dedupe_key(self):
        action = OrderIntent(intent_type="exit_positions", payload={"strategy_id": "abc"}, dedupe_key="intent-1")

        self.assertEqual(action.intent_type, "exit_positions")
        self.assertEqual(action.payload["strategy_id"], "abc")
        self.assertEqual(action.dedupe_key, "intent-1")
