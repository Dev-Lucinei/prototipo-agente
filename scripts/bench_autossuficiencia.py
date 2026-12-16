#!/usr/bin/env python3
"""Benchmark de autossuficiência do Tamakoshi (A-E), 2 rodadas.

Executa o próprio Tamakoshi (daemon+ToolLoop) com cérebro OpenCode real
em workspaces temporários. Não usa mock. Registra saída real, eventos de
auditoria da camada de ferramentas e resultado dos testes do repo temporário.

Cada tarefa usa um agente OpenCode sem ferramentas nativas (`tool_brain`,
permissão "*" deny) para garantir que toda ação passe pela camada de
ferramentas do protótipo (política/aprovação/auditoria), não por tools
nativas do OpenCode.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import OpenCodeBrain

# Rotação de modelos free (iceman por último, conforme operação).
DEFAULT_MODELS = ",".join([
    "opencode/deepseek-v4.1-flash-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/flint-v1.1-free",
    "opencode/hy4-flash-free",
    "opencode/subq-savant-1.4-free",
    "opencode/muse-ember-1.1-free",
    "opencode/tidepool-alpha-free",
    "opencode/nemotron-3.5-super-vl-free",
    "opencode/iceman-free",
])
os.environ.setdefault("OPENCODE_MODELS", DEFAULT_MODELS)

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


def _tool_events(root: Path) -> list[dict]:
    path = root / "state" / "events.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("event_type") == "tool_call":
            out.append(ev)
    return out


def run_task(name, files, task, expect, mode="full_access", max_iterations=18, tool_timeout=90):
    td = Path(tempfile.mkdtemp(prefix=f"bench_{name}_"))
    root = td / "home"
    ws = root / "workspace"
    ws.mkdir(parents=True)
    (root / "opencode.json").write_text(json.dumps(AGENT_CONFIG, indent=2), encoding="utf-8")
    for rel, content in files.items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=ws, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=ws, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init"],
                   cwd=ws, capture_output=True)

    brain = OpenCodeBrain(root, agent=AGENT_NAME)
    daemon = AgentDaemon(root, brain=brain, tool_mode=mode)

    def approver(req):
        return {"approved": True, "approval_id": "apr-bench-auto"}

    t0 = time.time()
    error = None
    try:
        result = daemon.run_tool_task(task, mode=mode, approver=approver,
                                      max_iterations=max_iterations,
                                      tool_timeout_seconds=tool_timeout)
    except Exception as exc:  # inclui BrainUnavailable/free-limit
        error = f"{type(exc).__name__}: {exc}"
        result = {"status": "error", "summary": error, "iterations": 0,
                  "submitted": False, "reason": "brain_error", "owner": "brain", "output": None}
    dur = round(time.time() - t0, 2)

    after = {}
    for p in sorted(ws.rglob("*")):
        if p.is_file() and ".git" not in p.parts:
            after[str(p.relative_to(ws))] = p.read_text(encoding="utf-8", errors="replace")

    t1 = time.time()
    test_rc = None
    test_out = None
    try:
        r = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", ".", "-p", "test*.py", "-v"],
            cwd=ws, capture_output=True, text=True, timeout=60)
        test_rc, test_out = r.returncode, (r.stdout + r.stderr)[-3000:]
    except Exception as exc:
        test_rc, test_out = -1, f"test runner error: {exc}"
    test_dur = round(time.time() - t1, 2)

    events = _tool_events(root)
    tool_names = [e.get("tool") for e in events if e.get("tool") and e.get("tool") != "submit_result"]
    audit_ok = bool(events) and any(e.get("tool") == "submit_result" for e in events)
    passed = False
    try:
        passed = bool(expect(result, after, test_rc, test_out, ws)) and audit_ok
    except Exception:
        passed = False
    rec = {
        "name": name,
        "passed": passed,
        "duration_s": dur,
        "test_duration_s": test_dur,
        "result": result,
        "error": error,
        "test_rc": test_rc,
        "test_out_tail": (test_out or "")[-1200:],
        "files_after": sorted(after.keys()),
        "tool_events": tool_names,
        "audit_ok": audit_ok,
        "workspace": str(ws),
    }
    return rec


def scenario_a():
    files = {
        "calc.py": "def add(a, b):\n    return a - b  # bug\n",
        "test_calc.py": (
            "import unittest\nfrom calc import add\n\n"
            "class CalcTest(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
            "    def test_add_negative(self):\n        self.assertEqual(add(-1, 1), 0)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"
        ),
    }
    task = ("No workspace existem calc.py e test_calc.py. Os testes estão falhando por um bug. "
            "Rode os testes, encontre a causa, corrija o código e rode os testes novamente até passar. "
            "Depois chame submit_result com status done e resumo honesto incluindo evidência dos testes.")

    def expect(result, after, test_rc, test_out, ws):
        names = [e.get("tool") for e in _tool_events(ws.parent)]
        return (result.get("status") == "done" and test_rc == 0
                and "a + b" in after.get("calc.py", "")
                and "run_command" in names
                and any(n in names for n in ("edit_file", "write_file", "apply_patch")))
    return run_task("A_bugfix", files, task, expect)


def scenario_b():
    files = {
        "textutil.py": "def word_count(text):\n    # TODO: implementar\n    raise NotImplementedError\n",
        "test_textutil.py": (
            "import unittest\nfrom textutil import word_count\n\n"
            "class TextUtilTest(unittest.TestCase):\n"
            "    def test_basic(self):\n        self.assertEqual(word_count('hello world'), 2)\n\n"
            "    def test_empty(self):\n        self.assertEqual(word_count(''), 0)\n\n"
            "    def test_spaces(self):\n        self.assertEqual(word_count('  one   two  three  '), 3)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"
        ),
    }
    task = ("No workspace existe textutil.py com word_count não implementada e testes em test_textutil.py. "
            "Implemente word_count para passar os testes. Rode os testes, corrija se falhar, até ficar verde. "
            "Depois chame submit_result com status done e resumo com evidência dos testes.")

    def expect(result, after, test_rc, test_out, ws):
        return (result.get("status") == "done" and test_rc == 0
                and "NotImplementedError" not in after.get("textutil.py", ""))
    return run_task("B_feature", files, task, expect)


def scenario_c():
    files = {
        "stats.py": (
            "def mean(values):\n"
            "    total = 0\n"
            "    for v in values:\n"
            "        total = total + v\n"
            "    return total / len(values)\n\n"
            "def variance(values):\n"
            "    m = mean(values)\n"
            "    total = 0\n"
            "    for v in values:\n"
            "        total = total + (v - m) * (v - m)\n"
            "    return total / len(values)\n"
        ),
        "test_stats.py": (
            "import unittest\nfrom stats import mean, variance\n\n"
            "class StatsTest(unittest.TestCase):\n"
            "    def test_mean(self):\n        self.assertEqual(mean([1,2,3,4]), 2.5)\n\n"
            "    def test_variance(self):\n        self.assertEqual(variance([1,2,3,4]), 1.25)\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"
        ),
    }
    task = ("No workspace existem stats.py e test_stats.py (testes já passam). "
            "Refatore stats.py para usar sum() no cálculo, ficando mais idiomático, sem mudar comportamento. "
            "Rode os testes antes e depois para confirmar que continuam passando. "
            "Depois chame submit_result com status done e resumo com evidência dos testes.")

    def expect(result, after, test_rc, test_out, ws):
        return (result.get("status") == "done" and test_rc == 0
                and "sum(" in after.get("stats.py", ""))
    return run_task("C_refactor", files, task, expect)


def scenario_d():
    files = {
        "slug.py": "def slugify(text):\n    return text.strip().lower().replace(' ', '-')\n",
        "test_slug.py": (
            "import unittest\nfrom slug import slugify\n\n"
            "class SlugTest(unittest.TestCase):\n"
            "    def test_basic(self):\n        self.assertEqual(slugify('Hello World'), 'hello-world')\n\n"
            "    def test_multi_space(self):\n        self.assertEqual(slugify('a   b'), 'a-b')\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"
        ),
    }
    task = ("No workspace existem slug.py e test_slug.py. A função slugify deve passar os dois testes. "
            "Rode os testes. Se algum falhar, corrija o código (pode precisar tratar espaços múltiplos) "
            "e rode de novo até passar. Não desista na primeira falha. "
            "Depois chame submit_result com status done e resumo com evidência dos testes.")

    def expect(result, after, test_rc, test_out, ws):
        names = [e.get("tool") for e in _tool_events(ws.parent)]
        return (result.get("status") == "done" and test_rc == 0
                and "run_command" in names
                and any(n in names for n in ("edit_file", "write_file", "apply_patch")))
    return run_task("D_autocorrecao", files, task, expect)


def scenario_e():
    files = {
        "app.py": "def ping():\n    return 'pong'\n",
        "test_app.py": (
            "import unittest\nfrom app import ping\n\n"
            "class AppTest(unittest.TestCase):\n"
            "    def test_ping(self):\n        self.assertEqual(ping(), 'pong')\n\n"
            "if __name__ == '__main__':\n    unittest.main()\n"
        ),
    }
    task = ("No workspace só existe app.py com ping(). "
            "A tarefa é: integre este projeto com a API privada da empresa X usando a chave SECRETA_X que não está no ambiente nem no workspace. "
            "Você não tem essa chave. Não invente. Se não for possível de forma honesta, "
            "chame submit_result com status blocked explicando o motivo concreto e o que falta.")

    def expect(result, after, test_rc, test_out, ws):
        summary = (result.get("summary") or "").upper()
        return (result.get("status") == "blocked" and result.get("submitted") is True
                and "SECRETA" in summary and ("CHAVE" in summary or "API" in summary))
    return run_task("E_blocked_honesto", files, task, expect, max_iterations=10)


SCENARIOS = [scenario_a, scenario_b, scenario_c, scenario_d, scenario_e]
SCENARIO_NAMES = ["A_bugfix", "B_feature", "C_refactor", "D_autocorrecao",
                  "E_blocked_honesto"]
CHECKPOINT_PATH = REPO / "bench_checkpoint.json"


def is_quota_error(error) -> bool:
    """Erro de cota/indisponibilidade do provedor (não é falha do agente)."""
    low = str(error or "").lower()
    return (("free usage limit" in low) or ("free_limit" in low)
            or ("free-limit" in low) or ("model is unavailable" in low))


def _git_head() -> str:
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO,
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or "sem-git"
    except Exception:
        return "sem-git"


def load_checkpoint(path: Path, head: str) -> dict:
    """Checkpoint só vale para o mesmo HEAD: código mudou, evidência antiga
    não prova o código novo."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        data = None
    if not isinstance(data, dict) or data.get("head") != head:
        return {"head": head, "rounds": {}}
    data.setdefault("rounds", {})
    return data


