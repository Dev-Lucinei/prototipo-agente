"""Fase 2 — compatibilidade real com OpenCode v2.5.1 instalado.

Requisitos rastreados ao README e à evidência do binário instalado:
- binário encontrado em ~/.opencode/bin/opencode quando não está no PATH;
- servidor existente via --server (flag real da v2.5.1), não --attach;
- eventos de erro do OpenCode viram erro claro do cérebro;
- comando doctor reporta binário, versão, modelos free e autenticação.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.model import (
    BrainUnavailable, OpenCodeBrain, doctor, resolve_opencode_binary)


FAKE_OPENCODE = """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("opencode v2.5.1")
elif args == ["models"]:
    print("opencode/iceman-free")
    print("opencode/deepseek-v4.1-flash-free")
    print("outro/modelo-pago")
elif args == ["auth", "list"]:
    print("No authenticated integrations")
elif args and args[0] == "run":
    print(json.dumps({"type": "error", "sessionID": "ses_erro",
                      "error": {"message": "sem autenticação"}}))
else:
    print("desconhecido", file=sys.stderr)
    raise SystemExit(2)
"""


def make_fake(directory: Path) -> Path:
    fake = directory / "opencode"
    fake.write_text(FAKE_OPENCODE, encoding="utf-8")
    fake.chmod(0o755)
    return fake


class Phase2Tests(unittest.TestCase):
    def test_binary_fallback_to_home_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            binary = home / ".opencode" / "bin" / "opencode"
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\n", encoding="utf-8")
            with mock.patch.dict("os.environ", {}, clear=True), \
                    mock.patch("prototype_agent.model.Path.home", return_value=home), \
                    mock.patch("prototype_agent.model.shutil.which", return_value=None):
                self.assertEqual(resolve_opencode_binary(), str(binary))

    def test_server_flag_matches_opencode_v2(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(Path(tmp), binary="opencode",
                                  attach_url="http://127.0.0.1:49374")
            command = brain.build_command("oi", None)
            self.assertIn("--server", command)
            self.assertIn("http://127.0.0.1:49374", command)
            self.assertNotIn("--attach", command)

    def test_error_event_becomes_clear_brain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake(Path(tmp))
            brain = OpenCodeBrain(Path(tmp), binary=str(fake))
            with self.assertRaisesRegex(BrainUnavailable, "sem autenticação"):
                brain.complete("ctx", [{"role": "user", "content": "oi"}], "Tamakoshi")

    def test_doctor_reports_binary_version_free_models_and_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake(Path(tmp))
            report = doctor(binary=str(fake))
            self.assertTrue(report["installed"])
            self.assertEqual(report["version"], "opencode v2.5.1")
            self.assertEqual(report["free_models"], [
                "opencode/iceman-free",
                "opencode/deepseek-v4.1-flash-free",
            ])
            self.assertFalse(report["authenticated"])
            self.assertFalse(report["ready"])


if __name__ == "__main__":
    unittest.main()
