"""Fase 1 — cérebro honesto: stdin, fail-fast de cota, deadline, kill de grupo, doctor.

Causa-raiz provada: `opencode run` lê stdin até EOF quando não é TTY;
chamar sem fechar stdin pendura até o timeout. Prompt vai por stdin
(pipe fechado após a escrita), fora da linha de comando.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.model import (
    BrainQuotaExhausted,
    BrainTimeout,
    BrainUnavailable,
    OpenCodeBrain,
    doctor,
    is_quota_error,
)

FAKE = """#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
mode = os.environ.get("FAKE_MODE", "ok")
if args == ["--version"]:
    print("opencode v2.5.1")
elif args == ["models"]:
    print("opencode/iceman-free")
elif args == ["auth", "list"]:
    print("opencode (oauth)")
elif args and args[0] == "run":
    prompt = sys.stdin.read()
    counter = os.environ.get("FAKE_COUNTER")
    if counter:
        with open(counter, "a") as fh:
            fh.write("run\\n")
    if mode == "quota":
        print(json.dumps({"type": "error", "error": {
            "message": "provider.free-limit: Free usage limit reached"}}))
    elif mode == "hang":
        time.sleep(60)
    elif mode == "spawn_child":
        import subprocess
        child = subprocess.Popen(["sleep", "60"])
        with open(os.environ["FAKE_CHILD_PID"], "w") as fh:
            fh.write(str(child.pid))
        time.sleep(60)
    elif mode == "echo_prompt":
        print(json.dumps({"type": "text", "sessionID": "ses_1",
                          "part": {"type": "text", "text": "PROMPT:" + prompt}}))
    else:
        print(json.dumps({"type": "text", "sessionID": "ses_1",
                          "part": {"type": "text", "text": "OK"}}))
else:
    raise SystemExit(2)
