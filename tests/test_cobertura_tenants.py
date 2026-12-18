"""Cobertura das validações fail-closed de tenants."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.tenants import (
    TenantConfigError,
    TenantManager,
    TenantUnavailable,
    _as_list,
    parse_byok_config,
    parse_tenant_config,
)


class HelperValidationTests(unittest.TestCase):
    def test_as_list_accepts_string_and_list_and_rejects_others(self):
        self.assertEqual(_as_list(None, "x"), [])
        self.assertEqual(_as_list("a", "x"), ["a"])
        self.assertEqual(_as_list(["a", "b"], "x"), ["a", "b"])
        with self.assertRaises(TenantConfigError):
            _as_list(["a", 1], "x")

    def test_resolve_hashes_rejects_bad_env_name_missing_env_and_empty(self):
        with self.assertRaisesRegex(TenantConfigError, "nome de variável inválido"):
            parse_tenant_config("t1", {"api_key_env": "1-INVALIDO"}, {})
        with self.assertRaisesRegex(TenantConfigError, "não definida"):
            parse_tenant_config("t1", {"api_key_env": "AUSENTE"}, {})
        with self.assertRaisesRegex(TenantConfigError, "defina api_key_env"):
            parse_tenant_config("t1", {}, {})

    def test_tenant_config_rejects_non_dict_unknown_fields_and_brain_shapes(self):
        with self.assertRaisesRegex(TenantConfigError, "deve ser objeto"):
            parse_tenant_config("t1", ["nao"], {})
        with self.assertRaisesRegex(TenantConfigError, "campos desconhecidos"):
            parse_tenant_config("t1", {"api_key_env": "K", "extra": 1}, {"K": "v"})
        with self.assertRaisesRegex(TenantConfigError, "brain deve ser objeto"):
            parse_tenant_config("t1", {"api_key_env": "K", "brain": 123}, {"K": "v"})
        with self.assertRaisesRegex(TenantConfigError, "brain campos desconhecidos"):
            parse_tenant_config("t1", {"api_key_env": "K", "brain": {"type": "mock", "x": 1}}, {"K": "v"})
        with self.assertRaisesRegex(TenantConfigError, "brain.type inválido"):
            parse_tenant_config("t1", {"api_key_env": "K", "brain": {"type": "outro"}}, {"K": "v"})
        with self.assertRaisesRegex(TenantConfigError, "quotas deve ser objeto"):
            parse_tenant_config("t1", {"api_key_env": "K", "quotas": ["x"]}, {"K": "v"})

    def test_brain_as_string_is_accepted(self):
        cfg = parse_tenant_config("t1", {"api_key_env": "K", "brain": "mock"}, {"K": "v"})
        self.assertEqual(cfg.brain_type, "mock")


class ByokValidationTests(unittest.TestCase):
    def test_provider_must_be_string(self):
        with self.assertRaisesRegex(TenantConfigError, "byok.provider é obrigatório"):
            parse_byok_config({"provider": 1, "api_key_env": "K"}, {"K": "x"}, "t1")

    def test_api_key_env_must_be_valid_env_name(self):
        with self.assertRaisesRegex(TenantConfigError, "nome de variável válido"):
            parse_byok_config({"provider": "openai", "api_key_env": "1-bad"}, {"K": "x"}, "t1")


class FromFileValidationTests(unittest.TestCase):
    def test_from_file_io_and_shape_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with self.assertRaisesRegex(TenantConfigError, "não foi possível ler"):
                TenantManager.from_file(base, base / "nao-existe.json", environ={})

            bad_json = base / "bad.json"
            bad_json.write_text("{nao-json", encoding="utf-8")
            with self.assertRaisesRegex(TenantConfigError, "JSON inválido"):
                TenantManager.from_file(base, bad_json, environ={})

            wrong_shape = base / "shape.json"
            wrong_shape.write_text(json.dumps({"outro": {}}), encoding="utf-8")
            with self.assertRaisesRegex(TenantConfigError, "deve ter objeto"):
                TenantManager.from_file(base, wrong_shape, environ={})

            extra = base / "extra.json"
            extra.write_text(json.dumps({"tenants": {}, "extra": 1}), encoding="utf-8")
            with self.assertRaisesRegex(TenantConfigError, "campos desconhecidos"):
                TenantManager.from_file(base, extra, environ={})

            empty = base / "empty.json"
            empty.write_text(json.dumps({"tenants": {}}), encoding="utf-8")
            with self.assertRaisesRegex(TenantConfigError, "nenhum tenant"):
                TenantManager.from_file(base, empty, environ={})

    def test_unknown_tenant_and_daemon_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path = base / "tenants.json"
            cfg_path.write_text(json.dumps({"tenants": {
                "alpha": {"api_key_env": "KEY_A", "brain": {"type": "mock"}}
            }}), encoding="utf-8")
            manager = TenantManager.from_file(base, cfg_path, environ={"KEY_A": "segredo-alpha"})
            with self.assertRaisesRegex(TenantConfigError, "desconhecido"):
                manager.tenant_root("beta")
            with self.assertRaisesRegex(TenantConfigError, "desconhecido"):
                manager.get_daemon("beta")

            # brain_factory customizado é usado
            seen = {}

            def factory(cfg, root):
                seen["tenant"] = cfg.tenant_id
                from prototype_agent.model import MockBrain
                return MockBrain()

            manager2 = TenantManager.from_file(
                base, cfg_path, brain_factory=factory, environ={"KEY_A": "segredo-alpha"})
            daemon = manager2.get_daemon("alpha")
            self.assertEqual(seen["tenant"], "alpha")
            self.assertEqual(daemon.tenant_id, "alpha")

    def test_brain_factory_error_becomes_tenant_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path = base / "tenants.json"
            cfg_path.write_text(json.dumps({"tenants": {
                "alpha": {"api_key_env": "KEY_A", "brain": {"type": "mock"}}
            }}), encoding="utf-8")

            def boom(cfg, root):
                raise RuntimeError("falhou")

            manager = TenantManager.from_file(
                base, cfg_path, brain_factory=boom, environ={"KEY_A": "segredo-alpha"})
            with self.assertRaisesRegex(TenantUnavailable, "falha ao iniciar tenant alpha"):
                manager.get_daemon("alpha")


if __name__ == "__main__":
    unittest.main()
