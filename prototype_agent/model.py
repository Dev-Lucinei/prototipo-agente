"""Cérebro do sistema: OpenCode.

O daemon coordena identidade, memória, sessões e canais; quem pensa e
executa o loop de agente é o OpenCode, chamado de forma não interativa:

    opencode run --format json [--model provider/model] [--agent nome] <prompt>

A continuidade é mantida mapeando a sessão do protótipo para o
sessionID devolvido pelo OpenCode e reutilizando `--session <id>`.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .env_safety import minimal_env


class BrainUnavailable(RuntimeError):
    """Cérebro indisponível (transporte, spawn, erro do provedor)."""


class BrainQuotaExhausted(BrainUnavailable):
    """Cota da conta esgotada (free-limit): rotacionar modelo não resolve."""


class BrainTimeout(BrainUnavailable):
    """Cérebro não respondeu dentro do timeout/deadline (hang)."""


_QUOTA_MARKERS = (
    "free-limit", "free_limit", "free usage limit", "free limit",
    "quota exceeded", "quota_exceeded", "insufficient_quota",
)


def is_quota_error(text: str | None) -> bool:
    """Distingue cota da conta (fail-fast) de hang/transporte (rotacionável)."""
    low = str(text or "").lower()
    if any(marker in low for marker in _QUOTA_MARKERS):
        return True
    return "429" in low and ("limit" in low or "quota" in low)


def _kill_process_group(proc: subprocess.Popen) -> None:
    """Mata o grupo inteiro (sem neto órfão): SIGTERM, espera, SIGKILL."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        proc.terminate()
    try:
        proc.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _run_process(command: list[str], prompt: str | None = None,
                 timeout: float = 30, cwd=None,
                 env: dict | None = None) -> subprocess.CompletedProcess:
    """Executa com stdin controlado e kill de grupo no timeout.

    Causa-raiz histórica: `opencode run` lê stdin até EOF quando não é
    TTY; herdar um pipe aberto pendurava até o timeout. O prompt vai
    por stdin (pipe fechado após a escrita, fora da linha de comando);
    sem prompt, stdin é DEVNULL. Nunca herda o stdin do pai.
    """
    try:
        proc = subprocess.Popen(
            command, cwd=cwd, env=env,
            stdin=subprocess.PIPE if prompt is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True)
    except OSError as exc:
        raise BrainUnavailable(f"falha ao executar o cérebro: {exc}") from exc
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        raise BrainTimeout(
            f"cérebro não respondeu em {timeout:g}s") from exc
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def resolve_opencode_binary(explicit: str | None = None) -> str:
    """OPENCODE_BIN > PATH > instalação típica em ~/.opencode/bin."""
    if explicit:
        return explicit
    from_env = os.environ.get("OPENCODE_BIN")
    if from_env:
        return from_env
    found = shutil.which("opencode")
    if found:
        return found
    typical = Path.home() / ".opencode" / "bin" / "opencode"
    return str(typical) if typical.exists() else "opencode"