"""


def make_fake(directory: Path) -> Path:
    fake = directory / "opencode"
    fake.write_text(FAKE, encoding="utf-8")
    fake.chmod(0o755)
    return fake


class StdinTests(unittest.TestCase):
    def test_prompt_goes_via_stdin_not_argv(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake(Path(tmp))
            brain = OpenCodeBrain(Path(tmp), binary=str(fake),
                                  env_overrides={"FAKE_MODE": "echo_prompt"})
            out = brain.complete("ctx", [{"role": "user", "content": "segredo-xyz"}],
                                 "Kodama")
            self.assertIn("segredo-xyz", out)
            command = brain.build_command("segredo-xyz", None)
            self.assertNotIn("segredo-xyz", command)

    def test_open_pipe_stdin_does_not_hang(self):
        # Regressão da causa-raiz: stdin do processo pai é pipe aberto;
        # a chamada do cérebro não pode herdar esse stdin.
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake(Path(tmp))
            brain = OpenCodeBrain(Path(tmp), binary=str(fake), timeout=10)
            read_fd, write_fd = os.pipe()
            old_stdin = os.dup(0)
            try:
                os.dup2(read_fd, 0)
                started = time.monotonic()
                out = brain.complete("ctx", [{"role": "user", "content": "oi"}],
                                     "Kodama")
                elapsed = time.monotonic() - started
            finally:
                os.dup2(old_stdin, 0)
                os.close(old_stdin)
                os.close(read_fd)
                os.close(write_fd)
            self.assertEqual(out, "OK")
            self.assertLess(elapsed, 8)


class QuotaFailFastTests(unittest.TestCase):
    def test_is_quota_error_patterns(self):
        self.assertTrue(is_quota_error("provider.free-limit: x"))
        self.assertTrue(is_quota_error("Free usage limit reached"))
        self.assertTrue(is_quota_error("free_limit"))
        self.assertTrue(is_quota_error("429 quota exceeded"))
        self.assertFalse(is_quota_error("connection reset"))
        self.assertFalse(is_quota_error(""))

    def test_quota_fails_fast_without_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake(home)
            counter = home / "counter.txt"
            brain = OpenCodeBrain(
                home, binary=str(fake), timeout=10,
                models=["m1", "m2", "m3"],
                env_overrides={"FAKE_MODE": "quota",
                               "FAKE_COUNTER": str(counter)})
            started = time.monotonic()
            with self.assertRaises(BrainQuotaExhausted):
                brain.complete("ctx", [{"role": "user", "content": "oi"}], "Kodama")
            self.assertLess(time.monotonic() - started, 8)
            runs = counter.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(runs), 1, "cota da conta não rotaciona modelos")

    def test_quota_is_brain_unavailable_subclass(self):
        self.assertTrue(issubclass(BrainQuotaExhausted, BrainUnavailable))
        self.assertTrue(issubclass(BrainTimeout, BrainUnavailable))


class DeadlineTests(unittest.TestCase):
    def test_global_deadline_bounds_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake(home)
            brain = OpenCodeBrain(
                home, binary=str(fake), timeout=30, deadline=3,
                models=["m1", "m2", "m3"],
                env_overrides={"FAKE_MODE": "hang"})
            started = time.monotonic()
            with self.assertRaises(BrainTimeout):
                brain.complete("ctx", [{"role": "user", "content": "oi"}], "Kodama")
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 8, f"deadline global estourou: {elapsed:.1f}s")

    def test_attempt_timeout_is_typed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake(home)
            brain = OpenCodeBrain(home, binary=str(fake), timeout=2,
                                  env_overrides={"FAKE_MODE": "hang"})
            with self.assertRaises(BrainTimeout):
                brain.complete("ctx", [{"role": "user", "content": "oi"}], "Kodama")


class ProcessGroupTests(unittest.TestCase):
    def test_timeout_kills_whole_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake(home)
            pid_file = home / "child.pid"
            brain = OpenCodeBrain(
                home, binary=str(fake), timeout=2,
                env_overrides={"FAKE_MODE": "spawn_child",
                               "FAKE_CHILD_PID": str(pid_file)})
            with self.assertRaises(BrainTimeout):
                brain.complete("ctx", [{"role": "user", "content": "oi"}], "Kodama")
            child_pid = int(pid_file.read_text(encoding="utf-8"))
            deadline = time.monotonic() + 5
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.1)
            self.assertFalse(alive, "neto órfão sobreviveu ao timeout")

    def test_spawn_oserror_becomes_typed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake(home)
            brain = OpenCodeBrain(home, binary=str(fake))
            with mock.patch("prototype_agent.model.subprocess.Popen",
                            side_effect=OSError("sem exec")):
                with self.assertRaises(BrainUnavailable):
                    brain.complete("ctx", [{"role": "user", "content": "oi"}],
                                   "Kodama")


class ObservabilityTests(unittest.TestCase):
    def test_attempt_start_is_logged_without_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake(home)
            brain = OpenCodeBrain(home, binary=str(fake), timeout=2,
                                  env_overrides={"FAKE_MODE": "hang"})
            with self.assertRaises(BrainTimeout):
                brain.complete("ctx", [{"role": "user", "content": "segredo-abc"}],
                               "Kodama")
            raw = (home / "state" / "brain-log.jsonl").read_text(encoding="utf-8")
            entries = [json.loads(line) for line in raw.splitlines()]
            outcomes = [e["outcome"] for e in entries]
            self.assertIn("started", outcomes)
            self.assertIn("timeout", outcomes)
            self.assertNotIn("segredo-abc", raw)


class DoctorTests(unittest.TestCase):
    def test_doctor_ready_only_when_probe_responds(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake(Path(tmp))
            report = doctor(binary=str(fake), probe_timeout=10)
            self.assertTrue(report["probe"]["ok"], report)
            self.assertTrue(report["ready"], report)

    def test_doctor_not_ready_when_probe_hangs(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake(Path(tmp))
            with mock.patch.dict("os.environ", {"FAKE_MODE": "hang"}):
                report = doctor(binary=str(fake), probe_timeout=2)
            self.assertFalse(report["probe"]["ok"])
            self.assertIn("timeout", report["probe"]["error"].lower())
            self.assertFalse(report["ready"])

    def test_doctor_not_ready_on_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake(Path(tmp))
            with mock.patch.dict("os.environ", {"FAKE_MODE": "quota"}):
                report = doctor(binary=str(fake), probe_timeout=10)
            self.assertFalse(report["probe"]["ok"])
            self.assertEqual(report["probe"]["error_code"], "quota_exhausted")
            self.assertFalse(report["ready"])


if __name__ == "__main__":
    unittest.main()
