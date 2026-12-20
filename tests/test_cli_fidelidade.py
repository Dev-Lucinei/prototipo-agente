"""Fidelidade da CLI ao mockup Stitch "Kodama — CLI Terminal".

Regressões da captura da usuária: banner apagado, linha do servidor
ilegível (verde escuro sobre carvão) e prompt ❯ repetido em cascata.
"""
from __future__ import annotations

import os
import pty
import select
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from prototype_agent import terminal_ui as ui

ROOT = Path(__file__).resolve().parents[1]


class ContrastTests(unittest.TestCase):
    def test_all_text_colors_readable_on_dark_and_light(self):
        for theme, palette in ui.THEME_COLORS.items():
            for name, hex_color in palette.items():
                if name == "bg":
                    continue
                ratio = ui.contrast_ratio(hex_color, ui.THEME_BG[theme])
                self.assertGreaterEqual(
                    ratio, 4.5, f"{theme}/{name} {hex_color} contraste {ratio:.2f}")

    def test_badge_contrast(self):
        self.assertGreaterEqual(ui.contrast_ratio("#F3EBDD", "#2E5E3B"), 4.5)

    def test_theme_detection(self):
        self.assertEqual(ui.detect_theme({}), "dark")
        self.assertEqual(ui.detect_theme({"KODAMA_THEME": "light"}), "light")
        self.assertEqual(ui.detect_theme({"KODAMA_THEME": "claro"}), "light")
        self.assertEqual(ui.detect_theme({"COLORFGBG": "0;15"}), "light")
        self.assertEqual(ui.detect_theme({"COLORFGBG": "15;0"}), "dark")
        light = ui.Colors(True, theme="light")
        self.assertIn("36;59;42", light.paint("x", "cream"))  # tinta escura


class BannerBoxTests(unittest.TestCase):
    def test_banner_rounded_box_title_subtitle_state(self):
        text = ui.render_banner(brain="opencode", mode="approve_writes",
                                server="online", server_addr="127.0.0.1:8765")
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("╭"))
        self.assertTrue(lines[-1].startswith("╰"))
        self.assertEqual(len({ui.visible_width(line) for line in lines}), 1)
        self.assertLessEqual(ui.visible_width(lines[0]), 80)
        for token in (".-~~~-.", "Kodama CLI", f"v{ui.VERSION}",
                      "Assistente pessoal local",
                      "Cérebro: opencode", "Modo: approve_writes",
                      "Servidor: ● online (127.0.0.1:8765)"):
            self.assertIn(token, text)
        self.assertNotIn("24ms", text)  # sem telemetria inventada
        self.assertNotIn("99", text)

    def test_banner_colored_logo_is_bright_on_dark(self):
        text = ui.render_banner(colors=ui.Colors(True), server="online")
        self.assertIn("\x1b[38;2;143;208;160m", text)  # verde-claro legível
        self.assertNotIn("\x1b[38;2;46;94;59m", text)  # musgo escuro banido


class PromptMarkerTests(unittest.TestCase):
    def test_prompt_wraps_ansi_in_readline_markers(self):
        prompt = ui.Colors(True).prompt("❯ ")
        self.assertTrue(prompt.startswith("\x01\x1b["))
        self.assertIn("\x02❯ \x01\x1b[0m\x02", prompt)
        self.assertEqual(ui.strip_ansi(prompt), "❯ ")
        self.assertEqual(ui.visible_width(prompt), 2)

    def test_prompt_plain_without_colors(self):
        self.assertEqual(ui.Colors(False).prompt("❯ "), "❯ ")


class ReplyBadgeTests(unittest.TestCase):
    def test_reply_badge_time_and_bullets(self):
        text = ui.render_reply("Resumo:\n- um\n* dois",
                               when=datetime(2026, 12, 18, 9, 14))
        lines = text.splitlines()
        self.assertIn("kodama", lines[0])
        self.assertIn("09:14", lines[0])
        self.assertIn("• um", text)
        self.assertIn("• dois", text)
        colored = ui.render_reply("oi", colors=ui.Colors(True))
        self.assertIn("\x1b[48;2;46;94;59m", colored)  # fundo do selo


