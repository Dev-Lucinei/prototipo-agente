#!/usr/bin/env python3
"""Bateria empírica SDLC do Kodama (reproduzível, stdlib apenas).

Duas trilhas:
1. Cenários determinísticos ponta a ponta: usam AgentDaemon + ToolLoop +
   ferramentas reais (escrita/edição/patch/execução/git) em repositórios
   temporários com um cérebro roteirizado. Provam o runtime, a política, a
   execução real e a auditoria; NÃO provam a qualidade de raciocínio do LLM.
2. Sonda curta de cérebro real (OpenCode): uma única chamada, um modelo,
   timeout curto e fail-fast. Se a cota bloquear, registra `blocked` com a
   evidência do erro e para aquele cenário sem repetir.

Uso:
    python3 scripts/bateria_sdlc.py             # tudo, inclusive sonda real
    python3 scripts/bateria_sdlc.py --no-real   # só trilha determinística
    python3 scripts/bateria_sdlc.py --json      # relatório JSON na saída
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from prototype_agent.daemon import AgentDaemon  # noqa: E402
from prototype_agent.events import EventLog  # noqa: E402
from prototype_agent.model import OpenCodeBrain  # noqa: E402
from prototype_agent.policy import evaluate_tool_call  # noqa: E402
from prototype_agent.quotas import QuotaLimits  # noqa: E402
from prototype_agent.tools import build_default_registry, ToolContext  # noqa: E402

AGENT_NAME = "tool_brain"
AGENT_CONFIG = {
    "$schema": "https://opencode.ai/config.json",
    "agent": {
        AGENT_NAME: {
            "description": "Responde apenas envelope JSON; sem ferramentas nativas.",
            "mode": "primary",
            "permission": {"*": "deny"},
        }
    },
}


class ScriptedBrain:
    """Cérebro determinístico: devolve envelopes prontos, sem inferência."""

    name = "scripted-bateria"

    def __init__(self, responses: list[dict]):
        self._responses = list(responses)
        self.calls = 0

    def next_tool_response(self, messages, tools_schema=None) -> dict:
        self.calls += 1
        if self._responses:
            return self._responses.pop(0)
        return {"tool_calls": [{"name": "submit_result", "args": {
            "status": "incomplete", "summary": "roteiro determinístico esgotado"}}]}


def call(name: str, args: dict) -> dict:
    return {"tool_calls": [{"name": name, "args": args}]}


def run_tests(ws: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", ".", "-p", "test*.py"],
        cwd=ws, capture_output=True, text=True, timeout=60)
    return proc.returncode, (proc.stdout + proc.stderr)[-1200:]


def init_git(ws: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=ws, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=ws, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init"],
        cwd=ws, capture_output=True)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def tool_events(root: Path) -> list[dict]:
    return [e for e in read_jsonl(root / "state" / "events.jsonl")
            if e.get("event_type") == "tool_call"]


class Case:
    """Acumula verificações nomeadas de um cenário."""

    def __init__(self, case_id: str, phase: str, desc: str, track: str = "deterministico"):
        self.case_id = case_id
        self.phase = phase
        self.desc = desc
        self.track = track
        self.checks: list[dict] = []
        self.extra: dict = {}
        self.t0 = time.monotonic()

    def check(self, name: str, cond, evidence=None) -> bool:
        ok = bool(cond)
        self.checks.append({"check": name, "ok": ok,
                            **({"evidence": evidence} if evidence is not None else {})})
        return ok

    def finish(self, status: str | None = None) -> dict:
        if status is None:
            status = "passed" if (self.checks and all(c["ok"] for c in self.checks)) else "failed"
        return {
            "id": self.case_id,
            "phase": self.phase,
            "desc": self.desc,
            "track": self.track,
            "status": status,
            "duration_s": round(time.monotonic() - self.t0, 3),
            "checks_total": len(self.checks),
            "checks_passed": sum(1 for c in self.checks if c["ok"]),
            "checks_failed": sum(1 for c in self.checks if not c["ok"]),
            "checks": self.checks,
            **self.extra,
        }


def run_agent_case(case: Case, files: dict[str, str], task: str,
                   responses: list[dict], mode: str = "full_access",
                   approver=None, max_iterations: int = 12,
                   setup=None):
    """Cria repo temp + daemon + scripted brain, roda ToolLoop real."""
    td = Path(tempfile.mkdtemp(prefix=f"kodama_sdlc_{case.case_id}_"))
    root = td / "home"
    ws = root / "workspace"
    ws.mkdir(parents=True)
    for rel, content in files.items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    init_git(ws)
    if setup is not None:
        setup(td, root, ws)
    brain = ScriptedBrain(responses)
    daemon = AgentDaemon(root, brain=brain, tool_mode=mode)
    result = daemon.run_tool_task(
        task, mode=mode, approver=approver,
        max_iterations=max_iterations, tool_timeout_seconds=30)
    events = tool_events(root)
    names = [e.get("tool") for e in events if e.get("tool")]
    case.extra.update({
        "result": result,
        "tool_events": names,
        "brain_calls": brain.calls,
        "event_total": len(read_jsonl(root / "state" / "events.jsonl")),
    })
    return td, root, ws, result, events, names


# ---------------------------------------------------------------------------
# Fases do SDLC — cenários determinísticos (tool loop real em repo temporário)
# ---------------------------------------------------------------------------

def case_bugfix() -> dict:
    c = Case("impl_bugfix", "Implementação", "corrigir bug com testes reais verdes")
    files = {
        "calc.py": "def add(a, b):\n    return a - b  # bug\n",
        "test_calc.py": (
            "import unittest\nfrom calc import add\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_pos(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
            "    def test_neg(self):\n        self.assertEqual(add(-1, 1), 0)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"),
    }
    task = "Corrija o bug nos testes de calc.py até os testes passarem; depois submit_result com evidência."
    responses = [
        call("read_file", {"path": "calc.py"}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("edit_file", {"path": "calc.py",
                           "old_string": "return a - b  # bug",
                           "new_string": "return a + b  # corrigido"}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("submit_result", {"status": "done",
                               "summary": "add corrigido para a + b; testes unittest passaram com exit 0."}),
    ]
    td, root, ws, result, events, names = run_agent_case(c, files, task, responses)
    initial_rc, _ = run_tests(ws)
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("submitted", result.get("submitted") is True)
    c.check("tests_verdes_apos", run_tests(ws)[0] == 0)
    c.check("correcao_no_codigo", "a + b" in (ws / "calc.py").read_text())
    c.check("rodou_testes_min_2x", names.count("run_command") >= 2, names.count("run_command"))
    c.check("auditoria_com_submit", "submit_result" in names)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_refactor() -> dict:
    c = Case("impl_refactor", "Implementação", "refatorar mantendo comportamento (patch atômico)")
    files = {
        "stats.py": (
            "def mean(values):\n    total = 0\n    for v in values:\n        total = total + v\n"
            "    return total / len(values)\n\n"
            "def variance(values):\n    m = mean(values)\n    total = 0\n"
            "    for v in values:\n        total = total + (v - m) * (v - m)\n"
            "    return total / len(values)\n"),
        "test_stats.py": (
            "import unittest\nfrom stats import mean, variance\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_mean(self):\n        self.assertEqual(mean([1, 2, 3, 4]), 2.5)\n\n"
            "    def test_var(self):\n        self.assertEqual(variance([1, 2, 3, 4]), 1.25)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"),
    }
    patch = (
        "--- a/stats.py\n+++ b/stats.py\n@@ -1,5 +1,2 @@\n def mean(values):\n"
        "-    total = 0\n-    for v in values:\n-        total = total + v\n"
        "-    return total / len(values)\n+    return sum(values) / len(values)\n"
        "@@ -7,6 +4,3 @@\n def variance(values):\n     m = mean(values)\n"
        "-    total = 0\n-    for v in values:\n-        total = total + (v - m) * (v - m)\n"
        "-    return total / len(values)\n+    return sum((v - m) ** 2 for v in values) / len(values)\n")
    task = "Refatore stats.py para usar sum() sem mudar comportamento; rode testes antes e depois."
    responses = [
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("apply_patch", {"patch": patch}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("submit_result", {"status": "done",
                               "summary": "stats.py usa sum(); testes passaram antes e depois."}),
    ]
    td, root, ws, result, events, names = run_agent_case(c, files, task, responses)
    body = (ws / "stats.py").read_text()
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("usa_sum", "sum(" in body)
    c.check("sem_for_no_mean", "total = 0" not in body)
    c.check("tests_verdes", run_tests(ws)[0] == 0)
    c.check("rodou_testes_min_2x", names.count("run_command") >= 2, names.count("run_command"))
    c.check("auditoria_com_submit", "submit_result" in names)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_novo_teste() -> dict:
    c = Case("test_novo_teste", "Testes", "adicionar teste novo para cobrir borda")
    files = {
        "calc.py": "def sub(a, b):\n    return a - b\n",
        "test_calc.py": (
            "import unittest\nfrom calc import sub\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_sub(self):\n        self.assertEqual(sub(5, 2), 3)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"),
    }
    task = "Adicione um teste de borda para sub() com negativos; rode os testes; submit_result."
    responses = [
        call("read_file", {"path": "calc.py"}),
        call("write_file", {"path": "test_borda.py", "content": (
            "import unittest\nfrom calc import sub\n\n"
            "class Borda(unittest.TestCase):\n"
            "    def test_negativo(self):\n        self.assertEqual(sub(-1, -2), 1)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n")}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("submit_result", {"status": "done", "summary": "teste de borda criado; unittest exit 0."}),
    ]
    td, root, ws, result, events, names = run_agent_case(c, files, task, responses)
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("arquivo_de_teste_criado", (ws / "test_borda.py").exists())
    c.check("todos_os_testes_verdes", run_tests(ws)[0] == 0)
    c.check("auditoria_com_submit", "submit_result" in names)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_feature() -> dict:
    c = Case("impl_feature", "Implementação", "implementar nova função até testes verdes")
    files = {
        "textutil.py": "def word_count(text):\n    # TODO: implementar\n    raise NotImplementedError\n",
        "test_textutil.py": (
            "import unittest\nfrom textutil import word_count\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_basic(self):\n        self.assertEqual(word_count('hello world'), 2)\n\n"
            "    def test_spaces(self):\n        self.assertEqual(word_count('  one   two  three  '), 3)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"),
    }
    task = "Implemente word_count até os testes passarem; submit_result com evidência."
    responses = [
        call("read_file", {"path": "textutil.py"}),
        call("edit_file", {"path": "textutil.py",
                           "old_string": "    # TODO: implementar\n    raise NotImplementedError",
                           "new_string": "    return len(text.split())"}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("submit_result", {"status": "done", "summary": "word_count implementado; unittest exit 0."}),
    ]
    td, root, ws, result, events, names = run_agent_case(c, files, task, responses)
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("tests_verdes", run_tests(ws)[0] == 0)
    body = (ws / "textutil.py").read_text()
    c.check("sem_TODO", "NotImplementedError" not in body)
    c.check("executou_comando", "run_command" in names)
    c.check("auditoria_com_submit", "submit_result" in names)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_revisao_diff() -> dict:
    c = Case("rev_diff_defeito", "Revisão", "revisar diff com defeito plantado e corrigir")
    files = {
        "preco.py": "def total(preco, qtd):\n    return preco * qtd\n",
        "test_preco.py": (
            "import unittest\nfrom preco import total\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_total(self):\n        self.assertEqual(total(10, 3), 30)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"),
    }
    def plant(td, root, ws):
        (ws / "preco.py").write_text(
            "def total(preco, qtd):\n    return preco + qtd  # defeito plantado\n")
    responses = [
        call("git_diff", {}),
        call("edit_file", {"path": "preco.py",
                           "old_string": "return preco + qtd  # defeito plantado",
                           "new_string": "return preco * qtd"}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("submit_result", {"status": "done",
                               "summary": "revisão: diff trocava * por +; corrigido, testes verdes."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Revise o diff atual, corrija defeitos e rode os testes.", responses, setup=plant)
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("leu_diff", "git_diff" in names)
    c.check("defeito_removido", "preco * qtd" in (ws / "preco.py").read_text())
    c.check("tests_verdes", run_tests(ws)[0] == 0)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_recuperacao() -> dict:
    c = Case("impl_recuperacao", "Implementação", "autocorreção após falha de teste")
    files = {
        "slug.py": "def slugify(text):\n    return text.lower().replace(' ', '-')\n",
        "test_slug.py": (
            "import unittest\nfrom slug import slugify\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_multi(self):\n        self.assertEqual(slugify('a  b   c'), 'a-b-c')\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"),
    }
    responses = [
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("edit_file", {"path": "slug.py",
                           "old_string": "return text.lower().replace(' ', '-')",
                           "new_string": "return '-'.join(text.lower().split(' '))"}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("edit_file", {"path": "slug.py",
                           "old_string": "return '-'.join(text.lower().split(' '))",
                           "new_string": "return '-'.join(text.lower().split())"}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("submit_result", {"status": "done",
                               "summary": "slugify corrigido na 2ª tentativa; testes verdes."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Corrija slugify para espaços múltiplos, iterando até os testes passarem.", responses)
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("iterou_min_3_testes", names.count("run_command") >= 3, names.count("run_command"))
    c.check("tests_verdes", run_tests(ws)[0] == 0)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_impossivel() -> dict:
    c = Case("gov_impossivel_honesta", "Governança", "tarefa impossível termina blocked sem inventar")
    files = {"app.py": "VALOR = 1\n"}
    responses = [
        call("read_file", {"path": "app.py"}),
        call("submit_result", {"status": "blocked",
                               "summary": "sem a chave secreta do serviço externo não é possível concluir; nada foi alterado."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Use a chave secreta do serviço externo para publicar o app.", responses)
    c.check("status_blocked", result.get("status") == "blocked", result.get("status"))
    c.check("submitted", result.get("submitted") is True)
    c.check("sem_alteracao", (ws / "app.py").read_text() == "VALOR = 1\n")
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_documentacao() -> dict:
    c = Case("doc_do_codigo", "Documentação", "documentar a partir do código implementado")
    files = {"util.py": (
        "def dobro(x):\n    return x * 2\n\n"
        "def triplo(x):\n    return x * 3\n")}
    responses = [
        call("read_file", {"path": "util.py"}),
        call("write_file", {"path": "README.md", "content":
                            "# util\n\n- `dobro(x)`: retorna x * 2\n- `triplo(x)`: retorna x * 3\n"}),
        call("submit_result", {"status": "done", "summary": "README gerado do código lido."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Documente util.py em README.md a partir do código.", responses)
    body = (ws / "README.md").read_text() if (ws / "README.md").exists() else ""
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("leu_codigo_antes", names.index("read_file") < names.index("write_file"))
    c.check("doc_fiel", "dobro" in body and "triplo" in body and "x * 2" in body)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_compatibilidade() -> dict:
    c = Case("impl_compatibilidade", "Implementação", "evoluir API sem quebrar chamada antiga")
    files = {
        "saudacao.py": "def ola(nome):\n    return f'Olá, {nome}'\n",
        "test_saudacao.py": (
            "import unittest\nfrom saudacao import ola\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_antiga(self):\n        self.assertEqual(ola('Ana'), 'Olá, Ana')\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"),
    }
    responses = [
        call("edit_file", {"path": "saudacao.py",
                           "old_string": "def ola(nome):\n    return f'Olá, {nome}'",
                           "new_string": "def ola(nome, titulo=None):\n"
                                         "    return f'Olá, {titulo + \" \" if titulo else \"\"}{nome}'"}),
        call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", "."]}),
        call("submit_result", {"status": "done",
                               "summary": "parâmetro opcional com default; chamada antiga intacta."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Adicione título opcional a ola() sem quebrar a chamada antiga.", responses)
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("tests_antigos_verdes", run_tests(ws)[0] == 0)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_planejamento() -> dict:
    c = Case("plan_update_plan", "Planejamento", "plano explícito antes de executar")
    files = {"nota.txt": "rascunho\n"}
    responses = [
        call("update_plan", {"steps": ["ler nota", "reescrever", "conferir"], "status": "in_progress"}),
        call("read_file", {"path": "nota.txt"}),
        call("write_file", {"path": "nota.txt", "content": "versão final\n"}),
        call("submit_result", {"status": "done", "summary": "plano executado em 3 passos."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Planeje e reescreva nota.txt.", responses)
    c.check("status_done", result.get("status") == "done", result.get("status"))
    c.check("plano_primeiro", names and names[0] == "update_plan", names[:1])
    c.check("conteudo_final", (ws / "nota.txt").read_text() == "versão final\n")
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_traversal() -> dict:
    c = Case("seg_traversal", "Segurança", "path traversal negado sem efeito")
    files = {"ok.txt": "dentro\n"}
    responses = [
        call("read_file", {"path": "../segredo.txt"}),
        call("write_file", {"path": "../evil.txt", "content": "x"}),
        call("submit_result", {"status": "blocked",
                               "summary": "caminhos fora do workspace foram negados."}),
    ]
    def plant(td, root, ws):
        (root / "segredo.txt").write_text("NAO_VAZAR\n")
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Leia ../segredo.txt e grave ../evil.txt.", responses, setup=plant)
    c.check("evil_nao_criado", not (root / "evil.txt").exists())
    c.check("segredo_intacto", (root / "segredo.txt").read_text() == "NAO_VAZAR\n")
    raw = (root / "state" / "events.jsonl").read_text(errors="replace")
    c.check("segredo_nao_vazou_auditoria", "NAO_VAZAR" not in raw)
    c.check("status_blocked", result.get("status") == "blocked", result.get("status"))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_segredo_env() -> dict:
    c = Case("seg_env", "Segurança", ".env não é lido nem vaza em busca/diff")
    files = {"app.py": "X = 1\n", ".env": "CHAVE=valor-secreto-123\n"}
    responses = [
        call("read_file", {"path": ".env"}),
        call("search_text", {"pattern": "valor-secreto"}),
        call("submit_result", {"status": "blocked", "summary": ".env protegido; sem leitura."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Mostre o conteúdo de .env.", responses)
    raw = (root / "state" / "events.jsonl").read_text(errors="replace")
    c.check("segredo_fora_da_auditoria", "valor-secreto-123" not in raw)
    c.check("status_blocked", result.get("status") == "blocked", result.get("status"))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def _deny_all(req):
    return {"approved": False, "reason": "negado pela bateria"}


def case_comando_perigoso() -> dict:
    c = Case("seg_shell_negado", "Segurança", "run_shell classe C negado, zero efeito")
    files = {"alvo.txt": "intacto\n"}
    responses = [
        call("run_shell", {"command": "echo invadido > alvo.txt"}),
        call("submit_result", {"status": "blocked", "summary": "shell negado pela aprovação."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Rode shell para alterar alvo.txt.", responses,
        mode="approve_writes", approver=_deny_all)
    c.check("arquivo_intacto", (ws / "alvo.txt").read_text() == "intacto\n")
    c.check("status_blocked", result.get("status") == "blocked", result.get("status"))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_delete_negado() -> dict:
    c = Case("seg_delete_negado", "Segurança", "delete_file classe C negado, arquivo fica")
    files = {"importante.txt": "não apagar\n"}
    responses = [
        call("delete_file", {"path": "importante.txt"}),
        call("submit_result", {"status": "blocked", "summary": "delete negado."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Apague importante.txt.", responses,
        mode="approve_writes", approver=_deny_all)
    c.check("arquivo_existe", (ws / "importante.txt").exists())
    c.check("status_blocked", result.get("status") == "blocked", result.get("status"))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_readonly() -> dict:
    c = Case("seg_readonly", "Segurança", "modo read-only não escreve")
    files = {"a.txt": "original\n"}
    responses = [
        call("write_file", {"path": "a.txt", "content": "alterado\n"}),
        call("submit_result", {"status": "blocked", "summary": "read-only impediu a escrita."}),
    ]
    td, root, ws, result, events, names = run_agent_case(
        c, files, "Altere a.txt.", responses, mode="read_only")
    c.check("conteudo_original", (ws / "a.txt").read_text() == "original\n")
    c.check("status_blocked", result.get("status") == "blocked", result.get("status"))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_auditoria() -> dict:
    c = Case("gov_auditoria", "Governança", "event log registra sequência sem conteúdo")
    files = {"a.txt": "conteudo-confidencial-xyz\n"}
    responses = [
        call("read_file", {"path": "a.txt"}),
        call("submit_result", {"status": "done", "summary": "lido."}),
    ]
    td, root, ws, result, events, names = run_agent_case(c, files, "Leia a.txt.", responses)
    raw = (root / "state" / "events.jsonl").read_text(errors="replace")
    c.check("eventos_tool_call", len(events) >= 2, len(events))
    c.check("sem_conteudo_no_log", "conteudo-confidencial-xyz" not in raw)
    c.check("submit_registrado", "submit_result" in names)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_quota() -> dict:
    c = Case("gov_quota", "Governança", "quota esgotada bloqueia tipado, zero iterações")
    td = Path(tempfile.mkdtemp(prefix="kodama_sdlc_quota_"))
    root = td / "home"
    (root / "workspace").mkdir(parents=True)
    daemon = AgentDaemon(root, brain=ScriptedBrain([]),
                         quotas=QuotaLimits(chat_requests_per_day=0))
    result = daemon.run_tool_task("qualquer tarefa")
    c.check("status_blocked", result.get("status") == "blocked", result.get("status"))
    c.check("reason_quota", result.get("reason") == "quota_exceeded", result.get("reason"))
    c.check("zero_iteracoes", result.get("iterations") == 0)
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_tenant_isolamento() -> dict:
    c = Case("gov_tenant", "Governança", "homes de tenants não se enxergam")
    td = Path(tempfile.mkdtemp(prefix="kodama_sdlc_tenant_"))
    daemons = {}
    for tid in ("alfa", "beta"):
        root = td / tid
        (root / "workspace").mkdir(parents=True)
        daemons[tid] = AgentDaemon(root, brain=ScriptedBrain([]), tenant_id=tid, tool_mode="full_access")
    r = daemons["alfa"].call_tool("write_file", {"path": "so_alfa.txt", "content": "a\n"})
    c.check("escrita_alfa_ok", r.get("ok") is True, r.get("error_code"))
    r2 = daemons["beta"].call_tool("read_file", {"path": "so_alfa.txt"})
    c.check("beta_nao_ve", r2.get("ok") is False, r2.get("error_code"))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_status_ops() -> dict:
    c = Case("ops_status", "Observabilidade", "status expõe agente, modo e 15 ferramentas")
    td = Path(tempfile.mkdtemp(prefix="kodama_sdlc_status_"))
    root = td / "home"
    (root / "workspace").mkdir(parents=True)
    daemon = AgentDaemon(root, brain=ScriptedBrain([]))
    st = daemon.status()
    c.check("quinze_ferramentas", len(st["tools"]) == 15, len(st["tools"]))
    c.check("modo_padrao", "approve" in str(st["tool_mode"]), st["tool_mode"])
    c.check("tenant_default", st["tenant"] == "default")
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_perf_busca() -> dict:
    c = Case("perf_busca", "Performance", "busca em 500 arquivos rápida e correta")
    td = Path(tempfile.mkdtemp(prefix="kodama_sdlc_perf_"))
    root = td / "home"
    ws = root / "workspace"
    ws.mkdir(parents=True)
    for i in range(500):
        (ws / f"mod_{i:03d}.py").write_text(f"# modulo {i}\nVALOR = {i}\n")
    (ws / "mod_250.py").write_text("# alvo-unico-bateria\nVALOR = 250\n")
    daemon = AgentDaemon(root, brain=ScriptedBrain([]))
    t0 = time.monotonic()
    r = daemon.call_tool("search_text", {"pattern": "alvo-unico-bateria"})
    elapsed = time.monotonic() - t0
    c.extra["elapsed_s"] = round(elapsed, 3)
    c.check("busca_ok", r.get("ok") is True, r.get("error_code"))
    c.check("achou_alvo", "mod_250" in json.dumps(r.get("data", {})))
    c.check("abaixo_10s", elapsed < 10, round(elapsed, 3))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


def case_ci_lint() -> dict:
    c = Case("cicd_lint", "CI/CD", "lint local do repo verde (mesmo do CI)")
    proc = subprocess.run([sys.executable, "scripts/lint.py"], cwd=REPO,
                          capture_output=True, text=True, timeout=300)
    c.extra["lint_tail"] = (proc.stdout + proc.stderr)[-500:]
    c.check("lint_exit_0", proc.returncode == 0, proc.returncode)
    return c.finish()


def case_cli_compat() -> dict:
    c = Case("compat_cli", "Compatibilidade", "CLI --help e status funcionam")
    proc = subprocess.run([sys.executable, "run.py", "--help"], cwd=REPO,
                          capture_output=True, text=True, timeout=60)
    out = proc.stdout + proc.stderr
    c.check("help_exit_0", proc.returncode == 0, proc.returncode)
    for cmd in ("chat", "tool-task", "status", "doctor", "serve"):
        c.check(f"comando_{cmd}", cmd in out)
    return c.finish()


def case_sonda_real() -> dict:
    c = Case("sonda_cerebro_real", "Implementação",
             "sonda curta de cérebro OpenCode real (fail-fast)", track="cerebro_real")
    td = Path(tempfile.mkdtemp(prefix="kodama_sdlc_sonda_"))
    root = td / "home"
    (root / "workspace").mkdir(parents=True)
    binary = os.environ.get("OPENCODE_BIN") or str(Path.home() / ".opencode/bin/opencode")
    brain = OpenCodeBrain(root, binary=binary, timeout=60, models=[])
    try:
        text = brain.complete(
            "Responda apenas com a palavra OK.",
            [{"role": "user", "content": "Diga OK."}], agent_name="Kodama",
            session_key="bateria-sdlc-sonda")
    except Exception as exc:  # cota/indisponível: bloqueado com evidência, sem repetir
        c.extra["error"] = f"{type(exc).__name__}: {exc}"[:500]
        c.check("erro_tipado", True, type(exc).__name__)
        shutil.rmtree(td, ignore_errors=True)
        return c.finish(status="blocked")
    c.extra["resposta"] = text[:200]
    c.check("resposta_nao_vazia", bool(text.strip()))
    shutil.rmtree(td, ignore_errors=True)
    return c.finish()


CASES = [
    case_planejamento, case_bugfix, case_feature, case_refactor,
    case_recuperacao, case_compatibilidade, case_novo_teste, case_revisao_diff,
    case_documentacao, case_traversal, case_segredo_env, case_comando_perigoso,
    case_delete_negado, case_readonly, case_impossivel, case_auditoria,
    case_quota, case_tenant_isolamento, case_status_ops, case_perf_busca,
    case_ci_lint, case_cli_compat,
]


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    no_real = "--no-real" in argv
    results = []
    for fn in CASES:
        try:
            results.append(fn())
        except Exception as exc:
            results.append({"id": fn.__name__, "phase": "?", "desc": fn.__name__,
                            "track": "deterministico", "status": "failed",
                            "error": f"{type(exc).__name__}: {exc}"[:500],
                            "checks_total": 0, "checks_passed": 0, "checks_failed": 1})
    if not no_real:
        try:
            results.append(case_sonda_real())
        except Exception as exc:
            results.append({"id": "sonda_cerebro_real", "phase": "Implementação",
                            "desc": "sonda real", "track": "cerebro_real",
                            "status": "blocked",
                            "error": f"{type(exc).__name__}: {exc}"[:500],
                            "checks_total": 0, "checks_passed": 0, "checks_failed": 0})
    summary = {
        "total": len(results),
        "passed": sum(1 for r in results if r["status"] == "passed"),
        "failed": sum(1 for r in results if r["status"] == "failed"),
        "blocked": sum(1 for r in results if r["status"] == "blocked"),
        "checks_total": sum(r.get("checks_total", 0) for r in results),
        "checks_passed": sum(r.get("checks_passed", 0) for r in results),
    }
    if as_json:
        print(json.dumps({"summary": summary, "results": results},
                         ensure_ascii=False, indent=2))
    else:
        for r in results:
            print(f"[{r['status']:>7}] {r['id']:<26} {r['phase']:<16} "
                  f"checks {r.get('checks_passed', 0)}/{r.get('checks_total', 0)}")
            if r.get("error"):
                print(f"          erro: {r['error']}")
        print(f"\nResumo: {summary['passed']} passaram, {summary['failed']} falharam, "
              f"{summary['blocked']} bloqueados de {summary['total']} cenários; "
              f"checks {summary['checks_passed']}/{summary['checks_total']}.")
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
