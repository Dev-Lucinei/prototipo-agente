import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.model import BrainUnavailable, OpenCodeBrain
from prototype_agent.tenants import (BYOK_PROVIDER_ENV, TenantConfigError,
                                     TenantManager, TenantUnavailable)
from tests.mt_helpers import seed_template

SECRET = "sk-byok-segredo-super-confidencial-987654"
ENV = {
    "KEY_A": "chave-byok-alpha-000",
    "KEY_B": "chave-byok-beta-111",
    "BYOK_ALPHA": SECRET,
}

OK_SCRIPT = """#!/usr/bin/env python3
import json, os, sys
key = os.environ.get("OPENAI_API_KEY")
if key == %r:
    print(json.dumps({"type": "text", "part": {"type": "text", "text": "resposta-byok-ok"}}))
else:
    sys.stderr.write("chave errada ou ausente\\n")
    sys.exit(3)
""" % SECRET

FAIL_SCRIPT = """#!/usr/bin/env python3
import os, sys
key = os.environ.get("OPENAI_API_KEY", "")
sys.stderr.write("falha de provedor com credencial " + key + "\\n")
sys.exit(1)
"""


def write_script(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


class ByokConfigTests(unittest.TestCase):
    def _config(self, base: Path, byok: dict, env: dict | None = None) -> Path:
        cfg = base / "tenants.json"
        tenant = {"api_key_env": "KEY_A", "brain": {"type": "opencode"}, "byok": byok}
        cfg.write_text(json.dumps({"tenants": {"alpha": tenant}}), encoding="utf-8")
        return cfg

    def test_rejects_literal_secret_unknown_provider_missing_env_and_bad_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cases = [
                ({"provider": "openai", "api_key_env": "BYOK_ALPHA", "api_key": SECRET}, ENV),
                ({"provider": "provedor-desconhecido", "api_key_env": "BYOK_ALPHA"}, ENV),
                ({"provider": "openai", "api_key_env": "NAO_EXISTE"}, ENV),
                ({"provider": "openai", "api_key_env": "BYOK_ALPHA",
                  "model": "modelo com espaco;rm"}, ENV),
                ({"provider": "openai", "api_key_env": "BYOK_ALPHA",
                  "extra": "x"}, ENV),
                ("texto", ENV),
            ]
            for byok, env in cases:
                cfg = self._config(base, byok, env)
                with self.assertRaises(TenantConfigError, msg=repr(byok)) as cm:
                    TenantManager.from_file(base, cfg, environ=env)
                self.assertNotIn(SECRET, str(cm.exception))

    def test_valid_byok_metadata_is_safe_and_secret_not_exposed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = self._config(base, {"provider": "openai", "api_key_env": "BYOK_ALPHA",
                                      "model": "gpt-exemplo"}, ENV)
            tm = TenantManager.from_file(base, cfg, environ=ENV,
                                         template_home=seed_template(base / "template"))
            described = json.dumps(tm.describe_tenants(), ensure_ascii=False)
            self.assertIn("openai", described)
            self.assertIn("gpt-exemplo", described)
            self.assertNotIn(SECRET, described)
            self.assertNotIn(SECRET, repr(tm.tenants["alpha"].byok))
            self.assertNotIn("api_key", tm.tenants["alpha"].byok.__dict__)
            self.assertEqual(BYOK_PROVIDER_ENV["openai"], "OPENAI_API_KEY")

    def test_missing_secret_at_runtime_fails_closed_without_leaking(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = self._config(base, {"provider": "openai", "api_key_env": "BYOK_ALPHA"}, ENV)
            tm = TenantManager.from_file(base, cfg, environ=ENV,
                                         template_home=seed_template(base / "template"))
            tm.environ.pop("BYOK_ALPHA")
            with self.assertRaises(TenantUnavailable) as cm:
                tm.get_daemon("alpha")
            self.assertNotIn(SECRET, str(cm.exception))


class ByokBrainTests(unittest.TestCase):
    def test_byok_secret_injected_only_into_subprocess_and_never_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            binary = write_script(base / "fake-opencode", OK_SCRIPT)
            template = seed_template(base / "template")
            cfg = base / "tenants.json"
            cfg.write_text(json.dumps({"tenants": {
                "alpha": {
                    "api_key_env": "KEY_A",
                    "brain": {"type": "opencode", "binary": str(binary)},
                    "byok": {"provider": "openai", "api_key_env": "BYOK_ALPHA",
                             "model": "gpt-exemplo"},
                },
            }}), encoding="utf-8")
            tm = TenantManager.from_file(base, cfg, environ=ENV, template_home=template)
            daemon = tm.get_daemon("alpha")
            self.assertIsInstance(daemon.brain, OpenCodeBrain)
            reply = daemon.brain.complete("ctx", [{"role": "user", "content": "oi"}], "Tamakoshi")
            self.assertEqual(reply, "resposta-byok-ok")
            self.assertIn("OPENAI_API_KEY", daemon.brain._env_overrides)
            self.assertEqual(daemon.brain._env_overrides["OPENAI_API_KEY"], SECRET)
            # segredo não está em status, describe_tenants, logs ou arquivos da casa/tenant
            self.assertNotIn(SECRET, json.dumps(daemon.status(), ensure_ascii=False))
            self.assertNotIn(SECRET, json.dumps(tm.describe_tenants(), ensure_ascii=False))
            self.assertNotIn(SECRET, json.dumps(daemon.event_log.iter_events(), ensure_ascii=False))
            for path in base.rglob("*"):
                if path.is_file() and path.name not in ("fake-opencode", "tenants.json"):
                    text = path.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn(SECRET, text, str(path))
            # config do tenant não contém segredo literal
            self.assertNotIn(SECRET, cfg.read_text(encoding="utf-8"))

    def test_provider_failure_redacts_secret_from_exception_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            binary = write_script(base / "fake-opencode-fail", FAIL_SCRIPT)
            template = seed_template(base / "template")
            cfg = base / "tenants.json"
            cfg.write_text(json.dumps({"tenants": {
                "alpha": {
                    "api_key_env": "KEY_A",
                    "brain": {"type": "opencode", "binary": str(binary)},
                    "byok": {"provider": "openai", "api_key_env": "BYOK_ALPHA"},
                },
            }}), encoding="utf-8")
            tm = TenantManager.from_file(base, cfg, environ=ENV, template_home=template)
            daemon = tm.get_daemon("alpha")
            with self.assertRaises(BrainUnavailable) as cm:
                daemon.brain.complete("ctx", [{"role": "user", "content": "oi"}], "Tamakoshi")
            message = str(cm.exception)
            self.assertIn("[REDACTED]", message)
            self.assertNotIn(SECRET, message)
            log_path = daemon.brain.log_path
            self.assertTrue(log_path.is_file())
            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("[REDACTED]", log_text)
            self.assertNotIn(SECRET, log_text)
            events_text = json.dumps(daemon.event_log.iter_events(), ensure_ascii=False)
            self.assertNotIn(SECRET, events_text)
            for path in base.rglob("*"):
                if path.is_file() and path.name not in ("fake-opencode-fail", "tenants.json"):
                    text = path.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn(SECRET, text, str(path))


class CostEstimateTests(unittest.TestCase):
    def test_estimate_script_marks_estimate_and_uses_operator_prices_only(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "estimate_cost.py"),
             "--tokens-in", "120000", "--tokens-out", "30000",
             "--price-in", "2", "--price-out", "8", "--currency", "USD"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        body = json.loads(proc.stdout)
        self.assertTrue(body["estimate"])
        self.assertIn("não é preço oficial", body["note"])
        self.assertAlmostEqual(body["cost_in"], 0.24)
        self.assertAlmostEqual(body["cost_out"], 0.24)
        self.assertAlmostEqual(body["total"], 0.48)
        self.assertEqual(body["currency"], "USD")
        proc_bad = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "estimate_cost.py"),
             "--tokens-in", "-1", "--tokens-out", "0",
             "--price-in", "1", "--price-out", "1"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(proc_bad.returncode, 2)

    def test_costs_doc_marks_estimates_and_does_not_embed_provider_prices(self):
        text = (ROOT / "docs" / "CUSTOS.md").read_text(encoding="utf-8")
        self.assertIn("estimativa", text.lower())
        self.assertIn("não embute preços de provedor", text)
        self.assertIn("scripts/estimate_cost.py", text)
        self.assertIn("BYOK", text)
        self.assertIn("tokens_measured", text)


if __name__ == "__main__":
    unittest.main()