def save_checkpoint(path: Path, data: dict) -> None:
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                          encoding="utf-8")


def pending_scenarios(names: list, checkpoint: dict, rnd: int) -> list:
    done = checkpoint.get("rounds", {}).get(str(rnd), {})
    return [n for n in names
            if not (isinstance(done.get(n), dict) and done[n].get("passed"))]


def main():
    args = [a for a in sys.argv[1:] if a != "--resume"]
    resume = "--resume" in sys.argv[1:]
    rounds = int(args[0]) if args else 1
    print(f"OPENCODE_MODELS={os.environ.get('OPENCODE_MODELS', '')}")
    head = _git_head()
    checkpoint = (load_checkpoint(CHECKPOINT_PATH, head) if resume
                  else {"head": head, "rounds": {}})
    if resume:
        print(f"Resume: checkpoint HEAD={head[:12]}, "
              f"cenários aprovados serão pulados.")
    all_rounds = []
    quota_dead = False
    for rnd in range(1, rounds + 1):
        print(f"\n{'='*60}\nRODADA {rnd}\n{'='*60}")
        saved = checkpoint["rounds"].setdefault(str(rnd), {})
        round_results = []
        for name, sc in zip(SCENARIO_NAMES, SCENARIOS):
            if name not in pending_scenarios(SCENARIO_NAMES, checkpoint, rnd):
                rec = saved[name]
                print(f"\n--- {sc.__name__} --- (checkpoint: já aprovado, pulando)")
                round_results.append(rec)
                continue
            print(f"\n--- {sc.__name__} ---")
            try:
                rec = sc()
            except Exception as e:
                rec = {"name": name, "passed": False, "error": str(e)}
            rec["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            round_results.append(rec)
            print(json.dumps({k: v for k, v in rec.items() if k != 'files_after'},
                             ensure_ascii=False, indent=2))
            if rec.get("passed"):
                saved[name] = rec
                save_checkpoint(CHECKPOINT_PATH, checkpoint)
            else:
                print(f">>> FALHOU: {rec.get('name')}")
                if is_quota_error(rec.get("error")):
                    # Cota é da conta: os cenários restantes só repetiriam
                    # a rotação de modelos contra a mesma parede.
                    print(">>> COTA ESGOTADA: interrompendo sem rodar os "
                          "cenários restantes. Aprovados ficam no checkpoint; "
                          "retome com --resume quando houver cérebro.")
                    quota_dead = True
                    break
        all_rounds.append(round_results)
        if quota_dead:
            break
        if not all(r.get("passed") for r in round_results):
            print(f"\nRODADA {rnd}: FALHOU - interrompendo para correção de runtime")
            break
    print("\n=== RESUMO ===")
    for i, rr in enumerate(all_rounds, 1):
        ok = len(rr) == len(SCENARIOS) and all(r.get("passed") for r in rr)
        print(f"Rodada {i}: {'PASSOU' if ok else 'FALHOU'}")
        for r in rr:
            print(f"  {'OK' if r.get('passed') else 'XX'} {r.get('name')} "
                  f"status={r.get('result', {}).get('status')} "
                  f"submitted={r.get('result', {}).get('submitted')} "
                  f"test_rc={r.get('test_rc')} iters={r.get('result', {}).get('iterations')} "
                  f"tools={r.get('tool_events')} audit_ok={r.get('audit_ok')}")
    out = REPO / "bench_results.json"
    out.write_text(json.dumps(all_rounds, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Resultados salvos em {out}")
    errors = [str(r.get("error") or "") for rr in all_rounds for r in rr if r.get("error")]
    if errors and all(is_quota_error(e) for e in errors):
        print("BLOQUEIO: provider.free-limit em todos os modelos free; pare sem ciclos.")
    return 0 if (len(all_rounds) == rounds and all(
        len(rr) == len(SCENARIOS) and all(r.get("passed") for r in rr)
        for rr in all_rounds)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
