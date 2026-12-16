import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.core import AgentHome
from prototype_agent.daemon import AgentDaemon
from prototype_agent.executor import CommandDenied, Executor
from prototype_agent.model import MockBrain
from prototype_agent.policy import ActionClass, PolicyGate, evaluate_action


def make_home(root: Path) -> Path:
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra um.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- fato guardado\n", encoding="utf-8")
    return root


class PolicyGateTests(unittest.TestCase):
    def test_read_actions_are_class_a(self):
        for action in ("chat", "status", "memoria"):
            d = evaluate_action(action)
            self.assertEqual(d.action_class, ActionClass.A)
            self.assertTrue(d.allowed)

    def test_remember_is_class_b(self):
        d = evaluate_action("lembrar")
        self.assertEqual(d.action_class, ActionClass.B)
        self.assertTrue(d.allowed)

    def test_allowlisted_shell_is_class_b(self):
        d = evaluate_action("shell", command="echo oi")
        self.assertEqual(d.action_class, ActionClass.B)
        self.assertTrue(d.allowed)

    def test_non_allowlisted_shell_is_class_c(self):
        d = evaluate_action("shell", command="rm -rf .")
        self.assertEqual(d.action_class, ActionClass.C)
        self.assertFalse(d.allowed)
        self.assertTrue(d.requires_approval)

    def test_unknown_external_action_is_class_c(self):
        d = evaluate_action("external_send", detail="whatsapp")
        self.assertEqual(d.action_class, ActionClass.C)
        self.assertFalse(d.allowed)
        self.assertTrue(d.requires_approval)


class DaemonPolicyEnforcementTests(unittest.TestCase):
    def test_daemon_blocks_class_c_shell_and_records_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain(), allow_shell=True)
            reply = daemon.chat("/shell rm -rf .")
            self.assertIn("bloqueada", reply.lower())
            self.assertIn("aprovação", reply.lower())
            log = (Path(tmp) / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
            entries = [json.loads(l) for l in log.splitlines() if l.strip()]
            self.assertTrue(any(e["action_class"] == "C" and e["decision"] == "blocked" for e in entries))

    def test_daemon_allows_class_a_and_records_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
            reply = daemon.chat("/status")
            status = json.loads(reply)
            self.assertEqual(status["brain"], "mock")
            log = (Path(tmp) / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
            entries = [json.loads(l) for l in log.splitlines() if l.strip()]
            self.assertTrue(any(e["action"] == "status" and e["action_class"] == "A" for e in entries))

    def test_daemon_allows_allowlisted_shell_and_records_b(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain(), allow_shell=True)
            reply = daemon.chat("/shell echo pronto")
            self.assertEqual(reply, "pronto")
            log = (Path(tmp) / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
            entries = [json.loads(l) for l in log.splitlines() if l.strip()]
            self.assertTrue(any(e["action"] == "shell" and e["action_class"] == "B" and e["decision"] == "allowed" for e in entries))

    def test_class_c_requires_explicit_approval_then_allows_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain(), allow_shell=True)
            # Ação C é bloqueada e gera pending approval
            reply = daemon.chat("/shell curl http://example.com")
            self.assertIn("aprovação", reply.lower())
            # encontra o id de aprovação pendente
            pending = daemon.pending_approvals()
            self.assertEqual(len(pending), 1)
            approval_id = pending[0]["approval_id"]
            self.assertEqual(pending[0]["action_class"], "C")
            # aprovar explicitamente
            result = daemon.approve(approval_id)
            self.assertTrue(result["approved"])
            # após aprovação explícita, a política permite (executor ainda pode negar por allowlist)
            reply2 = daemon.chat("/shell curl http://example.com", approved_id=approval_id)
            self.assertNotIn("aprovação explícita", reply2.lower())
            # decisão de aprovação registrada
            log = (Path(tmp) / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
            entries = [json.loads(l) for l in log.splitlines() if l.strip()]
            self.assertTrue(any(e.get("decision") == "approved" and e.get("approval_id") == approval_id for e in entries))
            # e a tentativa aprovada também foi registrada
            self.assertTrue(any(e.get("decision") == "allowed_by_approval" and e.get("approval_id") == approval_id for e in entries))

    def test_policy_gate_records_no_sensitive_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain(), allow_shell=True)
            daemon.chat("/lembrar senha super secreta 123")
            log = (Path(tmp) / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("super secreta", log)
            self.assertNotIn("123", log)

    def test_approve_unknown_id_returns_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
            result = daemon.approve("nope")
            self.assertFalse(result["approved"])


if __name__ == "__main__":
    unittest.main()
