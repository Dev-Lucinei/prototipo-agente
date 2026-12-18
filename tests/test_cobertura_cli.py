"""Cobertura dos subcomandos e caminhos de erro da CLI."""
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.cli import main
from prototype_agent.quotas import QuotaExceeded


class FakeDaemon:
    def __init__(self, *args, **kwargs):
        self.init_args = args
        self.init_kwargs = kwargs
        self.chat_error = None
        self.chat_reply = "resposta do daemon"
        self.status_value = {"agent": "Kodama", "brain": "mock"}
        self.cleanup_value = {"dry_run": True, "removed": []}
        self.tool_task_value = {"status": "done", "summary": "ok"}

    def chat(self, message, session_id="default"):
        if self.chat_error is not None:
            raise self.chat_error
        return self.chat_reply

    def status(self):
        return self.status_value

    def cleanup_sessions(self, **kwargs):
        self.cleanup_kwargs = kwargs
        return self.cleanup_value

    def run_tool_task(self, message, **kwargs):
        self.tool_task_kwargs = {"message": message, **kwargs}
        return self.tool_task_value


class HashKeyCliTests(unittest.TestCase):
    def test_hash_key_reads_stdin_and_prints_sha256(self):
        from prototype_agent.tenants import sha256_text
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("minha-chave\n")):
            with redirect_stdout(out):
                rc = main(["hash-key"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), sha256_text("minha-chave"))

    def test_hash_key_empty_returns_error_code(self):
        err = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("\n")):
            with redirect_stderr(err):
                rc = main(["hash-key"])
        self.assertEqual(rc, 2)
        self.assertIn("chave vazia", err.getvalue())

    def test_hash_key_tty_uses_getpass(self):
        from prototype_agent.tenants import sha256_text
        fake_stdin = mock.MagicMock()
        fake_stdin.isatty.return_value = True
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", fake_stdin):
            with mock.patch("prototype_agent.cli.getpass.getpass", return_value="secreta"):
                with redirect_stdout(out):
                    rc = main(["hash-key"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), sha256_text("secreta"))


class TenantsCliTests(unittest.TestCase):
    def test_tenants_requires_file(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {}, clear=True):
                with redirect_stderr(err):
                    rc = main(["--home", tmp, "tenants"])
        self.assertEqual(rc, 2)
        self.assertIn("defina --tenants-file", err.getvalue())

    def test_tenants_reports_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "tenants.json"
            bad.write_text("{nao-json", encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                rc = main(["--home", tmp, "tenants", "--tenants-file", str(bad)])
        self.assertEqual(rc, 2)
        self.assertIn("erro de configuração", err.getvalue())

    def test_tenants_lists_without_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "tenants.json"
            cfg.write_text(json.dumps({"tenants": {
                "alpha": {"api_key_env": "CLI_KEY", "brain": {"type": "mock"}}
            }}), encoding="utf-8")
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"CLI_KEY": "valor-secreto-123"}):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "tenants", "--tenants-file", str(cfg)])
        self.assertEqual(rc, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["tenants"][0]["tenant"], "alpha")
        self.assertNotIn("valor-secreto-123", out.getvalue())


