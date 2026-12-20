"""[s]empre permitir restrito a ferramenta+alvo (planejamento#40, opção A).

Regressão: apply_patch (classe B, sem `path`) caía no alvo genérico e o
grant de um arquivo auto-aprovava patch em qualquer outro arquivo.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain
from prototype_agent.policy import approval_target
from prototype_agent.repl import AlwaysGranular


def patch(path: str, old: str, new: str) -> str:
    return (f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n")


class ApprovalTargetTest(unittest.TestCase):
    def test_patch_alvo_sao_os_caminhos_do_diff(self):
        a = approval_target("apply_patch", {"patch": patch("a.txt", "1", "2")})
        b = approval_target("apply_patch", {"patch": patch("a.txt", "2", "3")})
        c = approval_target("apply_patch", {"patch": patch("b.txt", "1", "2")})
        self.assertEqual(a, b)          # mesmo alvo, conteúdo diferente
        self.assertNotEqual(a, c)       # alvo diferente pede aprovação
        self.assertIn("a.txt", a)

    def test_patch_sem_cabecalho_alvo_e_o_patch_exato(self):
        a = approval_target("apply_patch", {"patch": "lixo 1"})
        b = approval_target("apply_patch", {"patch": "lixo 2"})
        self.assertNotEqual(a, b)

    def test_src_e_dst_entram_no_alvo(self):
        a = approval_target("move_file", {"src": "a.txt", "dst": "b.txt"})
        b = approval_target("move_file", {"src": "a.txt", "dst": "c.txt"})
        self.assertNotEqual(a, b)

    def test_sem_alvo_explicito_hash_dos_argumentos(self):
        a = approval_target("ferramenta_x", {"url": "https://a"})
        b = approval_target("ferramenta_x", {"url": "https://b"})
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, "tool")

    def test_always_granular_patch_outro_arquivo_nao_cobre(self):
        always = AlwaysGranular()
        req_a = {"tool": "apply_patch", "action_class": "B",
                 "args": {"patch": patch("a.txt", "1", "2")}}
        req_b = {"tool": "apply_patch", "action_class": "B",
                 "args": {"patch": patch("b.txt", "1", "2")}}
        self.assertTrue(always.remember(req_a))
        self.assertTrue(always.allows(req_a))
        self.assertFalse(always.allows(req_b))


class DaemonPatchGrantTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / "home"
        (self.root / "workspace").mkdir(parents=True)
        self.ws = self.root / "workspace"
        (self.ws / "a.txt").write_text("1\n", encoding="utf-8")
        (self.ws / "b.txt").write_text("1\n", encoding="utf-8")
        self.daemon = AgentDaemon(self.root, brain=MockBrain(),
                                  tool_mode="approve_writes")

    def tearDown(self):
        self.td.cleanup()

    def test_grant_patch_a_nao_autoaprova_patch_b(self):
        res = self.daemon.call_tool(
            "apply_patch", {"patch": patch("a.txt", "1", "2")},
            session_id="s1")
        self.assertFalse(res["ok"], res)
        aid = res["details"]["approval_id"]
        self.assertTrue(
            self.daemon.approve(aid, always_allow=True)["approved"])
        ok = self.daemon.call_tool(
            "apply_patch", {"patch": patch("a.txt", "1", "2")},
            session_id="s1", approved_id=aid)
        self.assertTrue(ok["ok"], ok)
        # mesmo alvo, novo conteúdo: grant cobre
        ok2 = self.daemon.call_tool(
            "apply_patch", {"patch": patch("a.txt", "2", "3")},
            session_id="s1")
        self.assertTrue(ok2["ok"], ok2)
        # alvo diferente: pede aprovação de novo, zero efeito
        other = self.daemon.call_tool(
            "apply_patch", {"patch": patch("b.txt", "1", "2")},
            session_id="s1")
        self.assertFalse(other["ok"])
        self.assertEqual(other["error_code"], "approval_required")
        self.assertEqual((self.ws / "b.txt").read_text(encoding="utf-8"),
                         "1\n")


if __name__ == "__main__":
    unittest.main()
