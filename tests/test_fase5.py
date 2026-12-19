"""Fase 5 — observabilidade/auditoria do cérebro.

Próximo passo documentado no README: logs estruturados do cérebro.
Para orquestrar agentes free e só auditar, cada tentativa precisa
ficar registrada (modelo, desfecho, duração) sem vazar o conteúdo
da conversa.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.model import BrainUnavailable, OpenCodeBrain


FAKE = """#!/usr/bin/env python3
import json, sys, time
args = sys.argv[1:]
model = args[args.index("--model") + 1] if "--model" in args else ""
if model.endswith("limitado-free"):
    print(json.dumps({"type": "error", "sessionID": "ses_limite",
                      "error": {"message": "Free usage limit reached"}}))
elif model.endswith("travado-free"):
    time.sleep(3)
    print(json.dumps({"type": "text", "sessionID": "ses_travado",
                      "part": {"type": "text", "text": "tarde demais"}}))
else:
    print(json.dumps({"type": "text", "sessionID": "ses_ok",
                      "part": {"type": "text", "text": f"respondeu {model}"}}))
"""


def make_fake(directory: Path) -> Path:
    fake = directory / "opencode"
    fake.write_text(FAKE, encoding="utf-8")
    fake.chmod(0o755)
    return fake


def read_log(home: Path) -> list[dict]:
    path = home / "state" / "brain-log.jsonl"
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


class Phase5Tests(unittest.TestCase):
    def test_each_attempt_is_logged_without_conversation_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            brain = OpenCodeBrain(
                home, binary=str(make_fake(home)),
                models=["opencode/travado-free", "opencode/bom-free"], timeout=1)
            answer = brain.complete(
                "contexto-secreto",
                [{"role": "user", "content": "mensagem-secreta"}],
                "Kodama", session_key="sessao-1")
            self.assertEqual(answer, "respondeu opencode/bom-free")
            entries = read_log(home)
            self.assertEqual([e["outcome"] for e in entries],
                             ["started", "timeout", "started", "success"])
            self.assertEqual([e["model"] for e in entries],
                             ["opencode/travado-free", "opencode/travado-free",
                              "opencode/bom-free", "opencode/bom-free"])
            self.assertTrue(all(e["session_key"] == "sessao-1"
                                for e in entries))
            self.assertTrue(all(isinstance(e["duration_ms"], int)
                                and e["duration_ms"] >= 0 for e in entries))
            self.assertTrue(all(e["ts"] for e in entries))
            raw = (home / "state" / "brain-log.jsonl").read_text(
                encoding="utf-8")
            self.assertNotIn("mensagem-secreta", raw)
            self.assertNotIn("contexto-secreto", raw)

    def test_timeout_is_logged_as_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            brain = OpenCodeBrain(
                home, binary=str(make_fake(home)), timeout=1,
                models=["opencode/travado-free"])
            with self.assertRaises(BrainUnavailable):
                brain.complete("ctx", [{"role": "user", "content": "oi"}],
                               "Kodama")
            entries = read_log(home)
            self.assertEqual([e["outcome"] for e in entries],
                             ["started", "timeout"])

    def test_audit_summary_counts_attempts_by_model_and_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            brain = OpenCodeBrain(
                home, binary=str(make_fake(home)),
                models=["opencode/travado-free", "opencode/bom-free"], timeout=1)
            brain.complete("ctx", [{"role": "user", "content": "oi"}],
                           "Kodama")
            summary = brain.audit_summary()
            self.assertEqual(summary["attempts"], 2)
            self.assertEqual(summary["by_outcome"],
                             {"timeout": 1, "success": 1})
            self.assertEqual(
                summary["by_model"]["opencode/bom-free"]["success"], 1)
            self.assertEqual(
                summary["by_model"]["opencode/travado-free"]["timeout"], 1)

    def test_audit_summary_empty_without_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(Path(tmp), binary="/bin/true")
            self.assertEqual(brain.audit_summary(),
                             {"attempts": 0, "by_outcome": {},
                              "by_model": {}})


if __name__ == "__main__":
    unittest.main()
