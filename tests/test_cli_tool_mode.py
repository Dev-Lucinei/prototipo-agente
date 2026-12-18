"""Regressão: CLI aceita modos documentados com hífen (e underscore)."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from prototype_agent.cli import main


class CliToolModeTest(unittest.TestCase):
    def _status(self, mode: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["--home", str(home), "--brain", "mock",
                           "--tool-mode", mode, "status"])
            self.assertEqual(rc, 0)
            return json.loads(out.getvalue())

    def test_hyphen_modes_accepted(self):
        for mode in ["read-only", "approve-writes", "approve-exec", "full-access"]:
            with self.subTest(mode=mode):
                status = self._status(mode)
                self.assertEqual(status["tool_mode"], mode.replace("-", "_"))

    def test_underscore_modes_still_accepted(self):
        status = self._status("read_only")
        self.assertEqual(status["tool_mode"], "read_only")


if __name__ == "__main__":
    unittest.main()
