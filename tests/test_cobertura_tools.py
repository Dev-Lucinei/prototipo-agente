"""Cobertura das bordas de segurança, validação e handlers das ferramentas."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.tools import (
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolSpec,
    _Hunk,
    _apply_hunks,
    _atomic_write,
    _check_symlink_escape,
    _git_cmd,
    _is_env_secret_name,
    _kill_process_group,
    _norm_patch_path,
    _normalize_cwd,
    _parse_unified_patch,
    _redact_sensitive_diff,
    _rel,
    _run_exec,
    _sanitize_env,
    _simple_gitignore_match,
    _tool_edit_file,
    _tool_read_file,
    _tool_run_command,
    _tool_run_shell,
    _tool_submit_result,
    _tool_update_plan,
    _tool_write_file,
    _validate_args,
    _type_ok,
    build_default_registry,
    is_gitignored,
    is_probably_binary,
    is_sensitive_path,
    resolve_workspace_path,
)


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir(exist_ok=True)
    return ws


class SensitivePathTests(unittest.TestCase):
    def test_sensitive_patterns_detected(self):
        root = Path("/tmp/ws")
        self.assertTrue(is_sensitive_path(root / ".ssh" / "config", root))
        self.assertTrue(is_sensitive_path(root / "credentials.json", root))
        self.assertTrue(is_sensitive_path(root / "chave.pem", root))
        self.assertTrue(is_sensitive_path(root / "my_credential.txt", root))
        self.assertTrue(is_sensitive_path(root / "secret_plan.txt", root))
        self.assertTrue(is_sensitive_path(root / ".env.production", root))
        self.assertFalse(is_sensitive_path(root / ".env.example", root))
        self.assertFalse(is_sensitive_path(root / "secret_plan.example", root))

    def test_env_secret_name_helper(self):
        self.assertTrue(_is_env_secret_name(".env"))
        self.assertFalse(_is_env_secret_name(".env.sample"))
        self.assertFalse(_is_env_secret_name("arquivo.txt"))


class ResolvePathEdgeTests(unittest.TestCase):
    def test_empty_path_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = ToolContext(workspace_root=make_ws(Path(tmp)))
            with self.assertRaises(ToolError) as ctx_err:
                resolve_workspace_path("   ", ctx)
        self.assertEqual(ctx_err.exception.error_code, "invalid_path")

    def test_absolute_and_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = ToolContext(workspace_root=make_ws(Path(tmp)))
            with self.assertRaises(ToolError) as err_abs:
                resolve_workspace_path("/etc/passwd", ctx)
            self.assertEqual(err_abs.exception.error_code, "invalid_path")
            with self.assertRaises(ToolError) as err_up:
                resolve_workspace_path("../x", ctx)
            self.assertEqual(err_up.exception.error_code, "path_escape")


class GitignoreEdgeTests(unittest.TestCase):
    def test_simple_gitignore_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".gitignore").write_text(
                "\n# comentario\n!keep.log\n!\nsub/*.log\n", encoding="utf-8")
            self.assertFalse(_simple_gitignore_match(Path("keep.log"), ws))
            self.assertTrue(_simple_gitignore_match(Path("sub/a.log"), ws))
            # sem .gitignore retorna False
            empty = Path(tmp) / "vazio"
            empty.mkdir()
            self.assertFalse(_simple_gitignore_match(Path("a.txt"), empty))

    def test_simple_gitignore_oserror_returns_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".gitignore").write_text("a.txt\n", encoding="utf-8")
            with mock.patch.object(Path, "read_text", side_effect=OSError("sem leitura")):
                self.assertFalse(_simple_gitignore_match(Path("a.txt"), ws))

    def test_gitignored_outside_relpath_and_git_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "fora.txt"
            outside.write_text("x", encoding="utf-8")
            self.assertFalse(is_gitignored(outside, ws))

            # repositório real: check-ignore retorna 0 para ignorado
            subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
            (ws / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
            self.assertTrue(is_gitignored(ws / "ignored.log", ws))
            self.assertFalse(is_gitignored(ws / "ok.txt", ws))

    def test_gitignored_subprocess_failure_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".git").mkdir()
            (ws / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
            (ws / "ignored.log").write_text("x", encoding="utf-8")
            with mock.patch("prototype_agent.tools.subprocess.run",
                            side_effect=OSError("git ausente")):
                self.assertTrue(is_gitignored(ws / "ignored.log", ws))


class MiscHelperTests(unittest.TestCase):
    def test_binary_detection_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            self.assertTrue(is_probably_binary(ws))
            empty = ws / "vazio.txt"
            empty.write_text("", encoding="utf-8")
            self.assertFalse(is_probably_binary(empty))

    def test_rel_and_symlink_check_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "fora.txt"
            outside.write_text("x", encoding="utf-8")
            self.assertEqual(_rel(outside, ws), str(outside))
            self.assertTrue(_check_symlink_escape(ws / "link.txt", ws) is False)
            self.assertFalse(_check_symlink_escape(ws / "qualquer", ws))
            # caminho resolvido fora do root
            self.assertTrue(_check_symlink_escape(outside, ws))

    def test_normalize_cwd_variants(self):
        self.assertEqual(_normalize_cwd(""), ".")
        self.assertEqual(_normalize_cwd("workspace"), ".")
        self.assertEqual(_normalize_cwd("workspace/"), ".")
        self.assertEqual(_normalize_cwd("workspace/sub"), "sub")
        self.assertEqual(_normalize_cwd("outro"), "outro")


class RegistryValidationTests(unittest.TestCase):
    def test_registry_call_rejects_bad_args_and_wraps_handler_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = ToolContext(workspace_root=make_ws(Path(tmp)))
            reg = build_default_registry()
            res = reg.call("list_files", ["x"], ctx)
            self.assertEqual(res["error_code"], "invalid_args")

            reg2 = ToolRegistry()
            reg2.register(ToolSpec(
                "boom", "d", {"type": "object", "properties": {}}, "A",
                lambda ctx, args: (_ for _ in ()).throw(ValueError("explodiu"))))
            res2 = reg2.call("boom", {}, ctx)
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["error_code"], "tool_error")
            self.assertIn("explodiu", res2["message"])

    def test_validate_args_branches(self):
        self.assertEqual(_validate_args({}, "x"), "args must be object")
        schema = {
            "type": "object",
            "properties": {
                "req": {"type": "string"},
                "choice": {"type": "string", "enum": ["a", "b"]},
                "short": {"type": "string", "minLength": 2},
                "long": {"type": "string", "maxLength": 2},
                "num": {"type": "integer", "minimum": 2, "maximum": 4},
                "flag": {"type": "boolean"},
                "obj": {"type": "object"},
                "arr": {"type": "array", "items": {"type": "string"}},
                "number": {"type": "number"},
            },
            "required": ["req"],
            "additionalProperties": False,
        }
        self.assertIn("campo obrigatório ausente", _validate_args(schema, {}))
        self.assertIn("campos não permitidos", _validate_args(schema, {"req": "x", "extra": 1}))
        self.assertEqual(_validate_args(schema, {"req": "x", "choice": "c"}), "campo 'choice' deve ser um de ['a', 'b']")
        self.assertEqual(_validate_args(schema, {"req": "x", "short": "a"}), "campo 'short' muito curto")
        self.assertEqual(_validate_args(schema, {"req": "x", "long": "abc"}), "campo 'long' muito longo")
        self.assertEqual(_validate_args(schema, {"req": "x", "num": 1}), "campo 'num' abaixo do mínimo")
        self.assertEqual(_validate_args(schema, {"req": "x", "num": 9}), "campo 'num' acima do máximo")
        self.assertEqual(_validate_args(schema, {"req": "x", "flag": "sim"}), "campo 'flag' deve ser do tipo boolean")
        self.assertEqual(_validate_args(schema, {"req": "x", "obj": []}), "campo 'obj' deve ser do tipo object")
        self.assertEqual(_validate_args(schema, {"req": "x", "arr": ["a", 2]}), "item 1 de 'arr' deve ser string")
        self.assertEqual(_validate_args(schema, {"req": "x", "number": True}), "campo 'number' deve ser do tipo number")
        # chave conhecida fora do schema passa; tipo desconhecido sempre ok
        self.assertIsNone(_validate_args({"properties": {"x": {"type": "custom"}}}, {"x": object()}))
        self.assertIsNone(_validate_args({"properties": {}}, {"desconhecida": 1}))

    def test_type_ok_variants(self):
        self.assertTrue(_type_ok("a", "string"))
        self.assertTrue(_type_ok(1, "integer"))
        self.assertFalse(_type_ok(True, "integer"))
        self.assertTrue(_type_ok(1.5, "number"))
        self.assertFalse(_type_ok(True, "number"))
        self.assertTrue(_type_ok(False, "boolean"))
        self.assertTrue(_type_ok({}, "object"))
        self.assertTrue(_type_ok([], "array"))
        self.assertTrue(_type_ok(object(), "desconhecido"))


class ListFilesEdgeTests(unittest.TestCase):
    def test_missing_and_not_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("a", encoding="utf-8")
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            missing = reg.call("list_files", {"path": "nao-existe"}, ctx)
            self.assertEqual(missing["error_code"], "not_found")
            not_dir = reg.call("list_files", {"path": "a.txt"}, ctx)
            self.assertEqual(not_dir["error_code"], "not_a_directory")

    def test_skips_ignored_sensitive_and_external_symlink_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            (ws / ".gitignore").write_text("ignored/\n", encoding="utf-8")
            (ws / "ignored").mkdir()
            (ws / "ignored" / "x.txt").write_text("x", encoding="utf-8")
            (ws / ".ssh").mkdir()
            (ws / ".ssh" / "config").write_text("x", encoding="utf-8")
            outside = root / "fora.txt"
            outside.write_text("x", encoding="utf-8")
            try:
                (ws / "link.txt").symlink_to(outside)
            except OSError:
                self.skipTest("symlink não suportado")
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            res = reg.call("list_files", {"path": "."}, ctx)
            paths = [e["path"] for e in res["data"]["entries"]]
            self.assertNotIn("ignored/x.txt", paths)
            self.assertNotIn(".ssh/config", paths)
            self.assertNotIn("link.txt", paths)
            self.assertNotIn(".ssh/", paths)

    def test_truncates_entries_and_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("a", encoding="utf-8")
            (ws / "b.txt").write_text("b", encoding="utf-8")
            ctx = ToolContext(workspace_root=ws, max_list_entries=1)
            reg = build_default_registry()
            res = reg.call("list_files", {"path": "."}, ctx)
            self.assertTrue(res["data"]["truncated"])
            self.assertEqual(len(res["data"]["entries"]), 1)

            with tempfile.TemporaryDirectory() as tmp2:
                ws2 = make_ws(Path(tmp2))
                (ws2 / "dir1").mkdir()
                (ws2 / "dir2").mkdir()
                ctx2 = ToolContext(workspace_root=ws2, max_list_entries=1)
                res2 = reg.call("list_files", {"path": "."}, ctx2)
                self.assertTrue(res2["data"]["truncated"])
                self.assertEqual(len(res2["data"]["entries"]), 1)


class ReadFileEdgeTests(unittest.TestCase):
    def test_missing_directory_and_offset_limit_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "dir").mkdir()
            (ws / "f.txt").write_text("a\nb\n", encoding="utf-8")
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            self.assertEqual(reg.call("read_file", {"path": "nao"}, ctx)["error_code"], "not_found")
            self.assertEqual(reg.call("read_file", {"path": "dir"}, ctx)["error_code"], "not_a_file")
            direct_offset = _tool_read_file(ctx, {"path": "f.txt", "offset": 0})
            self.assertEqual(direct_offset["error_code"], "invalid_args")
            direct_limit = _tool_read_file(ctx, {"path": "f.txt", "limit": 0})
            self.assertEqual(direct_limit["error_code"], "invalid_args")

    def test_multi_line_byte_limit_truncates(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            lines = "".join(f"linha {i} com texto\n" for i in range(10))
            (ws / "f.txt").write_text(lines, encoding="utf-8")
            ctx = ToolContext(workspace_root=ws, max_read_bytes=40)
            res = _tool_read_file(ctx, {"path": "f.txt"})
            self.assertTrue(res["ok"])
            self.assertTrue(res["data"]["truncated"])
            self.assertLess(res["data"]["lines_returned"], 10)


class SearchEdgeTests(unittest.TestCase):
    def test_missing_path_and_sensitive_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".env").write_text("SEGREDO_XYZ=1\n", encoding="utf-8")
            (ws / "ok.txt").write_text("SEGREDO_XYZ ok\n", encoding="utf-8")
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            missing = reg.call("search_text", {"pattern": "x", "path": "nao"}, ctx)
            self.assertEqual(missing["error_code"], "not_found")
            with mock.patch("prototype_agent.tools.shutil.which", return_value=None):
                res = reg.call("search_text", {"pattern": "SEGREDO_XYZ"}, ctx)
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["engine"], "python")
            paths = [m["path"] for m in res["data"]["matches"]]
            self.assertIn("ok.txt", paths)
            self.assertNotIn(".env", paths)

    def test_search_rg_unavailable_and_error_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            # sem rg: _run_search_rg retorna None
            with mock.patch("prototype_agent.tools.shutil.which", return_value=None):
                from prototype_agent.tools import _run_search_rg
                self.assertIsNone(_run_search_rg("x", ws, ws, 10))
            # exceção no subprocess
            with mock.patch("prototype_agent.tools.shutil.which", return_value="/usr/bin/rg"):
                with mock.patch("prototype_agent.tools.subprocess.run",
                                side_effect=OSError("sem exec")):
                    from prototype_agent.tools import _run_search_rg as fn
                    self.assertIsNone(fn("x", ws, ws, 10))
                # returncode inesperado
                cp = subprocess.CompletedProcess([], 2, stdout="", stderr="erro")
                with mock.patch("prototype_agent.tools.subprocess.run", return_value=cp):
                    self.assertIsNone(fn("x", ws, ws, 10))

    def test_search_rg_filters_and_truncates(self):
        from prototype_agent.tools import _run_search_rg
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "fora.txt"
            outside.write_text("match\n", encoding="utf-8")
            (ws / "bin.dat").write_bytes(b"x\x00match")
            (ws / ".git").mkdir()
            (ws / ".git" / "config").write_text("match\n", encoding="utf-8")
            (ws / "ok.txt").write_text("match\n", encoding="utf-8")
            stdout = "\n".join([
                f"{outside}:1:match",
                f"{ws / 'bin.dat'}:1:match",
                f"{ws / '.git' / 'config'}:1:match",
                f"{ws / 'ok.txt'}:1:match",
                "linha-sem-formato",
            ])
            cp = subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")
            root_resolved = ws.resolve()
            with mock.patch("prototype_agent.tools.shutil.which", return_value="/usr/bin/rg"):
                with mock.patch("prototype_agent.tools.subprocess.run", return_value=cp):
                    matches = _run_search_rg("match", ws, root_resolved, 10)
            self.assertEqual([m["path"] for m in matches], ["ok.txt"])

            with mock.patch("prototype_agent.tools.shutil.which", return_value="/usr/bin/rg"):
                with mock.patch("prototype_agent.tools.subprocess.run", return_value=cp):
                    limited = _run_search_rg("match", ws, root_resolved, 1)
            self.assertLessEqual(len(limited), 1)

    def test_fallback_skips_and_limits_and_oserror(self):
        from prototype_agent.tools import _run_search_fallback
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".git").mkdir()
            (ws / ".git" / "config").write_text("match\n", encoding="utf-8")
            (ws / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
            (ws / "ignored.txt").write_text("match\n", encoding="utf-8")
            (ws / "a.txt").write_text("match a\n", encoding="utf-8")
            (ws / "b.txt").write_text("match b\n", encoding="utf-8")
            root = ws.resolve()
            matches = _run_search_fallback("match", ws, root, 10, 10)
            paths = [m["path"] for m in matches]
            self.assertEqual(paths, ["a.txt", "b.txt"])
            limited = _run_search_fallback("match", ws, root, 1, 10)
            self.assertEqual(len(limited), 1)
            with mock.patch.object(Path, "open", side_effect=OSError("sem leitura")):
                self.assertEqual(_run_search_fallback("match", ws, root, 10, 10), [])


class FindFilesEdgeTests(unittest.TestCase):
    def test_missing_skips_and_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".ssh").mkdir()
            (ws / ".ssh" / "key.txt").write_text("x", encoding="utf-8")
            (ws / ".env").write_text("X=1", encoding="utf-8")
            (ws / "bin.dat").write_bytes(b"x\x00y")
            (ws / "a.py").write_text("a", encoding="utf-8")
            (ws / "b.py").write_text("b", encoding="utf-8")
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            missing = reg.call("find_files", {"pattern": "*.py", "path": "nao"}, ctx)
            self.assertEqual(missing["error_code"], "not_found")
            res = reg.call("find_files", {"pattern": "*"}, ctx)
            files = res["data"]["files"]
            self.assertNotIn(".ssh/key.txt", files)
            self.assertNotIn(".env", files)
            self.assertNotIn("bin.dat", files)
            self.assertIn("a.py", files)

            ctx_small = ToolContext(workspace_root=ws, max_list_entries=1)
            res_small = reg.call("find_files", {"pattern": "*.py"}, ctx_small)
            self.assertTrue(res_small["data"]["truncated"])
            self.assertEqual(len(res_small["data"]["files"]), 1)


class RedactDiffAndGitTests(unittest.TestCase):
    def test_redact_sensitive_diff_variants(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            self.assertEqual(_redact_sensitive_diff("", ws), "")
            text = ("diff --git a/.env b/.env\n+SEGREDO=1\n"
                    "diff --git a/ok.txt b/ok.txt\n+oi\n")
            out = _redact_sensitive_diff(text, ws)
            self.assertIn("[REDACTED SENSITIVE]", out)
            self.assertNotIn("SEGREDO", out)
            self.assertIn("diff --git a/ok.txt b/ok.txt", out)

    def test_git_cmd_not_repo_timeout_error_and_truncate(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            not_repo = _git_cmd(ctx, ["status"])
            self.assertEqual(not_repo["error_code"], "not_a_git_repo")

            (ws / ".git").mkdir()
            with mock.patch("prototype_agent.tools.subprocess.run",
                            side_effect=subprocess.TimeoutExpired("git", 1)):
                timeout = _git_cmd(ctx, ["status"])
            self.assertEqual(timeout["error_code"], "timeout")

            with mock.patch("prototype_agent.tools.subprocess.run",
                            side_effect=OSError("git quebrou")):
                failed = _git_cmd(ctx, ["status"])
            self.assertEqual(failed["error_code"], "git_error")

            cp = subprocess.CompletedProcess([], 0, stdout="x" * 100, stderr="aviso")
            with mock.patch("prototype_agent.tools.subprocess.run", return_value=cp):
                truncated = _git_cmd(ToolContext(workspace_root=ws, max_output_bytes=10),
                                     ["status"])
            self.assertTrue(truncated["data"]["truncated"])
            self.assertIn("[TRUNCATED]", truncated["data"]["stdout"])

    def test_git_diff_with_path_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=ws, check=True)
            (ws / "f.txt").write_text("one\n", encoding="utf-8")
            subprocess.run(["git", "add", "f.txt"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True,
                           capture_output=True)
            (ws / "f.txt").write_text("two\n", encoding="utf-8")
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            res = reg.call("git_diff", {"path": "f.txt", "staged": True}, ctx)
            self.assertTrue(res["ok"])
            res2 = reg.call("git_diff", {"path": "f.txt"}, ctx)
            self.assertTrue(res2["ok"])
            self.assertIn("+two", res2["data"]["stdout"])


class PlanSubmitEdgeTests(unittest.TestCase):
    def test_invalid_direct_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = ToolContext(workspace_root=make_ws(Path(tmp)))
            self.assertEqual(_tool_update_plan(ctx, {"steps": [1]})["error_code"], "invalid_args")
            self.assertEqual(_tool_submit_result(ctx, {"status": "talvez"})["error_code"], "invalid_args")


class AtomicAndWriteEdgeTests(unittest.TestCase):
    def test_atomic_write_cleans_tmp_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            target = ws / "a.txt"
            with mock.patch("prototype_agent.tools.os.replace", side_effect=OSError("falhou")):
                with self.assertRaises(OSError):
                    _atomic_write(target, "conteudo")
            self.assertEqual([p.name for p in ws.iterdir()], [])

            # falha também ao remover o tmp é engolida
            with mock.patch("prototype_agent.tools.os.replace", side_effect=OSError("falhou")):
                with mock.patch.object(Path, "unlink", side_effect=OSError("sem unlink")):
                    with self.assertRaises(OSError):
                        _atomic_write(target, "conteudo")

    def test_write_file_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            (ws / "dir").mkdir()
            (ws / "real.txt").write_text("x", encoding="utf-8")
            try:
                (ws / "link.txt").symlink_to(ws / "real.txt")
            except OSError:
                self.skipTest("symlink não suportado")
            self.assertEqual(_tool_write_file(ctx, {"path": "dir", "content": "x"})["error_code"],
                             "is_directory")
            # Fase 3: symlink age no link aprovado, nunca no alvo;
            # escrita através de symlink é recusada e o alvo não muda
            written = _tool_write_file(ctx, {"path": "link.txt", "content": "x"})
            self.assertFalse(written["ok"])
            self.assertEqual(written["error_code"], "symlink_target")
            self.assertEqual((ws / "real.txt").read_text(encoding="utf-8"), "x")
            self.assertEqual(_tool_write_file(ctx, {"path": "b.txt", "content": "a\x00b"})["error_code"],
                             "binary_content")

    def test_write_file_refuses_symlink_target_defensive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            real = ws / "real.txt"
            real.write_text("x", encoding="utf-8")
            outside = root / "fora.txt"
            outside.write_text("x", encoding="utf-8")
            try:
                (ws / "link_in.txt").symlink_to(real)
                (ws / "link_out.txt").symlink_to(outside)
            except OSError:
                self.skipTest("symlink não suportado")
            ctx = ToolContext(workspace_root=ws)
            with mock.patch("prototype_agent.tools.resolve_workspace_path",
                            return_value=ws / "link_in.txt"):
                res = _tool_write_file(ctx, {"path": "x", "content": "novo"})
            self.assertEqual(res["error_code"], "symlink_target")
            with mock.patch("prototype_agent.tools.resolve_workspace_path",
                            return_value=ws / "link_out.txt"):
                res_out = _tool_write_file(ctx, {"path": "x", "content": "novo"})
            self.assertEqual(res_out["error_code"], "path_escape")

    def test_edit_file_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            (ws / "dir").mkdir()
            (ws / "f.txt").write_text("linha unica\n", encoding="utf-8")
            (ws / "dup.txt").write_text("a a\n", encoding="utf-8")
            (ws / "bin.dat").write_bytes(b"a\x00b")
            try:
                (ws / "link.txt").symlink_to(ws / "f.txt")
            except OSError:
                self.skipTest("symlink não suportado")
            self.assertEqual(_tool_edit_file(ctx, {"path": "f.txt", "old_string": "x",
                                                   "new_string": "x"})["error_code"], "invalid_args")
            self.assertEqual(_tool_edit_file(ctx, {"path": "nao", "old_string": "a",
                                                   "new_string": "b"})["error_code"], "not_found")
            self.assertEqual(_tool_edit_file(ctx, {"path": "dir", "old_string": "a",
                                                   "new_string": "b"})["error_code"], "not_a_file")
            with mock.patch("prototype_agent.tools.resolve_workspace_path",
                            return_value=ws / "link.txt"):
                sym_edit = _tool_edit_file(ctx, {"path": "link.txt", "old_string": "linha",
                                                 "new_string": "b"})
            self.assertEqual(sym_edit["error_code"], "symlink_target")
            self.assertEqual(_tool_edit_file(ctx, {"path": "bin.dat", "old_string": "a",
                                                   "new_string": "b"})["error_code"], "binary_file")
            self.assertEqual(_tool_edit_file(ctx, {"path": "f.txt", "old_string": "ausente",
                                                   "new_string": "b"})["error_code"], "not_found_match")
            self.assertEqual(_tool_edit_file(ctx, {"path": "dup.txt", "old_string": "a",
                                                   "new_string": "b"})["error_code"], "ambiguous_match")


class PatchParseEdgeTests(unittest.TestCase):
    def test_parse_rejects_binary_mode_and_invalid_shapes(self):
        with self.assertRaises(ToolError) as e:
            _parse_unified_patch("GIT binary patch\n")
        self.assertEqual(e.exception.error_code, "invalid_patch")
        with self.assertRaises(ToolError):
            _parse_unified_patch("Binary files a/x and b/x differ\n")
        with self.assertRaises(ToolError):
            _parse_unified_patch("old mode 100644\nnew mode 100755\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n")
        with self.assertRaises(ToolError):
            _parse_unified_patch("--- a/f\n@@ -1 +1 @@\n-a\n+b\n")
        with self.assertRaises(ToolError):
            _parse_unified_patch("--- a/f\n+++ b/f\n@@ invalido @@\n")
        with self.assertRaises(ToolError):
            _parse_unified_patch("--- a/f\n+++ b/f\n")
        with self.assertRaises(ToolError):
            _parse_unified_patch("apenas texto\n")

    def test_parse_diff_header_binary_and_mode_blocks(self):
        with self.assertRaises(ToolError):
            _parse_unified_patch("diff --git a/x b/x\nGIT binary patch\n")
        with self.assertRaises(ToolError):
            _parse_unified_patch("diff --git a/x b/x\nnew mode 100755\n")

    def test_parse_metadata_lines_and_blank_line_break(self):
        patch = (
            "diff --git a/f.txt b/f.txt\n"
            "index 111..222 100644\n"
            "similarity index 90%\n"
            "dissimilarity index 10%\n"
            "rename from f.txt\n"
            "rename to f.txt\n"
            "copy from f.txt\n"
            "copy to f.txt\n"
            "--- a/f.txt\n"
            "+++ b/f.txt\n"
            "@@ -1,1 +1,1 @@\n"
            "-old\n"
            "+new\n"
            "\n"
        )
        files = _parse_unified_patch(patch)
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].hunks[0].lines, ["-old", "+new"])

    def test_apply_hunks_newline_markers_and_crlf(self):
        # marcador no newline dos dois lados => sem newline final
        hunk = _Hunk(1, 1, 1, 1, ["-old", "\\ No newline at end of file",
                                  "+new", "\\ No newline at end of file"])
        self.assertEqual(_apply_hunks("old", [hunk]), "new")
        # marcador só no lado antigo => ganha newline final
        hunk2 = _Hunk(1, 1, 1, 1, ["-old", "\\ No newline at end of file", "+new"])
        self.assertEqual(_apply_hunks("old", [hunk2]), "new\n")
        # CRLF e CR isolado
        hunk3 = _Hunk(1, 1, 1, 1, ["-a", "+b"])
        self.assertEqual(_apply_hunks("a\r\nc", [hunk3]), "b\nc")
        self.assertEqual(_apply_hunks("a\rc", [hunk3]), "b\nc")


class ApplyPatchEdgeTests(unittest.TestCase):
    def _apply(self, ws, patch):
        ctx = ToolContext(workspace_root=ws)
        from prototype_agent.tools import _tool_apply_patch
        return _tool_apply_patch(ctx, {"patch": patch})

    def test_patch_validation_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            empty = self._apply(ws, "   ")
            self.assertEqual(empty["error_code"], "invalid_patch")
            no_target = self._apply(ws, "--- /dev/null\n+++ /dev/null\n@@ -1 +1 @@\n-a\n+b\n")
            self.assertEqual(no_target["error_code"], "invalid_patch")
            rename = self._apply(ws, "--- a/f.txt\n+++ b/g.txt\n@@ -1 +1 @@\n-a\n+b\n")
            self.assertEqual(rename["error_code"], "invalid_patch")
            create = self._apply(ws, "--- /dev/null\n+++ b/novo.txt\n@@ -0,0 +1 @@\n+hi\n")
            self.assertEqual(create["error_code"], "invalid_patch")
            missing = self._apply(ws, "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-a\n+b\n")
            self.assertEqual(missing["error_code"], "not_found")

            (ws / "f.txt").write_text("old\n", encoding="utf-8")
            dup = self._apply(ws, (
                "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-old\n+new\n"
                "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-old\n+new\n"))
            self.assertEqual(dup["error_code"], "invalid_patch")
            self.assertIn("duplicado", dup["message"])

    def test_patch_rejects_symlink_binary_and_binary_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("old\n", encoding="utf-8")
            try:
                (ws / "link.txt").symlink_to(ws / "f.txt")
            except OSError:
                self.skipTest("symlink não suportado")
            with mock.patch("prototype_agent.tools.resolve_workspace_path",
                            return_value=ws / "link.txt"):
                sym = self._apply(ws, "--- a/link.txt\n+++ b/link.txt\n@@ -1 +1 @@\n-old\n+new\n")
            self.assertEqual(sym["error_code"], "symlink_target")

            (ws / "bin.dat").write_bytes(b"\x00old\n")
            binary = self._apply(ws, "--- a/bin.dat\n+++ b/bin.dat\n@@ -1 +1 @@\n-old\n+new\n")
            self.assertEqual(binary["error_code"], "binary_file")

            (ws / "text.txt").write_text("old\n", encoding="utf-8")
            nul = self._apply(ws, "--- a/text.txt\n+++ b/text.txt\n@@ -1 +1 @@\n-old\n+\x00new\n")
            self.assertEqual(nul["error_code"], "binary_content")

    def test_patch_success_counts_hunks_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("old\n", encoding="utf-8")
            ok = self._apply(ws, "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-old\n+new\n")
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["data"]["hunks_applied"], 1)
            self.assertEqual((ws / "f.txt").read_text(encoding="utf-8"), "new\n")

            (ws / "f.txt").write_text("old\n", encoding="utf-8")
            calls = []

            def flaky(path, content, **kwargs):
                calls.append((path, content))
                if len(calls) == 2:
                    raise OSError("disco encheu")
                return None

            (ws / "g.txt").write_text("old\n", encoding="utf-8")
            with mock.patch("prototype_agent.tools._atomic_write", side_effect=flaky):
                failed = self._apply(ws, (
                    "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-old\n+new\n"
                    "--- a/g.txt\n+++ b/g.txt\n@@ -1 +1 @@\n-old\n+new\n"))
            self.assertEqual(failed["error_code"], "patch_apply_failed")
            self.assertEqual(len(calls), 3)


class DeleteMoveEdgeTests(unittest.TestCase):
    def test_delete_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            self.assertEqual(reg.call("delete_file", {"path": "nao"}, ctx)["error_code"], "not_found")
            (ws / "dir").mkdir()
            self.assertEqual(reg.call("delete_file", {"path": "dir"}, ctx)["error_code"], "is_directory")

    def test_move_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            self.assertEqual(reg.call("move_file", {"src": "nao", "dst": "b"}, ctx)["error_code"], "not_found")
            (ws / "dir").mkdir()
            self.assertEqual(reg.call("move_file", {"src": "dir", "dst": "b"}, ctx)["error_code"], "is_directory")
            (ws / "a.txt").write_text("a", encoding="utf-8")
            self.assertEqual(reg.call("move_file", {"src": "a.txt", "dst": "dir"}, ctx)["error_code"], "is_directory")
            try:
                (ws / "link.txt").symlink_to(ws / "a.txt")
            except OSError:
                self.skipTest("symlink não suportado")
            with mock.patch("prototype_agent.tools.resolve_workspace_path",
                            side_effect=[ws / "link.txt", ws / "b.txt"]):
                moved = reg.call("move_file", {"src": "link.txt", "dst": "b.txt"}, ctx)
            self.assertEqual(moved["error_code"], "symlink_target")


class EnvAndExecEdgeTests(unittest.TestCase):
    def test_sanitize_env_rules(self):
        env = {
            "MY_TOKEN": "segredo",
            "XDG_CONFIG_HOME": "/tmp/xdg",
            "DISPLAY": ":0",
            "CARGO_HOME": "/tmp/cargo",
            "LC_ALL": "C",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            sanitized = _sanitize_env({"MY_TOKEN"})
        self.assertNotIn("MY_TOKEN", sanitized)
        self.assertEqual(sanitized["XDG_CONFIG_HOME"], "/tmp/xdg")
        self.assertNotIn("DISPLAY", sanitized)
        self.assertEqual(sanitized["CARGO_HOME"], "/tmp/cargo")
        self.assertEqual(sanitized["PAGER"], "cat")

    def test_run_command_and_shell_invalid_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            self.assertEqual(reg.call("run_command", {"argv": []}, ctx)["error_code"], "invalid_args")
            self.assertEqual(_tool_run_command(ctx, {"argv": "echo"})["error_code"], "invalid_args")
            self.assertEqual(reg.call("run_shell", {"command": "   "}, ctx)["error_code"], "invalid_args")
            self.assertEqual(_tool_run_shell(ctx, {"command": 123})["error_code"], "invalid_args")

    def test_exec_cwd_errors_and_command_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "fora"
            outside.mkdir()
            ctx = ToolContext(workspace_root=ws)
            escape = _run_exec(["echo", "oi"], outside, ctx)
            self.assertEqual(escape["error_code"], "path_escape")
            missing = _run_exec(["echo", "oi"], ws / "nao-existe", ctx)
            self.assertEqual(missing["error_code"], "not_found")
            not_found = _tool_run_command(ctx, {"argv": ["comando-inexistente-xyz-123"]})
            self.assertEqual(not_found["error_code"], "command_not_found")

            with mock.patch("prototype_agent.tools.subprocess.Popen",
                            side_effect=ValueError("popen quebrou")):
                failed = _run_exec(["echo", "oi"], ws, ctx)
            self.assertEqual(failed["error_code"], "exec_error")

    def test_exec_timeout_output_limit_and_runtime_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            # timeout por sleep
            ctx_to = ToolContext(workspace_root=ws, command_timeout_seconds=1)
            to = _run_exec([sys.executable, "-c", "import time; time.sleep(5)"], ws, ctx_to)
            self.assertEqual(to["error_code"], "timeout")
            self.assertEqual(to["details"]["timeout_seconds"], 1)

            # limite de saída no stdout
            ctx_lim = ToolContext(workspace_root=ws, max_output_bytes=20,
                                  command_timeout_seconds=5)
            big = _run_exec([sys.executable, "-c", "print('x' * 5000)"], ws, ctx_lim)
            self.assertEqual(big["error_code"], "output_limit_exceeded")
            self.assertTrue(big["details"]["truncated"])

            # limite de saída via shell no stderr
            sh = _run_exec([], ws, ctx_lim, shell=True,
                           command_str="python3 -c \"import sys; sys.stderr.write('y'*5000)\"")
            self.assertEqual(sh["error_code"], "output_limit_exceeded")
            self.assertIn("command", sh["details"])

            # cancelamento em runtime
            ev = threading.Event()
            ctx_cancel = ToolContext(workspace_root=ws, cancel_event=ev,
                                     command_timeout_seconds=5)
            threading.Timer(0.1, ev.set).start()
            cancelled = _run_exec([sys.executable, "-c", "import time; time.sleep(5)"],
                                  ws, ctx_cancel)
            self.assertEqual(cancelled["error_code"], "cancelled")
            self.assertIsNone(cancelled["details"]["command"])

            # execução normal via shell e via argv
            normal = _run_exec([sys.executable, "-c", "print('ok')"], ws, ToolContext(workspace_root=ws))
            self.assertEqual(normal["ok"], True)
            self.assertEqual(normal["data"]["exit_code"], 0)
            normal_sh = _run_exec([], ws, ToolContext(workspace_root=ws), shell=True,
                                  command_str="echo shell-ok")
            self.assertIn("shell-ok", normal_sh["data"]["stdout"])

    def test_git_status_handler_direct(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
            ctx = ToolContext(workspace_root=ws)
            res = build_default_registry().call("git_status", {}, ctx)
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["exit_code"], 0)

    def test_valid_plan_and_submit_direct(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = ToolContext(workspace_root=make_ws(Path(tmp)))
            plan = _tool_update_plan(ctx, {"steps": ["a"]})
            self.assertTrue(plan["ok"])
            self.assertTrue(plan["data"]["updated"])
            submit = _tool_submit_result(ctx, {"status": "done", "summary": "ok"})
            self.assertTrue(submit["data"]["submitted"])

    def test_exec_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ev = threading.Event()
            ev.set()
            ctx = ToolContext(workspace_root=ws, cancel_event=ev)
            res = _run_exec(["sleep", "5"], ws, ctx)
        self.assertEqual(res["error_code"], "cancelled")

    def test_kill_process_group_fallbacks(self):
        class FakeProc:
            pid = 999999999

            def __init__(self, terminate_fails=False, kill_fails=False):
                self.terminate_fails = terminate_fails
                self.kill_fails = kill_fails
                self.terminated = False
                self.killed = False
                self.waits = 0

            def terminate(self):
                self.terminated = True
                if self.terminate_fails:
                    raise OSError("sem terminate")

            def kill(self):
                self.killed = True
                if self.kill_fails:
                    raise OSError("sem kill")

            def wait(self, timeout=None):
                self.waits += 1
                raise subprocess.TimeoutExpired("x", timeout)

        proc = FakeProc(terminate_fails=True, kill_fails=True)
        _kill_process_group(proc)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)
        self.assertEqual(proc.waits, 2)

        # pgid == pid do líder (start_new_session): SIGTERM, depois
        # SIGKILL porque o wait falhou (líder não saiu)
        proc2 = FakeProc()
        with mock.patch("prototype_agent.tools.os.killpg") as killpg_mock:
            _kill_process_group(proc2)
        self.assertEqual(killpg_mock.call_args_list[0].args,
                         (proc2.pid, 15))
        self.assertEqual(killpg_mock.call_args_list[1].args, (proc2.pid, 9))


if __name__ == "__main__":
    unittest.main()
