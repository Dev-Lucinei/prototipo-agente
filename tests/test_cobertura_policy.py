"""Cobertura das bordas de classificação e matriz de política."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.policy import (
    ActionClass,
    PolicyGate,
    ToolMode,
    _classify_shell,
    evaluate_action,
    evaluate_tool_call,
)


class ShellClassificationTests(unittest.TestCase):
    def test_empty_and_invalid_shell_commands(self):
        empty = _classify_shell("")
        self.assertEqual(empty.action_class, ActionClass.C)
        self.assertFalse(empty.allowed)
        self.assertIn("vazio", empty.reason)

        invalid = _classify_shell("echo 'aspas abertas")
        self.assertEqual(invalid.action_class, ActionClass.C)
        self.assertFalse(invalid.allowed)
        self.assertIn("inválido", invalid.reason)

    def test_allowlisted_and_blocked_commands(self):
        allowed = _classify_shell("echo oi")
        self.assertEqual(allowed.action_class, ActionClass.B)
        self.assertTrue(allowed.allowed)

        blocked = _classify_shell("rm -rf /")
        self.assertEqual(blocked.action_class, ActionClass.C)
        self.assertTrue(blocked.requires_approval)


class EvaluateActionTests(unittest.TestCase):
    def test_delegation_approved_and_unapproved_are_class_b(self):
        for approved in (False, True):
            decision = evaluate_action("delegation", approved=approved)
            self.assertEqual(decision.action_class, ActionClass.B)
            self.assertTrue(decision.allowed)
            self.assertFalse(decision.requires_approval)

    def test_shell_class_c_approved_becomes_allowed(self):
        decision = evaluate_action("shell", command="rm -rf /", approved=True)
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.requires_approval)
        self.assertIn("aprovação explícita concedida", decision.reason)

    def test_unknown_action_denied_without_approval_and_allowed_with(self):
        denied = evaluate_action("acao_externa")
        self.assertEqual(denied.action_class, ActionClass.C)
        self.assertFalse(denied.allowed)
        self.assertTrue(denied.requires_approval)

        allowed = evaluate_action("acao_externa", approved=True)
        self.assertEqual(allowed.action_class, ActionClass.C)
        self.assertTrue(allowed.allowed)
        self.assertFalse(allowed.requires_approval)


class ToolCallPolicyTests(unittest.TestCase):
    def test_invalid_mode_type_and_value_fail_safe(self):
        for bad_mode in (123, "modo-inexistente", None):
            decision = evaluate_tool_call("x", "A", bad_mode)
            self.assertFalse(decision.allowed)
            self.assertFalse(decision.requires_approval)
            self.assertIn("fail-safe", decision.reason)

    def test_tool_class_as_action_class_enum_and_invalid_class(self):
        enum_decision = evaluate_tool_call("list_files", ActionClass.A, ToolMode.FULL_ACCESS)
        self.assertTrue(enum_decision.allowed)

        invalid = evaluate_tool_call("x", "Z", ToolMode.FULL_ACCESS)
        self.assertFalse(invalid.allowed)
        self.assertIn("classe de ferramenta inválida", invalid.reason)

    def test_sensitive_approved_allowed_and_read_only_blocks_even_approved(self):
        read_only = evaluate_tool_call("read_file", "A", ToolMode.READ_ONLY, sensitive=True, approved=True)
        self.assertFalse(read_only.allowed)

        approved = evaluate_tool_call("read_file", "A", ToolMode.FULL_ACCESS, sensitive=True, approved=True)
        self.assertTrue(approved.allowed)
        self.assertEqual(approved.action_class, ActionClass.C)
        self.assertIn("aprovação explícita concedida", approved.reason)

    def test_approve_exec_allows_write_b_and_requires_approval_for_exec_b(self):
        write = evaluate_tool_call("write_file", "B", ToolMode.APPROVE_EXEC)
        self.assertTrue(write.allowed)
        self.assertEqual(write.action_class, ActionClass.B)

        exec_denied = evaluate_tool_call("run_command", "B", ToolMode.APPROVE_EXEC)
        self.assertFalse(exec_denied.allowed)
        self.assertTrue(exec_denied.requires_approval)

        exec_ok = evaluate_tool_call("run_command", "B", ToolMode.APPROVE_EXEC, approved=True)
        self.assertTrue(exec_ok.allowed)

    def test_approve_exec_class_c_approved(self):
        decision = evaluate_tool_call("delete_file", "C", ToolMode.APPROVE_EXEC, approved=True)
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.requires_approval)

        denied = evaluate_tool_call("delete_file", "C", ToolMode.APPROVE_EXEC)
        self.assertFalse(denied.allowed)
        self.assertTrue(denied.requires_approval)

    def test_full_access_class_c_approved(self):
        decision = evaluate_tool_call("delete_file", "C", ToolMode.FULL_ACCESS, approved=True)
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.requires_approval)


class PolicyGateTests(unittest.TestCase):
    def test_gate_evaluate_tool_delegates(self):
        gate = PolicyGate()
        decision = gate.evaluate_tool("read_file", "A", mode="full-access")
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action_class, ActionClass.A)


if __name__ == "__main__":
    unittest.main()
