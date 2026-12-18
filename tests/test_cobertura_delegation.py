"""Cobertura das bordas de rede/parse da delegação (sem tocar a rede real)."""
import io
import json
import socket
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.delegation import (
    DelegationResult,
    OpenCodeDelegationClient,
    _extract_session_id,
    _extract_text,
    _post_json,
)

VALID_SUMMARY = """## Resumo do Subagente

- objetivo: responder
- acao executada: escreveu
- resultado/artefato: arquivo
- evidencia: teste ok
- status: done
"""


def _response(payload: str):
    resp = mock.MagicMock()
    resp.read.return_value = payload.encode("utf-8")
    resp.__enter__ = mock.MagicMock(return_value=resp)
    resp.__exit__ = mock.MagicMock(return_value=False)
    return resp


class PostJsonTests(unittest.TestCase):
    def test_empty_body_returns_empty_dict(self):
        with mock.patch("prototype_agent.delegation.urllib.request.urlopen",
                        return_value=_response("   ")):
            self.assertEqual(_post_json("http://x/api", {"a": 1}, 1), {})

    def test_invalid_json_becomes_text_payload(self):
        with mock.patch("prototype_agent.delegation.urllib.request.urlopen",
                        return_value=_response("nao-json")):
            self.assertEqual(_post_json("http://x/api", {}, 1), {"text": "nao-json"})


class ExtractHelpersTests(unittest.TestCase):
    def test_session_id_supports_all_documented_keys(self):
        for key in ("id", "sessionID", "session_id", "sessionId"):
            self.assertEqual(_extract_session_id({key: "ses-1"}), "ses-1")

    def test_session_id_nested_and_missing(self):
        self.assertEqual(_extract_session_id({"session": {"id": "nested"}}), "nested")
        self.assertIsNone(_extract_session_id({"session": "texto"}))
        self.assertIsNone(_extract_session_id({}))

    def test_extract_text_uses_parts_and_json_fallback(self):
        self.assertEqual(_extract_text({"parts": [{"text": "a"}, {"content": "b"}]}), "a\nb")
        self.assertEqual(_extract_text({"parts": [{"text": ""}, "ignorado"]}), json.dumps({"parts": [{"text": ""}, "ignorado"]}))
        self.assertEqual(_extract_text({}), "")


class ClientTests(unittest.TestCase):
    def test_create_session_raises_without_id(self):
        client = OpenCodeDelegationClient("http://x/")
        with mock.patch("prototype_agent.delegation._post_json", return_value={}):
            with self.assertRaisesRegex(RuntimeError, "sem session id"):
                client.create_session()

    def test_create_session_nested_id(self):
        client = OpenCodeDelegationClient("http://x/")
        with mock.patch("prototype_agent.delegation._post_json",
                        return_value={"session": {"id": "ses-nested"}}):
            self.assertEqual(client.create_session("t"), "ses-nested")

    def test_delegate_success_validates_summary(self):
        client = OpenCodeDelegationClient("http://x/")
        with mock.patch("prototype_agent.delegation._post_json",
                        side_effect=[{"id": "ses-1"}, {"text": VALID_SUMMARY}]):
            result = client.delegate("tarefa", system_context="contexto")
        self.assertTrue(result.ok)
        self.assertEqual(result.session_id, "ses-1")
        self.assertEqual(result.status, "done")
        self.assertTrue(result.summary_ok)
        self.assertEqual(result.errors, [])

    def test_delegate_timeout_direct(self):
        client = OpenCodeDelegationClient("http://x/")
        with mock.patch.object(client, "create_session", side_effect=TimeoutError("lento")):
            result = client.delegate("tarefa")
        self.assertFalse(result.ok)
        self.assertIn("timeout", result.errors[0])

    def test_delegate_url_error_with_timeout_reason(self):
        client = OpenCodeDelegationClient("http://x/")
        err = urllib.error.URLError(socket.timeout("demorou"))
        with mock.patch.object(client, "create_session", side_effect=err):
            result = client.delegate("tarefa")
        self.assertFalse(result.ok)
        self.assertTrue(result.errors[0].startswith("timeout:"))

    def test_delegate_url_error_connection(self):
        client = OpenCodeDelegationClient("http://x/")
        err = urllib.error.URLError(OSError("recusou"))
        with mock.patch.object(client, "create_session", side_effect=err):
            result = client.delegate("tarefa")
        self.assertFalse(result.ok)
        self.assertTrue(result.errors[0].startswith("erro de conexão:"))

    def test_build_prompt_includes_system_context(self):
        client = OpenCodeDelegationClient("http://x/")
        prompt = client._build_prompt("tarefa", system_context="ctx")
        self.assertTrue(prompt.startswith("Contexto:\nctx"))
        self.assertIn("Tarefa:\ntarefa", prompt)

    def test_delegation_result_defaults(self):
        result = DelegationResult(ok=False)
        self.assertEqual(result.text, "")
        self.assertEqual(result.errors, [])
        self.assertIsNone(result.raw)


if __name__ == "__main__":
    unittest.main()