class ServeCliTests(unittest.TestCase):
    def _write_cfg(self, tmp: str) -> Path:
        cfg = Path(tmp) / "tenants.json"
        cfg.write_text(json.dumps({"tenants": {
            "alpha": {"api_key_env": "CLI_KEY", "brain": {"type": "mock"}}
        }}), encoding="utf-8")
        return cfg

    def test_serve_with_tenants_uses_mock_brain_factory(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._write_cfg(tmp)
            with mock.patch.dict(os.environ, {"CLI_KEY": "segredo"}):
                with mock.patch("prototype_agent.cli.serve") as serve_mock:
                    rc = main(["--home", tmp, "--brain", "mock",
                               "serve", "--tenants-file", str(cfg), "--allow-non-loopback"])
        self.assertEqual(rc, 0)
        serve_mock.assert_called_once()
        kwargs = serve_mock.call_args.kwargs
        self.assertIsNone(kwargs["daemon"])
        self.assertTrue(kwargs["allow_non_loopback"])
        self.assertIsNotNone(kwargs["tenant_manager"])

    def test_serve_tenant_config_error_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "tenants.json"
            bad.write_text("{nao-json", encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                rc = main(["--home", tmp, "serve", "--tenants-file", str(bad)])
        self.assertEqual(rc, 2)
        self.assertIn("erro de configuração", err.getvalue())

    def test_serve_with_tenants_security_error_returns_2(self):
        from prototype_agent.daemon import SecurityError
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._write_cfg(tmp)
            err = io.StringIO()
            with mock.patch.dict(os.environ, {"CLI_KEY": "segredo"}):
                with mock.patch("prototype_agent.cli.serve", side_effect=SecurityError("bind negado")):
                    with redirect_stderr(err):
                        rc = main(["--home", tmp, "serve", "--tenants-file", str(cfg)])
        self.assertEqual(rc, 2)
        self.assertIn("erro de segurança", err.getvalue())

    def test_serve_single_daemon_security_error_and_success(self):
        from prototype_agent.daemon import SecurityError
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with mock.patch("prototype_agent.cli.serve", side_effect=SecurityError("negado")):
                with redirect_stderr(err):
                    rc = main(["--home", tmp, "--brain", "mock", "serve"])
            self.assertEqual(rc, 2)
            self.assertIn("erro de segurança", err.getvalue())

            out = io.StringIO()
            with mock.patch("prototype_agent.cli.serve") as serve_mock:
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "--brain", "mock", "serve"])
            self.assertEqual(rc, 0)
            self.assertIsNotNone(serve_mock.call_args.args[0])


class OtherSubcommandsCliTests(unittest.TestCase):
    def test_background_with_template_and_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / "template"
            template.mkdir()
            (template / "IDENTITY.md").write_text("- **Nome:** Kodama\n", encoding="utf-8")
            home = Path(tmp) / "home"
            with mock.patch.dict(os.environ, {"KODAMA_TEMPLATE_HOME": str(template)}):
                with mock.patch("prototype_agent.cli.background") as bg_mock:
                    rc = main(["--home", str(home), "--brain", "mock",
                               "background", "--interval", "5"])
            self.assertEqual(rc, 0)
            bg_mock.assert_called_once()
            self.assertEqual((home / "IDENTITY.md").exists(), True)

    def test_chat_success_and_quota_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "--brain", "mock", "chat", "oi", "--session", "s1"])
            self.assertEqual(rc, 0)
            self.assertIn("resposta do daemon", out.getvalue())

            err = io.StringIO()

            def make_error_daemon(*args, **kwargs):
                d = FakeDaemon(*args, **kwargs)
                d.chat_error = QuotaExceeded("t", "chat_requests_per_day", 1, 1, "day")
                return d

            with mock.patch("prototype_agent.cli.AgentDaemon", side_effect=make_error_daemon):
                with redirect_stderr(err):
                    rc = main(["--home", tmp, "--brain", "mock", "chat", "oi"])
            self.assertEqual(rc, 2)
            self.assertIn("erro de cota", err.getvalue())

    def test_status_doctor_and_cleanup_output_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "--brain", "mock", "status"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["agent"], "Kodama")

            out = io.StringIO()
            with mock.patch("prototype_agent.cli.doctor", return_value={"ready": True}):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "doctor"])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["ready"])

            out = io.StringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "--brain", "mock", "cleanup",
                               "--max-age-days", "3", "--max-count", "2", "--apply",
                               "--session", "ativa"])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["dry_run"])

    def test_tool_task_passes_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            created = []

            def make(*args, **kwargs):
                d = FakeDaemon(*args, **kwargs)
                created.append(d)
                return d

            with mock.patch("prototype_agent.cli.AgentDaemon", side_effect=make):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "--brain", "mock", "--tool-mode", "full-access",
                               "tool-task", "faca algo", "--max-iterations", "3",
                               "--tool-timeout", "7"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["status"], "done")
            kwargs = created[0].tool_task_kwargs
            self.assertEqual(kwargs["mode"], "full_access")
            self.assertEqual(kwargs["max_iterations"], 3)
            self.assertEqual(kwargs["tool_timeout_seconds"], 7)

    def test_module_entrypoint_raises_systemexit(self):
        from prototype_agent.tenants import sha256_text
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["kodama", "hash-key"]):
            with mock.patch.object(sys, "stdin", io.StringIO("chave-cli\n")):
                with redirect_stdout(out):
                    with self.assertRaises(SystemExit) as ctx:
                        runpy.run_module("prototype_agent.cli", run_name="__main__")
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), sha256_text("chave-cli"))


if __name__ == "__main__":
    unittest.main()
