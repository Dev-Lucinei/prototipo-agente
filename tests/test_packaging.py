import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.cli import main as cli_main
from prototype_agent.core import init_home
from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.model import MockBrain


def make_home(root: Path) -> Path:
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra um.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- fato guardado\n", encoding="utf-8")
    return root


class InitHomeTests(unittest.TestCase):
    def test_init_creates_structure_and_copies_template_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            template = base / "template"
            template.mkdir()
            (template / "IDENTITY.md").write_text("Nome template", encoding="utf-8")
            (template / "AGENTS.md").write_text("Regra template", encoding="utf-8")
            (template / "config").mkdir()
            (template / "config" / "schedules.json").write_text("[]", encoding="utf-8")
            home = base / "home"
            result = init_home(home, template=template)
            self.assertTrue(result["ok"])
            self.assertIn("IDENTITY.md", result["copied"])
            self.assertEqual((home / "IDENTITY.md").read_text(encoding="utf-8"), "Nome template")
            for sub in ("memory/people", "config", "workspace", "agents", "state"):
                self.assertTrue((home / sub).is_dir(), sub)
            # não sobrescreve arquivo existente
            (home / "IDENTITY.md").write_text("meu agente", encoding="utf-8")
            init_home(home, template=template)
            self.assertEqual((home / "IDENTITY.md").read_text(encoding="utf-8"), "meu agente")

    def test_cli_init_subcommand(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "h"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["--home", str(home), "init"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertTrue((home / "workspace").is_dir())


class PackagingTests(unittest.TestCase):
    def test_health_endpoint_is_public_and_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
            server = make_server(daemon, host="127.0.0.1", port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/health",
                             timeout=5) as resp:
                    body = json.loads(resp.read().decode())
                self.assertTrue(body["ok"])
                self.assertEqual(body["service"], "tamakoshi")
            finally:
                server.shutdown()
                server.server_close()

    def test_repo_has_packaging_artifacts(self):
        self.assertTrue((ROOT / "Dockerfile").is_file())
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        for token in ("services:", "init:", "daemon:", "app:", "tamakoshi_state:"):
            self.assertIn(token, compose)
        self.assertTrue((ROOT / ".github" / "workflows" / "ci.yml").is_file())
        self.assertIn("unittest", (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("TAMAKOSHI_TENANTS_FILE", env_example)
        self.assertIn("TAMAKOSHI_ALLOW_NON_LOOPBACK", env_example)

    @unittest.skipUnless(subprocess.run(["bash", "-c", "true"]).returncode == 0, "bash ausente")
    def test_install_script_clean_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "instalacao"
            proc = subprocess.run(
                ["bash", str(ROOT / "scripts" / "install.sh"),
                 "--dir", str(target), "--source", str(ROOT)],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertIn("Instalação OK", proc.stdout)
            wrapper = target / "bin" / "tamakoshi"
            self.assertTrue(wrapper.is_file())
            run = subprocess.run([str(wrapper), "--brain", "mock", "status"],
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            status = json.loads(run.stdout)
            self.assertEqual(status["brain"], "mock")
            self.assertEqual(status["home"], str(target / "home"))
            # não copia estado/eventos do checkout
            self.assertFalse((target / "home" / "state" / "events.jsonl").exists())
            # segunda execução é idempotente
            proc2 = subprocess.run(
                ["bash", str(ROOT / "scripts" / "install.sh"),
                 "--dir", str(target), "--source", str(ROOT)],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(proc2.returncode, 0, proc2.stderr)

    def test_lint_script_passes(self):
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "lint.py")],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Lint OK", proc.stdout)

    def test_multi_tenant_demo_script_real_flow(self):
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo_multi_tenant.py")],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        out = proc.stdout
        self.assertIn("health (público): HTTP 200", out)
        self.assertIn("status sem chave: HTTP 401", out)
        self.assertIn("beta tenta aprovar aprovação de alpha: HTTP 200", out)
        self.assertIn('"reason": "not_found"', out)
        self.assertIn("beta tenta ler workspace de alpha", out)
        self.assertIn("path_escape", out)
        self.assertIn("alpha excede cota de ferramentas: HTTP 429", out)
        self.assertIn("quota_exceeded", out)
        self.assertIn("alpha chat 2 (cota diária): HTTP 429", out)
        self.assertIn("alpha auditoria verify: HTTP 200", out)
        self.assertIn('"valid": true', out)
        self.assertNotIn("demo-alpha-key-nao-usar-em-producao", out)


if __name__ == "__main__":
    unittest.main()