def _run_capture(command: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return _run_process(command, timeout=timeout,
                        env=minimal_env(brain=True))


def doctor(binary: str | None = None, probe_timeout: float = 30) -> dict:
    """Diagnóstico do cérebro: instalação, versão, modelos, auth e sonda real.

    `ready` só é True se uma chamada curta de `run` responder de verdade;
    hang vira erro tipado de timeout e cota vira quota_exhausted.
    """
    resolved = resolve_opencode_binary(binary)
    installed = shutil.which(resolved) is not None or Path(resolved).exists()
    report = {
        "binary": resolved,
        "installed": installed,
        "version": None,
        "free_models": [],
        "authenticated": False,
        "probe": {"ok": False, "error": None, "error_code": None},
        "ready": False,
    }
    if not installed:
        report["probe"]["error"] = "binário não encontrado"
        report["probe"]["error_code"] = "not_installed"
        return report
    try:
        version = _run_capture([resolved, "--version"])
        report["version"] = version.stdout.strip() or None
        models = _run_capture([resolved, "models"])
        report["free_models"] = [
            line.strip() for line in models.stdout.splitlines()
            if line.strip().endswith("-free")]
        auth = _run_capture([resolved, "auth", "list"])
        auth_text = (auth.stdout + auth.stderr).strip()
        report["authenticated"] = bool(auth_text) and \
            "No authenticated integrations" not in auth_text
    except (BrainUnavailable, OSError) as exc:
        report["error"] = str(exc)
    # Sonda real: prompt curto por stdin, timeout curto.
    try:
        probe = _run_process(
            [resolved, "run", "--format", "json"],
            prompt="Responda apenas: OK", timeout=probe_timeout)
        text, _ = parse_opencode_events(probe.stdout)
        error = parse_opencode_error(probe.stdout)
        if error and not text:
            report["probe"]["error"] = error
            report["probe"]["error_code"] = (
                "quota_exhausted" if is_quota_error(error) else "brain_error")
        elif probe.returncode != 0 and not text:
            detail = (probe.stderr or probe.stdout).strip()[-300:]
            report["probe"]["error"] = detail or f"exit {probe.returncode}"
            report["probe"]["error_code"] = (
                "quota_exhausted" if is_quota_error(detail) else "brain_error")
        else:
            report["probe"]["ok"] = bool(text)
            if not text:
                report["probe"]["error"] = "sonda sem texto na resposta"
                report["probe"]["error_code"] = "brain_error"
    except BrainTimeout as exc:
        report["probe"]["error"] = f"timeout: {exc}"
        report["probe"]["error_code"] = "timeout"
    except BrainUnavailable as exc:
        report["probe"]["error"] = str(exc)
        report["probe"]["error_code"] = "brain_error"
    report["ready"] = bool(report["installed"] and report["authenticated"]
                           and report["free_models"] and report["probe"]["ok"])
    return report


def parse_opencode_events(stdout: str) -> tuple[str, str | None]:
    """Extrai texto e sessionID dos eventos JSONL de `opencode run`."""
    texts: list[str] = []
    session_id: str | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        session_id = event.get("sessionID") or event.get("sessionId") or session_id
        part = event.get("part") or {}
        if event.get("type") == "text":
            text = part.get("text") or event.get("text") or ""
            if text:
                texts.append(text)
        elif part.get("type") == "text" and part.get("text"):
            texts.append(part["text"])
    return "\n".join(texts).strip(), session_id


def _nonneg_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        return int(value)
    return None


def _usage_from_dict(data):
    if not isinstance(data, dict):
        return None
    tin = _nonneg_int(data.get("input", data.get("input_tokens", data.get("prompt_tokens", data.get("prompt")))))
    tout = _nonneg_int(data.get("output", data.get("output_tokens", data.get("completion_tokens", data.get("completion")))))
    ttot = _nonneg_int(data.get("total", data.get("total_tokens", data.get("totalTokens"))))
    if tin is None and tout is None and ttot is None:
        return None
    tin = tin or 0
    tout = tout or 0
    if ttot is None:
        ttot = tin + tout
    return {"tokens_input": tin, "tokens_output": tout, "tokens_total": ttot}


def parse_opencode_usage(stdout: str) -> dict[str, int] | None:
    """Extrai tokens (input/output/total) dos eventos JSONL do OpenCode, se presentes."""
    total_in = total_out = total_all = 0
    measured = False
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        candidates = [event.get("usage"), event.get("tokens"), event.get("tokenUsage"),
                      event.get("token_usage")]
        part = event.get("part")
        if isinstance(part, dict):
            candidates += [part.get("usage"), part.get("tokens")]
        found = None
        for cand in candidates:
            found = _usage_from_dict(cand)
            if found:
                break
        if found:
            measured = True
            total_in += found["tokens_input"]
            total_out += found["tokens_output"]
            total_all += found["tokens_total"]
    if not measured:
        return None
    return {"tokens_input": total_in, "tokens_output": total_out,
            "tokens_total": total_all}


def parse_opencode_error(stdout: str) -> str | None:
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "error":
            error = event.get("error") or {}
            if isinstance(error, dict):
                return str(error.get("message") or error.get("name") or error)
            return str(error)
    return None


# Agente padrão do cérebro: sem ferramentas nativas do OpenCode.
# Quem executa é a camada de ferramentas do Kodama (política/aprovação/
# auditoria); o cérebro só devolve o envelope JSON. Agente próprio
# explícito (argumento ou OPENCODE_AGENT) é respeitado como configurado.
DEFAULT_TOOL_BRAIN_AGENT = "kodama_tool_brain"


def ensure_tool_brain_config(home_root: Path,
                             agent: str = DEFAULT_TOOL_BRAIN_AGENT) -> Path:
    """Garante opencode.json na casa com o agente deny, mesclando o
    existente sem apagar chaves do usuário."""
    path = Path(home_root) / "opencode.json"
    config: dict = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                config = loaded
        except (OSError, json.JSONDecodeError):
            config = {}
    agents = config.get("agent")
    if not isinstance(agents, dict):
        agents = {}
        config["agent"] = agents
    agents[agent] = {
        "description": "Cérebro do Kodama: responde apenas envelope JSON; "
                       "sem ferramentas nativas.",
        "mode": "primary",
        "permission": {"*": "deny"},
    }
    config.setdefault("$schema", "https://opencode.ai/config.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


class OpenCodeBrain:
    name = "opencode"

    def __init__(self, home_root: Path, binary: str | None = None,
                 model: str | None = None, agent: str | None = None,
                 attach_url: str | None = None, standalone: bool = False,
                 auto_permissions: bool = False, timeout: float = 120,
                 deadline: float | None = None,
                 models: list[str] | None = None, event_log=None,
                 usage_recorder=None, env_overrides: dict[str, str] | None = None) -> None:
        self.home_root = Path(home_root)
        self._env_overrides = {str(k): str(v) for k, v in (env_overrides or {}).items()}
        self.binary = resolve_opencode_binary(binary)
        self.model = model or os.environ.get("OPENCODE_MODEL") or None
        env_models = [m.strip() for m in
                      os.environ.get("OPENCODE_MODELS", "").split(",") if m.strip()]
        self.models = models or env_models or \
            ([self.model] if self.model else [None])
        explicit_agent = agent or os.environ.get("OPENCODE_AGENT") or None
        if explicit_agent:
            self.agent = explicit_agent
        else:
            # Padrão seguro: sem ferramentas nativas fora da política.
            self.agent = DEFAULT_TOOL_BRAIN_AGENT
            try:
                ensure_tool_brain_config(self.home_root, self.agent)
            except OSError:
                pass  # build_command ainda passa --agent; erro surge tipado
        self.attach_url = attach_url or os.environ.get("OPENCODE_SERVER_URL") \
            or os.environ.get("OPENCODE_ATTACH_URL") or None
        self.standalone = standalone or os.environ.get("OPENCODE_STANDALONE") == "1"
        self.auto_permissions = auto_permissions or os.environ.get("OPENCODE_AUTO") == "1"
        self.timeout = timeout
        env_deadline = os.environ.get("OPENCODE_DEADLINE")
        self.deadline = deadline if deadline is not None else (
            float(env_deadline) if env_deadline else 300.0)
        self.event_log = event_log
        self.usage_recorder = usage_recorder

    def _redact(self, text: str | None) -> str | None:
        if text is None:
            return None
        out = str(text)
        for secret in self._env_overrides.values():
            if secret:
                out = out.replace(secret, "[REDACTED]")
        return out

    def _subprocess_env(self) -> dict[str, str]:
        # Allowlist estrita + overrides do próprio tenant (BYOK).
        # Segredos de outros tenants nunca entram no cérebro.
        return minimal_env(self._env_overrides, brain=True)

    def _record_usage(self, stdout: str, session_key: str, model: str | None) -> None:
        if self.usage_recorder is None:
            return
        usage = parse_opencode_usage(stdout)
        if not usage:
            return
        try:
            self.usage_recorder("tokens", {
                "session_id": session_key,
                "model": model,
                **usage,
            })
        except Exception:
            pass

    @property
    def log_path(self) -> Path:
        return self.home_root / "state" / "brain-log.jsonl"

    def _log_attempt(self, session_key: str, model: str | None,
                     outcome: str, started: float,
                     error: str | None = None) -> None:
        """Registra a tentativa para auditoria, sem conteúdo da conversa."""
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "session_key": session_key,
            "model": model,
            "outcome": outcome,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
        if error:
            entry["error"] = (self._redact(error) or "")[:200]
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass  # auditoria nunca derruba a conversa
        if self.event_log is not None:
            try:
                self.event_log.append("brain_attempt", {
                    "session_id": session_key,
                    "model": model,
                    "outcome": outcome,
                    "duration_ms": entry["duration_ms"],
                    **({"error": entry["error"]} if "error" in entry else {}),
                })
            except Exception:
                pass

    def audit_summary(self) -> dict:
        """Contagem de tentativas por desfecho e por modelo."""
        summary: dict = {"attempts": 0, "by_outcome": {}, "by_model": {}}
        if not self.log_path.exists():
            return summary
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            outcome = entry.get("outcome", "unknown")
            if outcome == "started":
                continue  # rastro em voo, não é tentativa concluída
            summary["attempts"] += 1
            summary["by_outcome"][outcome] = \
                summary["by_outcome"].get(outcome, 0) + 1
            per_model = summary["by_model"].setdefault(
                entry.get("model") or "(padrão)", {})
            per_model[outcome] = per_model.get(outcome, 0) + 1
        return summary

    @property
    def mapping_path(self) -> Path:
        return self.home_root / "state" / "opencode-sessions.json"

    def _mapping(self) -> dict:
        if not self.mapping_path.exists():
            return {}
        try:
            return json.loads(self.mapping_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def _save_mapping(self, session_key: str, opencode_session: str) -> None:
        mapping = self._mapping()
        mapping[session_key] = opencode_session
        self.mapping_path.parent.mkdir(parents=True, exist_ok=True)
        self.mapping_path.write_text(
            json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")

    def build_command(self, prompt: str | None = None,
                      opencode_session: str | None = None,
                      model: str | None = None) -> list[str]:
        # Prompt NÃO vai no argv (visível em `ps`): vai por stdin.
        command = [self.binary, "run", "--format", "json"]
        chosen = model if model is not None else self.model
        if chosen:
            command += ["--model", chosen]
        if self.agent:
            command += ["--agent", self.agent]
        if self.attach_url:
            command += ["--server", self.attach_url]
        if self.standalone:
            command.append("--standalone")
        if self.auto_permissions:
            command.append("--auto")
        if opencode_session:
            command += ["--session", opencode_session]
        return command

    def _prompt(self, system: str, messages: list[dict], continuing: bool) -> str:
        last_user = next((m["content"] for m in reversed(messages)
                          if m["role"] == "user"), "")
        if continuing:
            return last_user
        history = "\n".join(f"{m['role']}: {m['content']}" for m in messages[:-1])
        return (
            "Você é o cérebro deste agente pessoal. Siga o contexto abaixo, "
            "na ordem de precedência apresentada.\n\n"
            f"{system}\n\n"
            + (f"Histórico anterior:\n{history}\n\n" if history else "")
            + f"Mensagem atual do usuário:\n{last_user}"
        )

    def next_tool_response(self, messages: list[dict], tools_schema=None,
                           session_key: str = "default", agent_name: str = "agente") -> dict:
        """Retorna resposta de ferramenta via OpenCode usando protocolo de envelope JSON estrito.

        Suporte nativo a tool_calls estruturadas do provedor: NÃO (esta integração usa
        `opencode run --format json` textual). Protocolo oficial único: envelope JSON estrito
        {"tool_calls":[{"name":"...","args":{...}}]}.
        A resposta é validada pelo loop; texto fora do envelope vira observação de erro.
        """
        if shutil.which(self.binary) is None and not Path(self.binary).exists():
            raise BrainUnavailable(
                f"OpenCode não encontrado ({self.binary}). Instale o OpenCode ou "
                "defina OPENCODE_BIN com o caminho do binário.")

        prompt = self._prompt_for_tool_loop(messages, tools_schema=tools_schema, agent_name=agent_name)
        text = self._call_with_rotation(
            session_key,
            lambda model, attempt_timeout: self._run_text_prompt(
                prompt, model=model, session_key=session_key,
                attempt_timeout=attempt_timeout))
        return {"content": text}

    def _call_with_rotation(self, session_key: str, attempt_fn):
        """Rotação com deadline global e fail-fast de cota.

        Pior caso de uma chamada = self.deadline (default 300s,
        OPENCODE_DEADLINE), independente do nº de modelos: cada
        tentativa usa min(self.timeout, tempo restante). Cota da conta
        (BrainQuotaExhausted) aborta na hora, sem rotacionar.
        """
        deadline_at = time.monotonic() + self.deadline
        last_error: BrainUnavailable | None = None
        for model in self.models:
            remaining = deadline_at - time.monotonic()
            if remaining <= 0:
                break
            attempt_timeout = min(self.timeout, remaining)
            started = time.monotonic()
            self._log_attempt(session_key, model, "started", started)
            try:
                result = attempt_fn(model, attempt_timeout)
            except BrainQuotaExhausted as exc:
                self._log_attempt(session_key, model, "free_limit",
                                  started, str(exc))
                raise
            except BrainTimeout as exc:
                last_error = exc
                self._log_attempt(session_key, model, "timeout",
                                  started, str(exc))
                continue
            except BrainUnavailable as exc:
                last_error = exc
                self._log_attempt(session_key, model, "error",
                                  started, str(exc))
                continue
            self._log_attempt(session_key, model, "success", started)
            return result
        if last_error is not None:
            raise last_error
        if not self.models:
            raise BrainUnavailable("OpenCode indisponível: nenhum modelo configurado")
        raise BrainTimeout(
            f"cérebro excedeu o deadline global de {self.deadline:g}s")

    def _prompt_for_tool_loop(self, messages: list[dict], tools_schema=None, agent_name: str = "agente") -> str:
        lines = [
            f"Você é o cérebro do agente {agent_name}.",
            "Responda SOMENTE com um objeto JSON estrito no formato oficial:",
            '{"tool_calls":[{"name":"NOME","args":{...}}]}',
            "Não use texto livre. Não use o formato {\"tool\":...}.",
            "Se houver observação de erro, corrija a chamada.",
            "Caminhos são relativos à RAIZ DO WORKSPACE. Use \".\" como cwd raiz. Não prefixe com \"workspace\".",
            "Trabalhe de forma autônoma: explore, rode testes, corrija, repita até passar; depois submit_result com evidência honesta.",
            "NÃO use ferramentas nativas do OpenCode (bash/read/write/edit/grep); você só responde o JSON e o executor externo aplica as ferramentas.",
        ]
        if tools_schema:
            lines.append("")
            lines.append("Ferramentas registradas (schema JSON):")
            for t in tools_schema:
                lines.append(f"- {t['name']} (classe {t.get('action_class','?')}): {t.get('description','')}")
                lines.append(f"  schema: {json.dumps(t.get('input_schema',{}), ensure_ascii=False)}")
        lines.append("")
        lines.append("Conversa/observações:")
        for m in messages:
            role = m.get("role", "")
            content = m.get("content", "")
            lines.append(f"[{role}] {content}")
        lines.append("")
        lines.append("Responda agora apenas com o JSON do envelope tool_calls.")
        return "\n".join(lines)

    def _run_text_prompt(self, prompt: str, model: str | None = None,
                         session_key: str = "tool-loop",
                         attempt_timeout: float | None = None) -> str:
        command = self.build_command(opencode_session=None, model=model)
        completed = _run_process(
            command, prompt=prompt, cwd=self.home_root,
            timeout=attempt_timeout or self.timeout,
            env=self._subprocess_env())
        text, _ = parse_opencode_events(completed.stdout)
        error = self._redact(parse_opencode_error(completed.stdout))
        if error and not text:
            if is_quota_error(error):
                raise BrainQuotaExhausted(
                    f"cota do cérebro esgotada (free-limit): {error}")
            raise BrainUnavailable(f"OpenCode retornou erro: {error}")
        if completed.returncode != 0 and not text:
            detail = self._redact((completed.stderr or completed.stdout).strip()[-500:])
            if is_quota_error(detail):
                raise BrainQuotaExhausted(
                    f"cota do cérebro esgotada (free-limit): {detail}")
            raise BrainUnavailable(f"OpenCode falhou (exit {completed.returncode}): {detail}")
        self._record_usage(completed.stdout, session_key, model)
        return text or completed.stdout.strip()

    def complete(self, system: str, messages: list[dict], agent_name: str,
                 session_key: str = "default") -> str:
        if shutil.which(self.binary) is None and not Path(self.binary).exists():
            raise BrainUnavailable(
                f"OpenCode não encontrado ({self.binary}). Instale o OpenCode ou "
                "defina OPENCODE_BIN com o caminho do binário, por exemplo "
                "~/.opencode/bin/opencode.")
        opencode_session = self._mapping().get(session_key)
        prompt = self._prompt(system, messages, continuing=bool(opencode_session))
        return self._call_with_rotation(
            session_key,
            lambda model, attempt_timeout: self._complete_once(
                prompt, opencode_session, session_key, model,
                attempt_timeout=attempt_timeout))

    def _complete_once(self, prompt: str, opencode_session: str | None,
                       session_key: str, model: str | None,
                       attempt_timeout: float | None = None) -> str:
        command = self.build_command(opencode_session=opencode_session,
                                     model=model)
        completed = _run_process(
            command, prompt=prompt, cwd=self.home_root,
            timeout=attempt_timeout or self.timeout,
            env=self._subprocess_env())
        text, new_session = parse_opencode_events(completed.stdout)
        error = self._redact(parse_opencode_error(completed.stdout))
        if error and not text:
            if is_quota_error(error):
                raise BrainQuotaExhausted(
                    f"cota do cérebro esgotada (free-limit): {error}")
            raise BrainUnavailable(f"OpenCode retornou erro: {error}")
        if completed.returncode != 0 and not text:
            detail = self._redact((completed.stderr or completed.stdout).strip()[-500:])
            if is_quota_error(detail):
                raise BrainQuotaExhausted(
                    f"cota do cérebro esgotada (free-limit): {detail}")
            raise BrainUnavailable(f"OpenCode falhou (exit {completed.returncode}): {detail}")
        if new_session:
            self._save_mapping(session_key, new_session)
        self._record_usage(completed.stdout, session_key, model)
        return text or completed.stdout.strip()

class MockBrain:
    """Cérebro falso determinístico para testes/demonstração offline.

    Não finge conclusão sem efeito verificável: ou dirige o ToolLoop com
    roteiro determinístico (escrita real via ferramenta) ou retorna blocked
    declarado quando não consegue executar a tarefa.
    """

    name = "mock"

    def __init__(self, agent_name: str = "Kodama"):
        self.agent_name = agent_name

    def complete(self, system: str, messages: list[dict], agent_name: str,
                 session_key: str = "default") -> str:
        last_user = next((m["content"] for m in reversed(messages)
                          if m["role"] == "user"), "")
        return (f"Sou {agent_name} (mock de teste). Recebi: “{last_user}”. "
                "No modo normal, quem responde é o OpenCode.")

    def _extract_write_task(self, text: str):
        """Extrai (path, content) de tarefas simples de escrita.

        Formatos aceitos (determinísticos):
        - WRITE_FILE path=<p> content=<c>
        - crie/escreva/criar/escrever arquivo <p> com conteudo/conteúdo <c>
        """
        import re
        m = re.search(r"WRITE_FILE\s+path=(\S+)\s+content=(.+)$", text, re.DOTALL)
        if m:
            return m.group(1).strip(), m.group(2)
        m = re.search(r"(?:crie|criar|escreva|escrever)\s+(?:o\s+)?arquivo\s+(\S+)\s+com\s+conte(?:u|ú)do\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if m:
            return m.group(1).strip().strip('"\'') , m.group(2).strip().strip('"\'')
        return None

    def next_tool_response(self, messages: list[dict], tools_schema=None) -> dict:
        # Coleta observações e tarefa do usuário
        last_user = ""
        observations = []
        for m in messages:
            if m.get("role") == "user":
                last_user = str(m.get("content", ""))
            elif m.get("role") == "tool_observation":
                observations.append(m.get("content", ""))

        task = self._extract_write_task(last_user)
        if not task:
            return {"tool_calls": [{"name": "submit_result", "args": {
                "status": "blocked",
                "summary": (f"Sou {self.agent_name} (mock determinístico): não consegue executar esta tarefa de forma verificável. "
                            "Use o formato: WRITE_FILE path=<arquivo> content=<conteúdo> "
                            "ou uma tarefa de escrita explícita; para tarefas reais use --brain opencode.")
            }}]}

        path, content = task
        if not observations:
            # Passo 1: listagem (leitura A) para ancorar no workspace real
            return {"tool_calls": [{"name": "list_files", "args": {"path": "."}}]}

        # Verifica última observação
        last_obs = observations[-1]
        try:
            obs = json.loads(last_obs) if isinstance(last_obs, str) else last_obs
        except Exception:
            obs = {}

        # Se a última observação foi list_files ok, faz a escrita real
        # (detecta por shape: tem entries)
        if isinstance(obs, dict) and obs.get("ok") and isinstance(obs.get("data"), dict) and "entries" in obs["data"]:
            return {"tool_calls": [{"name": "write_file", "args": {"path": path, "content": content}}]}

        # Se a escrita foi ok, confirma com read_file antes de submit
        if isinstance(obs, dict) and obs.get("ok") and isinstance(obs.get("data"), dict) and obs["data"].get("path") == path and "bytes_written" in obs["data"]:
            return {"tool_calls": [{"name": "read_file", "args": {"path": path}}]}

        # Se leitura confirmou conteúdo, submit verificável
        if isinstance(obs, dict) and obs.get("ok") and isinstance(obs.get("data"), dict) and obs["data"].get("path") == path and "content" in obs["data"]:
            read_content = obs["data"].get("content", "")
            # content vem com numeração "1: ..." — verifica presença
            ok_match = content.strip() in read_content
            if ok_match:
                return {"tool_calls": [{"name": "submit_result", "args": {
                    "status": "done",
                    "summary": f"Arquivo '{path}' criado/atualizado com conteúdo verificado por leitura."
                }}]}
            return {"tool_calls": [{"name": "submit_result", "args": {
                "status": "partial",
                "summary": f"Arquivo '{path}' escrito mas conteúdo lido não confere com o esperado."
            }}]}

        # Se houve negação/erro de policy/aprovação, reporta bloqueio (não loopa)
        if isinstance(obs, dict) and not obs.get("ok"):
            code = obs.get("error_code", "error")
            if code in ("approval_denied", "approval_required", "policy_denied", "approval_invalidated"):
                return {"tool_calls": [{"name": "submit_result", "args": {
                    "status": "blocked",
                    "summary": f"Bloqueado: {code}. {obs.get('message','')}"
                }}]}
            # erro recuperável: tenta reportar blocked com detalhe
            return {"tool_calls": [{"name": "submit_result", "args": {
                "status": "blocked",
                "summary": f"Mock interrompido por erro de ferramenta: {code}. {obs.get('message','')}"
            }}]}

        # fallback seguro
        return {"tool_calls": [{"name": "submit_result", "args": {
            "status": "blocked",
            "summary": "Mock determinístico: estado não reconhecido; encerrando sem fingir sucesso."
        }}]}
