"""Cobertura das bordas de UsageStore e QuotaLimits."""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.quotas import (
    QuotaConfigError,
    QuotaExceeded,
    QuotaLimits,
    _next_utc_midnight,
)
from prototype_agent.usage import UsageStore


class UsageStoreEdgeTests(unittest.TestCase):
    def test_record_io_error_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "dir.jsonl"
            directory.mkdir()
            self.assertIsNone(UsageStore(directory).record("x", a=1))

    def test_events_skips_blank_invalid_and_handles_io_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.jsonl"
            path.write_text('\n{nao-json}\n[1,2]\n{"event_type": "tool_call", "tool": "x"}\n',
                            encoding="utf-8")
            events = UsageStore(path).events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["tool"], "x")

            directory = Path(tmp) / "dir"
            directory.mkdir()
            self.assertEqual(UsageStore(directory).events(), [])

    def test_int_rejects_bool_and_report_naive_now_and_missing_total(self):
        self.assertIsNone(UsageStore._int(True))
        self.assertIsNone(UsageStore._int(-1))
        self.assertEqual(UsageStore._int(3.9), 3)

        with tempfile.TemporaryDirectory() as tmp:
            store = UsageStore(Path(tmp) / "usage.jsonl")
            store.record("tool_call", tool="t", ok=False, tokens_input=10, tokens_output=5,
                         duration_ms=7, session_id="s1")
            report = store.report(now=datetime(2026, 1, 2, 10, 0, 0))
            self.assertTrue(report["tokens_measured"])
            self.assertEqual(report["totals"]["tokens_total"], 15)
            self.assertEqual(report["totals"]["tool_errors"], 1)
            self.assertEqual(report["totals"]["sessions"], 1)
            # eventos sem ts ficam fora do dia atual
            self.assertEqual(report["today"]["tool_calls"], 0)


class QuotaEdgeTests(unittest.TestCase):
    def test_next_utc_midnight_accepts_naive(self):
        naive = datetime(2026, 1, 2, 23, 30, 0)
        reset = _next_utc_midnight(naive)
        self.assertTrue(reset.startswith("2026-01-03T00:00:00"))

    def test_from_dict_none_and_non_dict(self):
        self.assertEqual(QuotaLimits.from_dict(None).to_dict(), {})
        with self.assertRaisesRegex(QuotaConfigError, "quotas deve ser objeto"):
            QuotaLimits.from_dict(["x"])

    def test_check_unknown_kind_raises(self):
        with self.assertRaisesRegex(ValueError, "tipo de quota desconhecido"):
            QuotaLimits().check({}, "tipo_invalido")

    def test_check_day_quota_includes_reset_at(self):
        limits = QuotaLimits(tool_calls_per_day=1)
        exceeded = limits.check(
            {"totals": {"tool_calls": 1}, "today": {"tool_calls": 1}},
            "tool_call", "t1", now=datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc))
        self.assertIsInstance(exceeded, QuotaExceeded)
        self.assertEqual(exceeded.reset_at, "2026-01-03T00:00:00+00:00")
        self.assertIn("Renova em", str(exceeded))


if __name__ == "__main__":
    unittest.main()