class ApprovalBoxTests(unittest.TestCase):
    def test_approval_box_risk_badge_and_colored_diff(self):
        req = {"tool": "write_file", "path": "notas.md", "action_class": "B"}
        text = ui.render_approval_prompt(req, diff="@@ -1 +1 @@\n-velho\n+novo")
        self.assertIn("⚠ Kodama quer executar write_file em notas.md", text)
        self.assertIn("risco: moderado", text)
        self.assertTrue(text.splitlines()[0].startswith("╭"))
        self.assertEqual(
            len({ui.visible_width(line) for line in text.splitlines()}), 1)
        colored = ui.render_approval_prompt(
            req, colors=ui.Colors(True), diff="-velho\n+novo")
        self.assertIn("\x1b[38;2;240;165;142m", colored)  # diff_del legível
        self.assertIn("\x1b[38;2;143;208;160m", colored)  # diff_add legível


class StatusBoxTests(unittest.TestCase):
    def test_status_rounded_aligned_real_values(self):
        text = ui.render_status(
            {"agent": "Kodama", "brain": "opencode",
             "tool_mode": "approve_writes", "tools": ["t"] * 15,
             "sessions_loaded": ["default"]},
            server="online", server_addr="127.0.0.1:8765")
        self.assertTrue(text.splitlines()[0].startswith("╭"))
        self.assertEqual(
            len({ui.visible_width(line) for line in text.splitlines()}), 1)
        self.assertIn("Servidor", text)
        self.assertIn("● online (127.0.0.1:8765)", text)
        self.assertNotIn("99,98", text)


class PtyPromptTests(unittest.TestCase):
    def test_pty_prompt_appears_once_per_entry(self):
        master, slave = pty.openpty()
        # janela 100x40
        import fcntl
        import termios
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, TERM="xterm-256color")
            proc = subprocess.Popen(
                [sys.executable, "run.py", "--home", tmp, "--brain", "mock",
                 "repl"],
                cwd=ROOT, stdin=slave, stdout=slave, stderr=slave,
                env=env, close_fds=True)
            os.close(slave)
            transcript = b""

            def read_until(needle: bytes, timeout: float = 20.0) -> None:
                nonlocal transcript
                deadline = time.time() + timeout
                while needle not in transcript and time.time() < deadline:
                    ready, _, _ = select.select([master], [], [], 0.5)
                    if ready:
                        try:
                            chunk = os.read(master, 65536)
                        except OSError:
                            break
                        if not chunk:
                            break
                        transcript += chunk

            try:
                read_until("❯".encode())
                os.write(master, "/help\n".encode())
                read_until("/sair".encode())
                # espera o segundo prompt
                deadline = time.time() + 10
                while transcript.count("❯".encode()) < 2 and time.time() < deadline:
                    ready, _, _ = select.select([master], [], [], 0.5)
                    if ready:
                        try:
                            transcript += os.read(master, 65536)
                        except OSError:
                            break
                os.write(master, "/sair\n".encode())
                proc.wait(timeout=20)
                while True:
                    ready, _, _ = select.select([master], [], [], 0.5)
                    if not ready:
                        break
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    transcript += chunk
            finally:
                if proc.poll() is None:
                    proc.kill()
                os.close(master)
        text = transcript.decode("utf-8", "replace")
        self.assertEqual(proc.returncode, 0, text[-2000:])
        self.assertIn("Kodama CLI", ui.strip_ansi(text))
        # nada de cascata: no máximo o prompt inicial + um redesenho
        # do readline por entrada (/help e /sair); a cascata antiga
        # repetia o prompt a cada tecla/redesenho
        self.assertLessEqual(text.count("❯"), 4, text[-2000:])
        self.assertGreaterEqual(text.count("❯"), 2, text[-2000:])


if __name__ == "__main__":
    unittest.main()
