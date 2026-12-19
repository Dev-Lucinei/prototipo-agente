"""Tool loop agnóstico de provedor.

- Tipos internos: ToolCallRequest / ToolObservation / ToolLoopResult
- Tool calling nativo quando o cérebro retorna tool_calls estruturadas.
- Fallback: somente envelope JSON estrito no protocolo único {"tool_calls":[...]}.
  Nunca infere chamada de texto livre.
- Erros/malformadas/desconhecidas viram observação estruturada.
- Leituras classe A em paralelo; escritas/execuções sequenciais.
- Limite de iterações => incompleto (nunca sucesso).
- Timeout por ferramenta e cancelamento.
- submit_result encerra e só uma vez.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .events import EventLog
from .policy import DEFAULT_TOOL_MODE, ActionClass, ToolMode, evaluate_tool_call
from .tools import ToolContext, ToolRegistry, err, is_sensitive_path, resolve_workspace_path


# Erros que encerram o loop imediatamente de forma tipada. Não são
# "recuperáveis pelo modelo": repetir a chamada só gastaria iterações.
TERMINAL_ERROR_CODES = {
    "approval_denied",
    "approval_invalidated",
    "policy_denied",
    "path_escape",
    "invalid_path",
    "sensitive_path",
    "git_write_blocked",
    "symlink_target",
    "timeout",
    "output_limit_exceeded",
    "cancelled",
}

# Falhas de protocolo consecutivas toleradas antes de encerrar (nunca até o teto).
MAX_CONSECUTIVE_PROTOCOL_ERRORS = 2


def _public_output(res: Any) -> Any:
    """Remove marcadores internos (_submit/_terminal/etc.) da saída pública."""
    if not isinstance(res, dict):
        return res
    return {k: v for k, v in res.items() if not str(k).startswith("_")}


@dataclass
class ToolCallRequest:
    name: str
    args: dict[str, Any]
    id: str = ""


@dataclass
class ToolLoopResult:
    status: str  # done | blocked | partial | incomplete | cancelled
    summary: str = ""
    observations: list[dict[str, Any]] = field(default_factory=list)
    iterations: int = 0
    submitted: bool = False
    # Encerramento tipado: motivo (error_code), dono (ferramenta/cérebro) e saída.
    reason: str = ""
    owner: str = ""
    output: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": self.summary,
            "iterations": self.iterations,
            "submitted": self.submitted,
            "reason": self.reason,
            "owner": self.owner,
            "output": self.output,
        }


@dataclass
class ToolLoopConfig:
    mode: ToolMode | str = DEFAULT_TOOL_MODE
    max_iterations: int = 8
    tool_timeout_seconds: int = 30
    max_parallel_reads: int = 4
    cancel_event: threading.Event | None = None
    approver: Callable[[dict[str, Any]], bool] | None = None
    event_log: EventLog | None = None
    system_context: str = ""
    usage_recorder: Callable[[dict[str, Any]], None] | None = None
    quota_check: Callable[[str], dict[str, Any] | None] | None = None


class FakeToolBrain:
    """Cérebro falso para testes: retorna respostas pré-definidas."""

    name = "fake-tool-brain"

    def __init__(self, responses: list[dict[str, Any]]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def next_tool_response(self, messages: list[dict[str, Any]], tools_schema=None) -> dict[str, Any]:
        self.calls.append({"messages": messages, "tools_schema": tools_schema})
        if self._responses:
            return self._responses.pop(0)
        return {"tool_calls": [{"name": "submit_result", "args": {"status": "incomplete", "summary": "sem mais respostas"}}]}


def _hash_file(path) -> str | None:
    try:
        p = Path(path)
        if not p.exists() or not p.is_file():
            return None
        h = hashlib.sha256()
        with p.open('rb') as fh:
            for chunk in iter(lambda: fh.read(65536), b''):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def build_tool_system_prompt(registry: ToolRegistry, mode: Any = DEFAULT_TOOL_MODE) -> str:
    """Gera prompt do sistema a partir do registro real de ferramentas."""
    specs = registry.list_specs()
    lines = [
        "Você é um agente que executa tarefas usando SOMENTE as ferramentas registradas.",
        "PROTOCOLO ÚNICO (obrigatório): responda APENAS com um objeto JSON estrito no formato:",
        '{"tool_calls":[{"name":"NOME","args":{...}}]}',
        "Regras:",
        "- Não responda texto livre. Não use outro formato (ex.: {\"tool\":...} é inválido).",
        "- \"name\" deve ser o nome exato de uma ferramenta registrada.",
        "- \"args\" deve ser um objeto JSON que valida no schema da ferramenta (sem campos extras).",
        "- Use submit_result para entrega final (exatamente uma vez, quando a tarefa estiver concluída).",
        "- Leituras (classe A) podem ser solicitadas em lote; escritas/execuções são sequenciais.",
        "- Se receber observação de erro/malformed/unknown/policy, corrija e continue.",
        "- Caminhos são relativos à RAIZ DO WORKSPACE. Use \".\" para o diretório raiz do workspace. Não prefixe com \"workspace\".",
        "- Para run_command, argv é a lista de argumentos (ex.: [\"python3\",\"-m\",\"pytest\",\"-q\"]). cwd é relativo à raiz do workspace (default \".\").",
        "- Trabalhe de forma autônoma: explore, edite, rode testes, interprete falhas, corrija e repita até passar. Não desista na primeira falha.",
        "- NÃO use ferramentas nativas do OpenCode (bash/read/write/edit/grep); apenas devolva o envelope JSON e o executor externo aplica as ferramentas.",
        "- No submit_result, inclua resumo honesto com o que foi feito e evidência (testes/saída).",
        "",
        f"Modo de permissão atual: {getattr(mode, 'value', mode)}",
        "",
        "Ferramentas registradas:",
    ]
    for s in specs:
        schema = s.schema
        lines.append(f"- {s.name} (classe {s.action_class}): {s.description}")
        lines.append(f"  schema: {json.dumps(schema, ensure_ascii=False)}")
    return "\n".join(lines)


def _parse_tool_calls_from_response(response: Any) -> tuple[list[ToolCallRequest], list[dict[str, Any]]]:
    """Retorna (calls, errors). Aceita somente envelope JSON estrito no formato oficial."""
    errors: list[dict[str, Any]] = []
    calls: list[ToolCallRequest] = []

    if response is None:
        return calls, [err("malformed_tool_call", "resposta vazia do modelo")]

    # Native structured response
    if isinstance(response, dict):
        if response.get("malformed"):
            return calls, [err("malformed_tool_call", "chamada malformada do modelo", {"raw_type": "malformed"})]
        # reject legacy/invalid envelope {"tool": ...}
        if "tool" in response and "tool_calls" not in response:
            return calls, [err("malformed_tool_call", "formato inválido: use {\"tool_calls\":[{\"name\":...,\"args\":{...}}]}", {"hint": "tool_calls"})]

        if "tool_calls" in response:
            raw_calls = response.get("tool_calls")
            if not isinstance(raw_calls, list):
                return calls, [err("malformed_tool_call", "tool_calls deve ser lista")]
            for i, item in enumerate(raw_calls):
                if not isinstance(item, dict):
                    errors.append(err("malformed_tool_call", "item de tool_call inválido", {"index": i}))
                    continue
                name = item.get("name")
                args = item.get("args", {})
                if not isinstance(name, str) or not name:
                    errors.append(err("malformed_tool_call", "nome de ferramenta ausente/inválido", {"index": i}))
                    continue
                if args is None:
                    args = {}
                if not isinstance(args, dict):
                    errors.append(err("malformed_tool_call", "args deve ser objeto", {"index": i, "name": name}))
                    continue
                calls.append(ToolCallRequest(name=name, args=args, id=str(item.get("id") or f"call_{i}")))
            return calls, errors

        # dict without tool_calls: could be a final text message container
        if "content" in response and isinstance(response.get("content"), str):
            return _parse_tool_calls_from_text(response["content"])
        return calls, [err("malformed_tool_call", "resposta estruturada sem tool_calls", {"keys": list(response.keys())})]

    if isinstance(response, str):
        return _parse_tool_calls_from_text(response)

    return calls, [err("malformed_tool_call", "tipo de resposta não suportado", {"type": type(response).__name__})]


def _parse_tool_calls_from_text(text: str) -> tuple[list[ToolCallRequest], list[dict[str, Any]]]:
    """Fallback estrito: só aceita se o texto inteiro for um envelope JSON válido no formato oficial."""
    if not isinstance(text, str):
        return [], [err("malformed_tool_call", "resposta não é texto")]
    stripped = text.strip()
    if not stripped:
        return [], [err("malformed_tool_call", "resposta vazia do modelo")]
    # strict: whole text must be JSON object
    try:
        obj = json.loads(stripped)
    except Exception:
        return [], [err("malformed_tool_call", "resposta não é envelope JSON estrito (formato oficial: {\"tool_calls\":[{\"name\":...,\"args\":{...}}]})")]
    if not isinstance(obj, dict):
        return [], [err("malformed_tool_call", "envelope JSON deve ser objeto")]
    if "tool" in obj and "tool_calls" not in obj:
        return [], [err("malformed_tool_call", "formato inválido: use {\"tool_calls\":[{\"name\":...,\"args\":{...}}]}", {"hint": "tool_calls"})]
    if "tool_calls" not in obj:
        return [], [err("malformed_tool_call", "envelope JSON sem tool_calls")]
    return _parse_tool_calls_from_response(obj)


def _approval_fingerprint(tool_name: str, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Gera fingerprint para invalidar aprovação se alvo mudou."""
    # Vínculo total: hash canônico de TODOS os argumentos (argv, command,
    # content, patch, cwd...). Trocar qualquer arg invalida a aprovação.
    canonical = json.dumps(args or {}, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    fp: dict[str, Any] = {
        "tool": tool_name,
        "args_hash": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }
    paths = []
    for key in ("path", "src", "dst"):
        if key in args and isinstance(args[key], str):
            raw = args[key]
            try:
                resolved = resolve_workspace_path(raw, ctx, for_write=False)
                paths.append({"arg": key, "path": raw, "hash": _hash_file(resolved)})
            except Exception:
                paths.append({"arg": key, "path": raw, "hash": None})

    # apply_patch: vincula hash do patch e de todos os arquivos afetados
    if tool_name == "apply_patch" and isinstance(args.get("patch"), str):
        patch = args["patch"]
        fp["patch_hash"] = hashlib.sha256(patch.encode("utf-8", errors="replace")).hexdigest()
        targets = []
        for line in patch.splitlines():
            if line.startswith("+++ "):
                p = line[4:].strip()
                if p == "/dev/null":
                    continue
                if p.startswith("b/"):
                    p = p[2:]
                targets.append(p)
        # dedupe preserving order
        seen = set()
        uniq = []
        for target in targets:
            if target not in seen:
                seen.add(target)
                uniq.append(target)
        for raw in uniq:
            try:
                resolved = resolve_workspace_path(raw, ctx, for_write=False)
                paths.append({"arg": "patch_target", "path": raw, "hash": _hash_file(resolved)})
            except Exception:
                paths.append({"arg": "patch_target", "path": raw, "hash": None})
    fp["paths"] = paths
    return fp


def _args_summary(args: dict[str, Any]) -> dict[str, Any]:
    """Resumo seguro para log/aprovação (sem conteúdo sensível)."""
    out = {}
    for k, v in (args or {}).items():
        if k in ("content", "patch", "new_string", "old_string"):
            if isinstance(v, str):
                out[k] = {"len": len(v), "sha256": hashlib.sha256(v.encode("utf-8", errors="replace")).hexdigest()[:16]}
            else:
                out[k] = {"type": type(v).__name__}
        elif k in ("cwd", "path", "src", "dst", "status"):
            out[k] = v
        elif k == "pattern":
            if isinstance(v, str):
                out[k] = v[:120]
            else:
                out[k] = v
        elif k == "steps":
            if isinstance(v, list):
                out[k] = {"count": len(v)}
            else:
                out[k] = {"type": type(v).__name__}
        elif k in ("argv",):
            if isinstance(v, list):
                safe = []
                for item in v[:10]:
                    s = str(item)
                    safe.append(s[:80] + ("..." if len(s) > 80 else ""))
                out[k] = {"count": len(v), "items": safe}
            else:
                out[k] = {"type": type(v).__name__}
        elif k in ("command",):
            if isinstance(v, str):
                out[k] = {"len": len(v), "sha256": hashlib.sha256(v.encode('utf-8', errors='replace')).hexdigest()[:16]}
            else:
                out[k] = {"type": type(v).__name__}
        elif k == "summary":
            if isinstance(v, str):
                out[k] = {"len": len(v), "sha256": hashlib.sha256(v.encode('utf-8', errors='replace')).hexdigest()[:16]}
            else:
                out[k] = {"type": type(v).__name__}
        else:
            out[k] = v if isinstance(v, (str, int, bool, list)) else type(v).__name__
    return out


class ToolLoop:
    def __init__(self, registry: ToolRegistry, brain: Any, ctx: ToolContext, config: ToolLoopConfig | None = None):
        self.registry = registry
        self.brain = brain
        self.ctx = ctx
        self.config = config or ToolLoopConfig()
        self._submitted = False

    def _log(self, event_type: str, payload: dict[str, Any]) -> None:
        elog = self.config.event_log
        if elog is None:
            return
        try:
            elog.append(event_type, payload)
        except Exception:
            pass

    def _is_cancelled(self) -> bool:
        ev = self.config.cancel_event
        return bool(ev and ev.is_set())

    def run(self, task: str) -> ToolLoopResult:
        system_prompt = build_tool_system_prompt(self.registry, self.config.mode)
        if self.config.system_context:
            system_prompt = self.config.system_context + "\n\n" + system_prompt
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task},
        ]
        observations: list[dict[str, Any]] = []
        consecutive_protocol_errors = 0
        for iteration in range(1, self.config.max_iterations + 1):
            if self._is_cancelled():
                return ToolLoopResult(status="cancelled", summary="cancelado", observations=observations,
                                      iterations=iteration - 1, submitted=self._submitted,
                                      reason="cancelled", owner="brain",
                                      output={"error_code": "cancelled"})
            response = self._brain_next(messages)
            calls, parse_errors = _parse_tool_calls_from_response(response)
            if parse_errors:
                for pe in parse_errors:
                    observations.append(pe)
                    messages.append({"role": "tool_observation", "content": json.dumps(pe, ensure_ascii=False)})
                if not calls:
                    consecutive_protocol_errors += 1
                    if consecutive_protocol_errors >= MAX_CONSECUTIVE_PROTOCOL_ERRORS:
                        last = observations[-1]
                        return ToolLoopResult(
                            status="blocked",
                            summary=f"encerrado (malformed_tool_call); owner=brain; {last.get('message','')}",
                            observations=observations, iterations=iteration,
                            submitted=self._submitted, reason="malformed_tool_call",
                            owner="brain", output=last)
                    # ask model to recover
                    continue
            consecutive_protocol_errors = 0

            if not calls:
                observations.append(err("malformed_tool_call", "nenhuma chamada de ferramenta"))
                messages.append({"role": "tool_observation", "content": json.dumps(observations[-1], ensure_ascii=False)})
                continue

            # submit_result is handled specially and only once
            # split into batches: reads (A, non-mutating) can be parallel if all are A
            batch_results = self._execute_calls(calls)
            for res in batch_results:
                observations.append(res)
                messages.append({"role": "tool_observation", "content": json.dumps(res, ensure_ascii=False)})
                # check for submit
                if res.get("_submit"):
                    data = res.get("data") or {}
                    return ToolLoopResult(status=data.get("status", "done"), summary=data.get("summary", ""),
                                          observations=observations, iterations=iteration, submitted=True,
                                          reason="submitted", owner="submit_result", output=_public_output(res))
                if res.get("_cancelled"):
                    return ToolLoopResult(status="cancelled", summary="cancelado", observations=observations,
                                          iterations=iteration, submitted=self._submitted,
                                          reason="cancelled", owner=res.get("_owner") or "tool",
                                          output=_public_output(res))
                if res.get("_terminal") or res.get("_blocked"):
                    code = res.get("error_code") or res.get("_blocked") or "blocked"
                    detail = res.get("message") or code
                    tool = res.get("_owner") or (res.get("details") or {}).get("tool")
                    approval_id = res.get("_approval_id") or (res.get("details") or {}).get("approval_id")
                    parts = [f"bloqueado ({code})"]
                    if tool: parts.append(f"tool={tool}")
                    if approval_id: parts.append(f"approval_id={approval_id}")
                    parts.append(detail)
                    return ToolLoopResult(status="blocked", summary="; ".join(parts),
                                          observations=observations, iterations=iteration, submitted=False,
                                          reason=code, owner=tool or "tool", output=_public_output(res))
            # continue loop
        # limit reached
        return ToolLoopResult(status="incomplete", summary="limite de iterações atingido", observations=observations,
                              iterations=self.config.max_iterations, submitted=self._submitted,
                              reason="iteration_limit", owner="loop",
                              output={"max_iterations": self.config.max_iterations})

    def _brain_next(self, messages: list[dict[str, Any]]) -> Any:
        # support FakeToolBrain and brains with next_tool_response
        if hasattr(self.brain, "next_tool_response"):
            fn = self.brain.next_tool_response
            tools_schema = self.registry.schemas()
            try:
                return fn(messages, tools_schema=tools_schema)
            except TypeError:
                return fn(messages)
        # fallback: try complete() returning text and parse strict JSON
        if hasattr(self.brain, "complete"):
            text = self.brain.complete("", messages, "agent")
            return text
        raise RuntimeError("brain has no supported tool response method")

    def _execute_calls(self, calls: list[ToolCallRequest]) -> list[dict[str, Any]]:
        # classify for parallelization: only A reads can run in parallel.
        # submit_result must be unique and ends.
        results: list[dict[str, Any]] = []
        # handle submit_result: only first, and it ends
        filtered: list[ToolCallRequest] = []
        submit_seen = False
        for c in calls:
            if c.name == "submit_result":
                if submit_seen or self._submitted:
                    results.append(err("duplicate_submit", "submit_result só pode ser chamado uma vez", {"name": c.name}))
                    continue
                submit_seen = True
                filtered.append(c)
            else:
                filtered.append(c)

        # group consecutive pure-A calls for parallelism
        i = 0
        while i < len(filtered):
            if self._is_cancelled():
                results.append({"ok": False, "error_code": "cancelled", "message": "cancelado", "details": {}, "_cancelled": True})
                return results
            c = filtered[i]
            spec = self.registry.get(c.name)
            if spec and spec.action_class == "A" and c.name not in ("submit_result", "update_plan"):
                # gather consecutive A reads
                batch = [c]
                j = i + 1
                while j < len(filtered):
                    s2 = self.registry.get(filtered[j].name)
                    if s2 and s2.action_class == "A" and filtered[j].name not in ("submit_result", "update_plan"):
                        batch.append(filtered[j])
                        j += 1
                    else:
                        break
                if len(batch) > 1:
                    results.extend(self._run_parallel(batch))
                    i = j
                    continue
            # sequential
            results.append(self._execute_one(c))
            # if submit was processed, stop
            if results[-1].get("_submit") or results[-1].get("_cancelled"):
                return results
            i += 1
        return results

    def _run_parallel(self, calls: list[ToolCallRequest]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [None] * len(calls)  # type: ignore
        max_workers = min(self.config.max_parallel_reads, len(calls))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(self._execute_one, c): idx for idx, c in enumerate(calls)}
            for fut in concurrent.futures.as_completed(futures):
                idx = futures[fut]
                try:
                    out[idx] = fut.result()
                except Exception as e:
                    out[idx] = err("tool_error", f"erro interno: {e}")
        return out

    def _execute_one(self, call: ToolCallRequest) -> dict[str, Any]:
        started = time.monotonic()
        res = self._execute_one_impl(call)
        if self.config.usage_recorder is not None and not res.get("_quota_blocked"):
            payload: dict[str, Any] = {
                "tool": call.name,
                "ok": bool(res.get("ok")),
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
            if not res.get("ok"):
                payload["error_code"] = res.get("error_code")
            try:
                self.config.usage_recorder(payload)
            except Exception:
                pass
        return res

    def _execute_one_impl(self, call: ToolCallRequest) -> dict[str, Any]:
        if self._is_cancelled():
            return {"ok": False, "error_code": "cancelled", "message": "cancelado", "details": {}, "_cancelled": True}
        if self.config.quota_check is not None:
            blocked = self.config.quota_check("tool_call")
            if blocked:
                out = dict(blocked)
                out["_quota_blocked"] = True
                out["_terminal"] = True
                out["_owner"] = call.name
                return out
        spec = self.registry.get(call.name)
        if spec is None:
            res = err("unknown_tool", f"ferramenta desconhecida: {call.name}", {"name": call.name})
            self._log("tool_call", {"tool": call.name, "action_class": None, "ok": False, "error_code": "unknown_tool"})
            return res

        # sensitive check based on path args
        sensitive = self._is_sensitive_call(call)
        decision = evaluate_tool_call(call.name, spec.action_class, self.config.mode,
                                      sensitive=sensitive, approved=False)
        approval_id = None
        approved = False
        fingerprint = _approval_fingerprint(call.name, call.args, self.ctx)

        if decision.requires_approval and not decision.allowed:
            # ask approver
            if self.config.approver is not None:
                req = {
                    "tool": call.name,
                    "args_summary": _args_summary(call.args),
                    "action_class": decision.action_class.value,
                    "reason": decision.reason,
                    "sensitive": sensitive,
                    "fingerprint": fingerprint,
                    "args": dict(call.args),
                }
                # fill in command/path details for display
                if "path" in call.args:
                    req["path"] = call.args.get("path")
                if "command" in call.args:
                    req["command"] = call.args.get("command")
                if "argv" in call.args:
                    req["argv"] = call.args.get("argv")
                if "cwd" in call.args:
                    req["cwd"] = call.args.get("cwd")
                approval_result = self.config.approver(req)
                if isinstance(approval_result, dict):
                    approved = bool(approval_result.get("approved"))
                    approval_id = approval_result.get("approval_id")
                    approval_pending = bool(approval_result.get("pending"))
                    approval_reason = approval_result.get("reason")
                else:
                    approved = bool(approval_result)
                    approval_id = None
                    approval_pending = False
                    approval_reason = None
                if approved:
                    # recheck fingerprint (invalidate if changed)
                    fp2 = _approval_fingerprint(call.name, call.args, self.ctx)
                    if fp2 != fingerprint:
                        self._log("tool_call", {"tool": call.name, "action_class": spec.action_class, "ok": False, "error_code": "approval_invalidated", "approval": "invalidated", "approval_id": approval_id})
                        r = err("approval_invalidated", "aprovação invalidada: arquivo mudou entre aprovação e execução", {"tool": call.name, "approval_id": approval_id})
                        r["_blocked"] = "approval_invalidated"
                        r["_terminal"] = True
                        r["_owner"] = call.name
                        return r
                    decision = evaluate_tool_call(call.name, spec.action_class, self.config.mode,
                                                  sensitive=sensitive, approved=True)
                else:
                    # pending (daemon UI flow) é observação; negação explícita encerra tipado
                    if approval_pending:
                        code = "approval_required"
                        msg = approval_reason or "aprovação explícita pendente"
                        details = {"tool": call.name, "reason": decision.reason}
                        if approval_id:
                            details["approval_id"] = approval_id
                        self._log("tool_call", {"tool": call.name, "action_class": spec.action_class, "ok": False, "error_code": code, "approval": "pending", "approval_id": approval_id})
                        return err(code, msg, details)
                    code = "approval_denied"
                    msg = approval_reason or "aprovação negada"
                    details = {"tool": call.name, "reason": decision.reason, "action_class": spec.action_class}
                    if approval_id:
                        details["approval_id"] = approval_id
                    self._log("tool_call", {"tool": call.name, "action_class": spec.action_class, "ok": False, "error_code": code, "approval": "denied", "approval_id": approval_id})
                    r = err(code, msg, details)
                    r["_blocked"] = code
                    r["_approval_id"] = approval_id
                    r["_terminal"] = True
                    r["_owner"] = call.name
                    return r
            else:
                self._log("tool_call", {"tool": call.name, "action_class": spec.action_class, "ok": False, "error_code": "approval_denied", "approval": "missing"})
                r = err("approval_denied", "aprovação ausente: nenhum aprovador configurado", {"tool": call.name, "action_class": spec.action_class, "reason": decision.reason})
                r["_blocked"] = "approval_denied"
                r["_terminal"] = True
                r["_owner"] = call.name
                return r

        if not decision.allowed:
            self._log("tool_call", {"tool": call.name, "action_class": spec.action_class, "ok": False, "error_code": "policy_denied"})
            r = err("policy_denied", decision.reason, {"tool": call.name, "action_class": spec.action_class})
            r["_terminal"] = True
            r["_owner"] = call.name
            return r

        # execute with timeout
        started = time.monotonic()
        try:
            res = self._run_with_timeout(spec, call, allow_sensitive_override=(approved and sensitive))
        except Exception as e:
            res = err("tool_error", f"erro interno: {e}", {"tool": call.name})
        duration_ms = int((time.monotonic() - started) * 1000)

        # audit log (no content/patch/secret/full output)
        log_payload = {
            "tool": call.name,
            "action_class": spec.action_class,
            "ok": bool(res.get("ok")),
            "duration_ms": duration_ms,
            "args": _args_summary(call.args),
        }
        if not res.get("ok"):
            log_payload["error_code"] = res.get("error_code")
        if approved:
            log_payload["approval"] = "approved"
        if approval_id:
            log_payload["approval_id"] = approval_id
        # truncate any big output in result for observation? keep as is but log is safe
        self._log("tool_call", log_payload)

        # erros terminais (segurança/timeout/limite) encerram imediatamente o loop
        if not res.get("ok") and res.get("error_code") in TERMINAL_ERROR_CODES:
            res["_terminal"] = True
            res["_owner"] = call.name

        # mark submit
        if call.name == "submit_result" and res.get("ok"):
            if self._submitted:
                return err("duplicate_submit", "submit_result só pode ser chamado uma vez")
            self._submitted = True
            res["_submit"] = True
        return res

    def _is_sensitive_call(self, call: ToolCallRequest) -> bool:
        # if tool context already allows, not sensitive for policy (but tool still guards)
        args = call.args or {}
        _write = call.name in {"write_file", "edit_file", "apply_patch",
                               "delete_file", "move_file"}
        for key in ("path", "src", "dst"):
            if key in args and isinstance(args[key], str):
                try:
                    p = resolve_workspace_path(args[key], self.ctx, for_write=False, allow_sensitive=True)
                    # check if it's sensitive by name
                    if is_sensitive_path(p, self.ctx.workspace_root, for_write=_write):
                        return True
                except Exception:
                    # if path resolves to sensitive, also treat as sensitive
                    # try raw name check
                    try:
                        raw = args[key]
                        if is_sensitive_path(Path(self.ctx.workspace_root / raw), self.ctx.workspace_root, for_write=_write):
                            return True
                    except Exception:
                        pass
        # cwd for commands
        if "cwd" in args and isinstance(args["cwd"], str):
            try:
                p = resolve_workspace_path(args["cwd"], self.ctx, for_write=False, allow_sensitive=True)
                if is_sensitive_path(p, self.ctx.workspace_root, for_write=_write):
                    return True
            except Exception:
                pass
        # apply_patch: checa caminhos no patch
        if call.name == "apply_patch" and isinstance(args.get("patch"), str):
            for line in args["patch"].splitlines():
                if line.startswith("+++ ") or line.startswith("--- "):
                    p = line[4:].strip()
                    if p == "/dev/null":
                        continue
                    if p.startswith("a/") or p.startswith("b/"):
                        p = p[2:]
                    try:
                        if is_sensitive_path(Path(self.ctx.workspace_root / p), self.ctx.workspace_root, for_write=True):
                            return True
                    except Exception:
                        pass
        return False

    def _run_with_timeout(self, spec, call: ToolCallRequest, allow_sensitive_override: bool = False) -> dict[str, Any]:
        timeout = max(1, int(self.config.tool_timeout_seconds))
        ctx = self.ctx
        effective_cmd_timeout = min(max(1, int(self.ctx.command_timeout_seconds)), timeout)
        if allow_sensitive_override or self.config.cancel_event is not None or effective_cmd_timeout != self.ctx.command_timeout_seconds:
            # shallow copy
            ctx = ToolContext(
                workspace_root=self.ctx.workspace_root,
                max_read_lines=self.ctx.max_read_lines,
                max_read_bytes=self.ctx.max_read_bytes,
                max_list_entries=self.ctx.max_list_entries,
                max_search_matches=self.ctx.max_search_matches,
                max_search_files=self.ctx.max_search_files,
                max_output_bytes=self.ctx.max_output_bytes,
                max_file_bytes=self.ctx.max_file_bytes,
                command_timeout_seconds=effective_cmd_timeout,
                allow_sensitive=self.ctx.allow_sensitive or allow_sensitive_override,
                cancel_event=self.config.cancel_event,
            )
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(self.registry.call, call.name, call.args, ctx)
            try:
                # poll to respect cancellation
                deadline = time.monotonic() + timeout
                while True:
                    if self._is_cancelled():
                        return {"ok": False, "error_code": "cancelled", "message": "cancelado", "details": {"tool": call.name}, "_cancelled": True}
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return err("timeout", f"timeout da ferramenta após {timeout}s", {"tool": call.name, "timeout_seconds": timeout})
                    try:
                        return fut.result(timeout=min(0.2, remaining))
                    except concurrent.futures.TimeoutError:
                        continue
            except Exception as e:
                return err("tool_error", f"erro interno: {e}", {"tool": call.name})
