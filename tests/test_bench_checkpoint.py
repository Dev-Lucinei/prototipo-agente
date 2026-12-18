"""Benchmark: fail-fast em cota e checkpoint/resume por cenário.

Motivo: com a cota gratuita morta, o benchmark rodava os 5 cenários
(cada um rotacionando 10 modelos) e, sem checkpoint, uma rodada que
passava A-D e morria de cota no E era refeita inteira na janela
seguinte, queimando a cota nova. Estes testes cobrem as regras puras:
detecção de erro de cota, checkpoint válido só para o mesmo HEAD e
seleção dos cenários pendentes.
"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "bench_autossuficiencia", REPO / "scripts" / "bench_autossuficiencia.py")
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


class QuotaErrorTest(unittest.TestCase):
    def test_detecta_free_limit(self):
        self.assertTrue(bench.is_quota_error(
            "BrainUnavailable: OpenCode retornou erro: Free usage limit reached."))
        self.assertTrue(bench.is_quota_error("provider.free-limit"))
        self.assertTrue(bench.is_quota_error("model is unavailable"))

    def test_erro_comum_nao_e_cota(self):
        self.assertFalse(bench.is_quota_error("AssertionError: 1 != 2"))
        self.assertFalse(bench.is_quota_error(""))
        self.assertFalse(bench.is_quota_error(None))


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.path = Path(self.td.name) / "bench_checkpoint.json"

    def tearDown(self):
        self.td.cleanup()

    def test_roundtrip_mesmo_head(self):
        data = {"head": "abc123", "rounds": {"1": {"A_bugfix": {"passed": True}}}}
        bench.save_checkpoint(self.path, data)
        self.assertEqual(bench.load_checkpoint(self.path, "abc123"), data)

    def test_head_diferente_invalida_checkpoint(self):
        bench.save_checkpoint(self.path, {"head": "abc123", "rounds": {}})
        self.assertEqual(bench.load_checkpoint(self.path, "outro999"),
                         {"head": "outro999", "rounds": {}})

    def test_arquivo_ausente_ou_corrompido(self):
        self.assertEqual(bench.load_checkpoint(self.path, "abc123")["rounds"], {})
        self.path.write_text("{quebrado", encoding="utf-8")
        self.assertEqual(bench.load_checkpoint(self.path, "abc123")["rounds"], {})

    def test_pendentes_pula_aprovados_da_rodada(self):
        checkpoint = {"head": "h", "rounds": {
            "1": {"A_bugfix": {"passed": True}, "B_feature": {"passed": False}},
            "2": {"A_bugfix": {"passed": True}},
        }}
        names = ["A_bugfix", "B_feature", "C_refactor"]
        self.assertEqual(bench.pending_scenarios(names, checkpoint, 1),
                         ["B_feature", "C_refactor"])
        self.assertEqual(bench.pending_scenarios(names, checkpoint, 2),
                         ["B_feature", "C_refactor"])
        self.assertEqual(bench.pending_scenarios(names, checkpoint, 3), names)


if __name__ == "__main__":
    unittest.main()
