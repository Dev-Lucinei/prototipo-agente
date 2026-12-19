"""Experiência visual da CLI Kodama Forest (stdlib apenas).

Princípios:
- cores ANSI só em TTY, nunca com NO_COLOR/--no-color/TERM=dumb;
- nenhuma telemetria inventada: servidor é sondado de verdade (loopback) e
  uso/cotas vêm do UsageStore/QuotaLimits reais quando existirem;
- helpers puros/renderizadores para banner, prompt de aprovação, tabela de
  status, spinner e rodapé de atalhos.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
from typing import Any, Callable, Iterable, TextIO

# Paleta Kodama Forest: verde-musgo/sálvia/terrosos sobre carvão-floresta.
HEX_COLORS: dict[str, str] = {
    "primary": "#144227",
    "moss": "#2E5E3B",
    "sage": "#9BB59A",
    "cream": "#F3EBDD",
    "earth": "#B08968",
    "bg": "#131411",
    "danger": "#C97B63",
    "warn": "#D9A441",
}


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


ANSI_COLORS: dict[str, str] = {
    name: f"\x1b[38;2;{r};{g};{b}m"
    for name, (r, g, b) in ((n, _hex_to_rgb(h)) for n, h in HEX_COLORS.items())
}
ANSI_RESET = "\x1b[0m"


class Colors:
    """Paleta com degradação graciosa (sem ANSI quando desabilitada)."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = bool(enabled)

    @classmethod
    def detect(cls, stream: TextIO | None = None, *, no_color: bool = False,
               env: dict[str, str] | None = None) -> "Colors":
        stream = stream if stream is not None else sys.stdout
        env = os.environ if env is None else env
        try:
            is_tty = bool(stream.isatty())
        except Exception:
            is_tty = False
        enabled = (
            is_tty
            and not no_color
            and "NO_COLOR" not in env
            and env.get("TERM") != "dumb"
        )
        return cls(enabled)

    def paint(self, text: str, color: str = "cream") -> str:
        if not self.enabled:
            return text
        code = ANSI_COLORS.get(color, ANSI_COLORS["cream"])
        return f"{code}{text}{ANSI_RESET}"

    def bold(self, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[1m{text}\x1b[0m"


def render_banner(
    *,
    colors: Colors | None = None,
    brain: str = "opencode",
    mode: str = "approve_writes",
    server: str = "offline",
    server_addr: str = "127.0.0.1:8765",
    home: str | None = None,
) -> str:
    """Banner inicial dos comandos interativos (chat/tool-task)."""
    c = colors or Colors(False)
    logo = [
        r"    .-~~~-.",
        r"   (  o o  )",
        r"    `-.__.-'",
    ]
    lines: list[str] = []
    for line in logo:
        lines.append("  " + c.paint(line, "moss"))
    lines.append("  " + c.bold(c.paint("Kodama CLI", "cream")))
    lines.append("  " + c.paint(f"Cérebro: {brain}  ·  Modo: {mode}", "sage"))
    server_color = "moss" if server == "online" else "earth"
    lines.append(
        "  " + c.paint(f"Servidor: {server} ({server_addr})", server_color)
    )
    if home:
        lines.append("  " + c.paint(f"Casa: {home}", "sage"))
    return "\n".join(lines)


def render_footer(*, colors: Colors | None = None) -> str:
    """Rodapé de atalhos dos modos interativos."""
    c = colors or Colors(False)
    return c.paint(
        "Atalhos: [a]provar  [r]ejeitar  [s]empre permitir  ·  /help comandos  ·  "
        "↑↓ histórico  ·  Ctrl+C/Ctrl+D sair",
        "sage",
    )


def render_slash_help(*, colors: Colors | None = None) -> str:
    """Texto do /help listando comandos disponíveis."""
    c = colors or Colors(False)
    lines = [
        c.bold(c.paint("Kodama CLI — comandos", "cream")),
        f"  {c.paint('/help', 'moss')}             mostra esta ajuda",
        f"  {c.paint('/status', 'moss')}           mostra o estado do agente",
        f"  {c.paint('/ferramentas', 'moss')}      lista as ferramentas e classes A/B/C",
        f"  {c.paint('/tarefa <texto>', 'moss')}    executa tarefa com ferramentas (aprovação [a]/[r]/[s])",
        f"  {c.paint('/lembrar <texto>', 'moss')}   guarda nota na memória diária",
        f"  {c.paint('/memoria <termo>', 'moss')}   busca na memória",
        f"  {c.paint('/shell <cmd>', 'moss')}       executa comando permitido (requer --allow-shell)",
        f"  {c.paint('/nova', 'moss')}             começa uma nova sessão",
        f"  {c.paint('/sair', 'moss')}             sai do modo interativo (Ctrl+C/Ctrl+D também)",
        "  Sem comando de barra, a mensagem é conversa na sessão atual.",
    ]
    return "\n".join(lines)


def format_bar(used: int, limit: int, width: int = 10) -> str:
    """Barra ASCII de uso/cota: [###-------] 30%."""
    if limit <= 0:
        filled = width
        pct = 100
    else:
        ratio = max(0.0, min(1.0, used / limit))
        filled = int(round(ratio * width))
        pct = max(0, min(100, int(used * 100 / limit)))
    bar = "#" * filled + "-" * (width - filled)
    return f"[{bar}] {pct}%"


_QUOTA_KEYS = [
    ("tool_calls_per_day", "chamadas de ferramenta/dia", "today", "tool_calls"),
    ("tool_calls_total", "chamadas de ferramenta (total)", "totals", "tool_calls"),
    ("chat_requests_per_day", "requisições de chat/dia", "today", "chat_requests"),
    ("tokens_total", "tokens (total)", "totals", "tokens_total"),
    ("duration_ms_per_day", "duração/dia (ms)", "today", "duration_ms"),
]


def _quota_get(quotas: Any, key: str):
    if quotas is None:
        return None
    if isinstance(quotas, dict):
        return quotas.get(key)
    return getattr(quotas, key, None)


def render_usage(usage: dict[str, Any] | None, quotas: Any = None,
                 *, colors: Colors | None = None) -> str:
    """Seção de uso/cotas reais. Nunca estima limites ou telemetria."""
    c = colors or Colors(False)
    if not usage:
        return ""
    totals = usage.get("totals") or {}
    today = usage.get("today") or {}
    lines: list[str] = []
    quota_lines: list[str] = []
    for key, label, section, field in _QUOTA_KEYS:
        limit = _quota_get(quotas, key)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            continue
        src = today if section == "today" else totals
        used = int(src.get(field, 0) or 0)
        quota_lines.append(
            f"  {label:<30} {used}/{limit}  {format_bar(used, limit)}"
        )
    if quota_lines:
        lines.append("  " + c.bold(c.paint("Uso e cotas reais", "cream")))
        lines.extend(c.paint(line, "cream") for line in quota_lines)
        return "\n".join(lines)
    events = int(usage.get("events", 0) or 0)
    if events <= 0:
        lines.append("  " + c.paint("Uso real: sem eventos registrados", "sage"))
        return "\n".join(lines)
    lines.append("  " + c.bold(c.paint("Uso real registrado", "cream")))
    lines.append(c.paint(
        f"  chamadas de ferramenta: hoje={today.get('tool_calls', 0)} total={totals.get('tool_calls', 0)}",
        "cream",
    ))
    lines.append(c.paint(
        f"  requisições de chat:    hoje={today.get('chat_requests', 0)} total={totals.get('chat_requests', 0)}",
        "cream",
    ))
    if usage.get("tokens_measured"):
        lines.append(c.paint(
            f"  tokens:                 total={totals.get('tokens_total', 0)}",
            "cream",
        ))
    return "\n".join(lines)


def render_status(
    status: dict[str, Any],
    *,
    colors: Colors | None = None,
    server: str | None = None,
    server_addr: str = "127.0.0.1:8765",
    usage: dict[str, Any] | None = None,
    quotas: Any = None,
) -> str:
    """Tabela alinhada do `kodama status` (TTY)."""
    c = colors or Colors(False)
    tools = status.get("tools") or []
    sessions = status.get("sessions_loaded") or []
    if isinstance(sessions, list):
        sessions_text = ", ".join(str(s) for s in sessions) if sessions else "nenhuma"
    else:
        sessions_text = str(sessions)
    if server is None:
        server = str(status.get("server") or "desconhecido")
    if server in ("online", "offline"):
        server_text = f"{server} ({server_addr})"
    else:
        server_text = server
    mode = status.get("tool_mode") or status.get("mode") or "—"
    rows = [
        ("Agente", str(status.get("agent", "—"))),
        ("Cérebro", str(status.get("brain", "—"))),
        ("Modo", str(mode)),
        ("Ferramentas", f"{len(tools)} registradas"),
        ("Sessões", sessions_text),
        ("Servidor", server_text),
    ]
    label_w = max(len(label) for label, _ in rows)
    value_w = max(len(value) for _, value in rows)
    inner = label_w + 3 + value_w
    border = "+" + "-" * (inner + 2) + "+"
    out = [
        c.paint(border, "sage"),
        "| " + c.bold(c.paint("Kodama Forest — status".ljust(inner), "cream")) + " " + c.paint("|", "sage"),
        c.paint(border, "sage"),
    ]
    for label, value in rows:
        left = c.paint(label.ljust(label_w), "sage")
        sep = c.paint(" | ", "moss")
        right = c.paint(value.ljust(value_w), "cream")
        out.append(c.paint("|", "sage") + " " + left + sep + right + " " + c.paint("|", "sage"))
    out.append(c.paint(border, "sage"))
    usage_text = render_usage(usage, quotas, colors=c)
    if usage_text:
        out.append(usage_text)
    return "\n".join(out)


def _summarize_args(args_summary: Any) -> str:
    if not isinstance(args_summary, dict) or not args_summary:
        return ""
    parts = []
    for key, value in args_summary.items():
        if isinstance(value, dict) and "sha256" in value:
            parts.append(f"{key}=sha256:{str(value['sha256'])[:12]}… (len={value.get('len', '?')})")
        elif isinstance(value, dict) and "items" in value:
            parts.append(f"{key}={' '.join(str(i) for i in value['items'])}")
        elif isinstance(value, list):
            parts.append(f"{key}={' '.join(str(i) for i in value)}")
        else:
            parts.append(f"{key}={value}")
    return ", ".join(parts)


def _approval_target(req: dict[str, Any]) -> str:
    if req.get("path"):
        return f"arquivo {req['path']}"
    command = req.get("command")
    if isinstance(command, str) and command.strip():
        return f"comando {command}"
    argv = req.get("argv")
    if isinstance(argv, list) and argv:
        return "comando " + " ".join(str(a) for a in argv)
    summary = _summarize_args(req.get("args_summary"))
    if summary:
        return summary
    return "(alvo não especificado)"


def render_approval_prompt(
    req: dict[str, Any],
    *,
    colors: Colors | None = None,
    diff: str | None = None,
) -> str:
    """Bloco de aprovação de ferramenta no formato Kodama Forest."""
    c = colors or Colors(False)
    tool = req.get("tool") or req.get("action") or "desconhecida"
    action_class = str(req.get("action_class") or req.get("class") or "?")
    risk_level = {"A": "baixo", "B": "moderado", "C": "alto"}.get(action_class, "desconhecido")
    reason = req.get("reason") or "requer aprovação explícita"
    sensitivity = " · caminho sensível" if req.get("sensitive") else ""
    target = _approval_target(req)
    diff_text = diff if diff is not None else (req.get("diff") or req.get("diff_summary"))
    lines: list[tuple[str, str]] = [
        (f"Ferramenta: {tool}", "cream"),
        (f"Alvo: {target}", "cream"),
        (f"Risco: {risk_level.upper()} (classe {action_class}){sensitivity} — {reason}", "warn"),
    ]
    if isinstance(diff_text, str) and diff_text.strip():
        lines.append(("Diff resumido:", "sage"))
        diff_lines = diff_text.strip().splitlines()[:8]
        for dline in diff_lines:
            lines.append((f"  {dline[:72]}", "cream"))
        if len(diff_text.strip().splitlines()) > 8:
            lines.append(("  … (diff truncado)", "sage"))
    lines.append((
        "Escopo: somente esta ação/alvo; aprovação explícita auditada. Política A/B/C inalterada.",
        "sage",
    ))
    lines.append(("[a]provar  [r]ejeitar  [s]empre permitir", "moss"))
    inner = max(len(text) for text, _ in lines) + 2
    border = "+" + "-" * inner + "+"
    out = [c.paint(border, "sage")]
    for text, color in lines:
        padded = " " + text.ljust(inner - 2) + " "
        out.append(c.paint("|", "sage") + c.paint(padded, color) + c.paint("|", "sage"))
    out.append(c.paint(border, "sage"))
    return "\n".join(out)


_CHOICES = {
    "a": "a", "aprovar": "a", "aprova": "a", "y": "a", "yes": "a", "sim": "a",
    "r": "r", "rejeitar": "r", "rejeita": "r", "n": "r", "no": "r", "nao": "r", "não": "r",
}


def normalize_choice(raw: str) -> str | None:
    """Normaliza a resposta do prompt: 'a', 'r' ou 's' (sempre permitir)."""
    key = (raw or "").strip().lower()
    if key in ("s", "sempre", "always"):
        return "s"
    return _CHOICES.get(key)


def ask_approval(
    req: dict[str, Any],
    *,
    colors: Colors | None = None,
    output: TextIO | None = None,
    read_line: Callable[[str], str] | None = None,
    diff: str | None = None,
) -> str:
    """Exibe o prompt e lê a decisão. EOF/Ctrl+C => rejeitar (seguro)."""
    output = output if output is not None else sys.stdout

    def _default_read_line(prompt: str) -> str:
        output.write(prompt)
        output.flush()
        line = sys.stdin.readline()
        if line == "":
            raise EOFError
        return line

    reader = read_line or _default_read_line
    output.write(render_approval_prompt(req, colors=colors, diff=diff) + "\n")
    output.flush()
    while True:
        try:
            raw = reader("Decisão [a/r/s]: ")
        except (EOFError, KeyboardInterrupt):
            return "r"
        if raw == "" or not str(raw).strip():
            return "r"
        choice = normalize_choice(raw)
        if choice is not None:
            return choice
        output.write("Opção inválida. Use a (aprovar), r (rejeitar) ou s (sempre permitir).\n")
        output.flush()


class Spinner:
    """Spinner simples na espera do cérebro; no-op em stream não-TTY."""

    FRAMES = ("|", "/", "-", "\\")

    def __init__(self, stream: TextIO | None = None, *, enabled: bool | None = None,
                 message: str = "pensando...", interval: float = 0.1) -> None:
        self.stream = stream if stream is not None else sys.stderr
        if enabled is None:
            try:
                enabled = bool(self.stream.isatty())
            except Exception:
                enabled = False
        self.enabled = bool(enabled)
        self.message = message
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_len = 0
        self._lock = threading.Lock()

    def _write_frame(self, frame: str) -> None:
        if not self.enabled:
            return
        text = f"\r{frame} {self.message}"
        with self._lock:
            try:
                self.stream.write(text)
                self.stream.flush()
            except Exception:
                return
            self._last_len = len(text) - 1  # desconsidera o \r

    def _clear(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            try:
                if self._last_len:
                    self.stream.write("\r" + " " * self._last_len + "\r")
                    self.stream.flush()
            except Exception:
                pass
            self._last_len = 0

    def _run(self) -> None:
        idx = 0
        while not self._stop.is_set():
            self._write_frame(self.FRAMES[idx % len(self.FRAMES)])
            idx += 1
            self._stop.wait(self.interval)

    def start(self) -> "Spinner":
        if self.enabled and (self._thread is None or not self._thread.is_alive()):
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        if not self.enabled:
            return
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None
        self._clear()

    def pause(self) -> None:
        self.stop()

    def resume(self) -> None:
        if self.enabled:
            self.start()

    def __enter__(self) -> "Spinner":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


def probe_server(host: str = "127.0.0.1", port: int = 8765,
                 timeout: float = 0.15) -> bool:
    """Sonda real (TCP loopback) para saber se o servidor local está online."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def server_endpoint(env: dict[str, str] | None = None) -> tuple[str, int]:
    """Host/porta locais configuráveis por ambiente (padrão 127.0.0.1:8765)."""
    env = os.environ if env is None else env
    host = env.get("KODAMA_SERVER_HOST", "127.0.0.1")
    raw_port = env.get("KODAMA_SERVER_PORT", "8765")
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        port = 8765
    return host, port


def iter_plain_lines(text: str) -> Iterable[str]:
    """Helper de diagnóstico: linhas sem escapes ANSI (uso em testes)."""
    import re
    return (re.sub(r"\x1b\[[0-9;]*m", "", line) for line in text.splitlines())
