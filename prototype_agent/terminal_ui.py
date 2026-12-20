"""Experiência visual da CLI Kodama Forest (stdlib apenas).

Fiel ao mockup Stitch "Kodama — CLI Terminal": banner em caixa com borda
arredondada, selo "kodama" nas respostas, caixa de aprovação com selo de
risco e diff colorido, status em tabela alinhada e rodapé de atalhos.

Princípios:
- cores ANSI só em TTY, nunca com NO_COLOR/--no-color/TERM=dumb;
- contraste real: a paleta é adaptativa (tema escuro/claro detectado por
  KODAMA_THEME ou COLORFGBG) e toda cor de texto tem contraste >= 4.5:1
  sobre o fundo do tema — nada de verde-musgo escuro sobre carvão;
- prompt do readline com marcadores \\001/\\002 em volta dos escapes ANSI,
  para o readline calcular a largura certa e não redesenhar o ❯ em cascata;
- nenhuma telemetria inventada: servidor é sondado de verdade (loopback) e
  uso/cotas vêm do UsageStore/QuotaLimits reais quando existirem.
"""
from __future__ import annotations

import os
import re
import socket
import sys
import threading
import unicodedata
from datetime import datetime
from typing import Any, Callable, Iterable, TextIO

# Versão real do pacote (tag v1.0.0 do repositório).
VERSION = "1.0.0"

# Paleta de marca Kodama Forest (referência do design system).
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

# Paletas de TEXTO por tema, todas com contraste >= 4.5:1 sobre o fundo
# (escuro #131411 / claro #FBF9F4). Os nomes semânticos são os mesmos;
# só o tom muda para continuar legível nos dois fundos.
THEME_COLORS: dict[str, dict[str, str]] = {
    "dark": {
        "primary": "#8FD0A0",
        "moss": "#8FD0A0",
        "sage": "#B7CDB4",
        "cream": "#F3EBDD",
        "earth": "#D8B48F",
        "bg": "#131411",
        "danger": "#F0A58E",
        "warn": "#EBC06A",
        "diff_add": "#8FD0A0",
        "diff_del": "#F0A58E",
    },
    "light": {
        "primary": "#144227",
        "moss": "#1E5631",
        "sage": "#3E6B4F",
        "cream": "#243B2A",
        "earth": "#7A4E26",
        "bg": "#FBF9F4",
        "danger": "#A33B32",
        "warn": "#7A5200",
        "diff_add": "#1E6B3A",
        "diff_del": "#A33B32",
    },
}
THEME_BG = {"dark": "#131411", "light": "#FBF9F4"}


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _ansi_fg(hex_color: str) -> str:
    r, g, b = _hex_to_rgb(hex_color)
    return f"\x1b[38;2;{r};{g};{b}m"


def _ansi_bg(hex_color: str) -> str:
    r, g, b = _hex_to_rgb(hex_color)
    return f"\x1b[48;2;{r};{g};{b}m"


ANSI_COLORS: dict[str, str] = {
    name: _ansi_fg(h) for name, h in HEX_COLORS.items()
}
ANSI_RESET = "\x1b[0m"

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m|[\x01\x02]")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def visible_width(text: str) -> int:
    """Largura visível no terminal (sem ANSI; leste-asiático largo = 2)."""
    width = 0
    for ch in strip_ansi(text):
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _luminance(hex_color: str) -> float:
    channels = []
    for value in _hex_to_rgb(hex_color):
        c = value / 255.0
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: str, bg: str) -> float:
    la, lb = _luminance(fg), _luminance(bg)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def detect_theme(env: dict[str, str] | None = None) -> str:
    """Tema do terminal: KODAMA_THEME > COLORFGBG > escuro (mockup)."""
    env = os.environ if env is None else env
    theme = (env.get("KODAMA_THEME") or "").strip().lower()
    if theme in ("light", "claro"):
        return "light"
    if theme in ("dark", "escuro"):
        return "dark"
    colorfgbg = env.get("COLORFGBG") or ""
    parts = colorfgbg.split(";")
    if parts and parts[-1].strip().isdigit():
        bg = int(parts[-1].strip())
        if bg in (7, 15):
            return "light"
    return "dark"


