"""Fase 4 — rotação de modelos free quando um atinge limite ou trava.

Evidência do ambiente: `subq-savant-1.4-free` retornou 429
(provider.free-limit, retry em ~72 min) e outros modelos free
estouraram timeout sem saída. O cérebro deve tentar o próximo
modelo configurado em vez de falhar a conversa inteira.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.model import BrainQuotaExhausted, BrainUnavailable, OpenCodeBrain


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


class Phase4Tests(unittest.TestCase):
    def test_free_limit_fails_fast_without_rotation(self):
        # Fase 1: cota é da conta; rotacionar modelo não resolve.
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(
                Path(tmp), binary=str(make_fake(Path(tmp))),
                models=["opencode/limitado-free", "opencode/bom-free"])
            with self.assertRaises(BrainQuotaExhausted):
                brain.complete(
                    "ctx", [{"role": "user", "content": "oi"}], "Kodama")

    def test_falls_back_when_first_model_times_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(
                Path(tmp), binary=str(make_fake(Path(tmp))), timeout=1,
                models=["opencode/travado-free", "opencode/bom-free"])
            answer = brain.complete(
                "ctx", [{"role": "user", "content": "oi"}], "Kodama")
            self.assertEqual(answer, "respondeu opencode/bom-free")

    def test_all_models_failing_raises_with_last_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(
                Path(tmp), binary=str(make_fake(Path(tmp))),
                models=["opencode/limitado-free"])
            with self.assertRaisesRegex(BrainUnavailable, "Free usage limit"):
                brain.complete(
                    "ctx", [{"role": "user", "content": "oi"}], "Kodama")


if __name__ == "__main__":
    unittest.main()