class Colors:
    """Paleta adaptativa com degradação graciosa (sem ANSI se desabilitada)."""

    def __init__(self, enabled: bool = False, theme: str = "dark") -> None:
        self.enabled = bool(enabled)
        self.theme = theme if theme in THEME_COLORS else "dark"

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
        return cls(enabled, theme=detect_theme(env))

    def hex(self, color: str) -> str:
        return THEME_COLORS[self.theme].get(color, THEME_COLORS[self.theme]["cream"])

    def paint(self, text: str, color: str = "cream") -> str:
        if not self.enabled:
            return text
        return f"{_ansi_fg(self.hex(color))}{text}{ANSI_RESET}"

    def paint_bg(self, text: str, bg: str = "moss", fg: str = "#F3EBDD") -> str:
        """Selo com fundo (ex.: 'kodama'); fg claro sobre verde nos 2 temas."""
        if not self.enabled:
            return text
        bg_hex = "#2E5E3B" if bg == "moss" else self.hex(bg)
        return f"{_ansi_bg(bg_hex)}{_ansi_fg(fg)}{text}{ANSI_RESET}"

    def bold(self, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[1m{text}\x1b[0m"

    def prompt(self, text: str, color: str = "moss") -> str:
        """Prompt para input()/readline.

        Os escapes ANSI vão entre \\001 e \\002 (marcadores de largura zero
        do readline). Sem isso o readline conta os bytes do escape como
        colunas, erra a largura do prompt e redesenha o ❯ em cascata a
        cada tecla/redimensionamento — o defeito visto na captura.
        """
        if not self.enabled:
            return text
        return f"\x01{_ansi_fg(self.hex(color))}\x02{text}\x01{ANSI_RESET}\x02"


# ---------------------------------------------------------------- caixas

def _box(rows: list[tuple[str, str | None]], colors: Colors,
         width: int | None = None, border_color: str = "sage") -> str:
    """Caixa com borda arredondada ╭─╮│╰─╯.

    rows: (texto já pintado ou puro, texto à direita já pintado ou None).
    Linhas divisórias: texto == "\\x00div" desenha ├─┤.
    """
    plain_widths = []
    for left, right in rows:
        if left == "\x00div":
            continue
        w = visible_width(left)
        if right:
            w += 2 + visible_width(right)
        plain_widths.append(w)
    inner = width if width is not None else max(plain_widths, default=0)
    inner = max(inner, 10)
    top = "╭" + "─" * (inner + 2) + "╮"
    bottom = "╰" + "─" * (inner + 2) + "╯"
    out = [colors.paint(top, border_color)]
    for left, right in rows:
        if left == "\x00div":
            out.append(colors.paint("├" + "─" * (inner + 2) + "┤", border_color))
            continue
        if right:
            gap = inner - visible_width(left) - visible_width(right)
            content = left + " " * max(gap, 1) + right
        else:
            content = left + " " * max(inner - visible_width(left), 0)
        out.append(
            colors.paint("│", border_color) + " " + content + " "
            + colors.paint("│", border_color)
        )
    out.append(colors.paint(bottom, border_color))
    return "\n".join(out)


def render_banner(
    *,
    colors: Colors | None = None,
    brain: str = "opencode",
    mode: str = "approve_writes",
    server: str = "offline",
    server_addr: str = "127.0.0.1:8765",
    home: str | None = None,
    version: str = VERSION,
) -> str:
    """Banner em caixa, fiel ao mockup: logo + título + subtítulo + estado."""
    c = colors or Colors(False)
    logo = [
        r"  .-~~~-.",
        r" (  o o  )",
        r"  `-.__.-'",
    ]
    title = c.bold(c.paint("Kodama CLI", "cream")) + "  " + c.paint(f"v{version}", "sage")
    subtitle = c.paint(
        "Assistente pessoal local · calmo, privado e orientado a ferramentas",
        "sage")
    server_dot = "●" if server == "online" else "○"
    server_color = "moss" if server == "online" else "earth"
    state = (
        c.paint(f"Cérebro: {brain}", "cream")
        + c.paint("  ·  ", "sage")
        + c.paint(f"Modo: {mode}", "cream")
    )
    server_line = c.paint(
        f"Servidor: {server_dot} {server} ({server_addr})", server_color)
    rows: list[tuple[str, str | None]] = [
        (c.paint(logo[0], "moss") + "   " + title, None),
        (c.paint(logo[1], "moss"), None),
        (c.paint(logo[2], "moss"), None),
        (subtitle, None),
        ("\x00div", None),
        (state, None),
        (server_line, None),
    ]
    if home:
        rows.append((c.paint(f"Casa: {home}", "sage"), None))
    return _box(rows, c)


def render_reply(text: str, *, colors: Colors | None = None,
                 when: datetime | None = None) -> str:
    """Resposta do agente com selo verde 'kodama' + hora, bullets •."""
    c = colors or Colors(False)
    when = when or datetime.now()
    badge = c.paint_bg(" kodama ", "moss")
    header = badge + " " + c.paint(when.strftime("%H:%M"), "sage")
    lines = [header]
    for raw in (text or "").splitlines() or [""]:
        stripped = raw.lstrip()
        if stripped.startswith(("- ", "* ", "• ")):
            indent = raw[: len(raw) - len(stripped)]
            lines.append(
                indent + c.paint("•", "moss") + " "
                + c.paint(stripped[2:], "cream"))
        else:
            lines.append(c.paint(raw, "cream") if raw else "")
    return "\n".join(lines)


def render_footer(*, colors: Colors | None = None) -> str:
    """Rodapé de atalhos dos modos interativos."""
    c = colors or Colors(False)
    return c.paint(
        "Ctrl+C sair  ·  /help comandos  ·  ↑↓ histórico  ·  "
        "[a]provar [r]ejeitar [s]empre permitir",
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
    bar = "█" * filled + "░" * (width - filled)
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
    """Tabela alinhada do `kodama status` em caixa arredondada (TTY)."""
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
        dot = "●" if server == "online" else "○"
        server_text = f"{dot} {server} ({server_addr})"
    else:
        server_text = server
    mode = status.get("tool_mode") or status.get("mode") or "—"
    rows_data = [
        ("Agente", str(status.get("agent", "—"))),
        ("Cérebro", str(status.get("brain", "—"))),
        ("Modo", str(mode)),
        ("Ferramentas", f"{len(tools)} registradas"),
        ("Sessões", sessions_text),
        ("Servidor", server_text),
    ]
    label_w = max(len(label) for label, _ in rows_data)
    rows: list[tuple[str, str | None]] = [
        (c.bold(c.paint("Kodama Forest — status", "cream")), None),
        ("\x00div", None),
    ]
    for label, value in rows_data:
        value_color = "moss" if label == "Servidor" and server == "online" else "cream"
        rows.append((
            c.paint(label.ljust(label_w), "sage") + "  "
            + c.paint(value, value_color),
            None,
        ))
    out = _box(rows, c)
    usage_text = render_usage(usage, quotas, colors=c)
    if usage_text:
        out += "\n" + usage_text
    return out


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
    """Caixa de aprovação fiel ao mockup: ⚠ título, selo de risco, diff."""
    c = colors or Colors(False)
    tool = req.get("tool") or req.get("action") or "desconhecida"
    action_class = str(req.get("action_class") or req.get("class") or "?")
    risk_level = {"A": "baixo", "B": "moderado", "C": "alto"}.get(
        action_class, "desconhecido")
    reason = req.get("reason") or "requer aprovação explícita"
    sensitivity = " · caminho sensível" if req.get("sensitive") else ""
    target = _approval_target(req)
    diff_text = diff if diff is not None else (req.get("diff") or req.get("diff_summary"))

    if req.get("path"):
        title = f"⚠ Kodama quer executar {tool} em {req['path']}"
    else:
        title = f"⚠ Kodama quer executar {tool}"
    risk_badge = c.paint(f"risco: {risk_level}", "warn")
    rows: list[tuple[str, str | None]] = [
        (c.bold(c.paint(title, "warn")), risk_badge),
        (c.paint(f"Ferramenta: {tool}", "cream"), None),
        (c.paint(f"Alvo: {target}", "cream"), None),
        (c.paint(
            f"Risco: {risk_level.upper()} (classe {action_class})"
            f"{sensitivity} — {reason}", "warn"), None),
    ]
    if isinstance(diff_text, str) and diff_text.strip():
        rows.append((c.paint("Diff resumido:", "sage"), None))
        diff_lines = diff_text.strip().splitlines()[:8]
        for dline in diff_lines:
            text = f"  {dline[:72]}"
            if dline.startswith("+") and not dline.startswith("+++"):
                color = "diff_add"
            elif dline.startswith("-") and not dline.startswith("---"):
                color = "diff_del"
            else:
                color = "sage"
            rows.append((c.paint(text, color), None))
        if len(diff_text.strip().splitlines()) > 8:
            rows.append((c.paint("  … (diff truncado)", "sage"), None))
    rows.append((c.paint(
        "Escopo: somente esta ação/alvo; aprovação explícita auditada.", "sage"), None))
    rows.append((c.paint("Política A/B/C inalterada.", "sage"), None))
    rows.append((
        c.paint("[a]provar", "moss") + "  "
        + c.paint("[r]ejeitar", "danger") + "  "
        + c.paint("[s]empre permitir", "sage"),
        None,
    ))
    return _box(rows, c, border_color="earth")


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
    """Exibe a caixa e lê a decisão. EOF/Ctrl+C => rejeitar (seguro)."""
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
    """Spinner 'pensando…' na espera do cérebro; no-op em não-TTY."""

    FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self, stream: TextIO | None = None, *, enabled: bool | None = None,
                 message: str = "pensando…", interval: float = 0.1,
                 colors: Colors | None = None) -> None:
        self.stream = stream if stream is not None else sys.stderr
        if enabled is None:
            try:
                enabled = bool(self.stream.isatty())
            except Exception:
                enabled = False
        self.enabled = bool(enabled)
        self.message = message
        self.interval = interval
        self.colors = colors
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_len = 0
        self._lock = threading.Lock()

    def _write_frame(self, frame: str) -> None:
        if not self.enabled:
            return
        plain = f"{frame} {self.message}"
        text = plain
        if self.colors is not None and self.colors.enabled:
            text = self.colors.paint(plain, "sage")
        with self._lock:
            try:
                self.stream.write("\r" + text)
                self.stream.flush()
            except Exception:
                return
            self._last_len = visible_width(plain)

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
    return (strip_ansi(line) for line in text.splitlines())
