#!/usr/bin/env python3
"""Demo real (stdlib) de multi-tenant, cotas, auditoria e uso via HTTP.

Sobe o servidor real em porta efêmera de loopback com casas temporárias em
/tmp, faz chamadas HTTP de verdade e imprime os resultados. Não usa rede
externa nem deixa estado no repositório.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.daemon import make_server
from prototype_agent.tenants import TenantManager

ALPHA_KEY = "demo-alpha-key-nao-usar-em-producao"
BETA_KEY = "demo-beta-key-nao-usar-em-producao"
TENANTS = {
    "alpha": {
        "api_key_env": "DEMO_ALPHA_KEY",
        "brain": {"type": "mock"},
        "quotas": {"tool_calls_total": 3, "chat_requests_per_day": 1},
    },
    "beta": {
        "api_key_env": "DEMO_BETA_KEY",
        "brain": {"type": "mock"},
    },
}


def seed_template(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra de demo.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- demo\n", encoding="utf-8")
    return root


def request(base: str, method: str, path: str, *, key: str | None = None,
            body: dict | None = None) -> tuple[int, dict, dict]:
    headers: dict[str, str] = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = Request(base + path, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)


def show(label: str, status: int, body: dict) -> None:
    compact = json.dumps(body, ensure_ascii=False, sort_keys=True)
    if len(compact) > 320:
        compact = compact[:317] + "..."
    print(f"{label}: HTTP {status} {compact}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="tamakoshi-demo-") as tmp:
        base = Path(tmp)
        cfg = base / "tenants.json"
        cfg.write_text(json.dumps({"tenants": TENANTS}), encoding="utf-8")
        template = seed_template(base / "template")
        manager = TenantManager.from_file(
            base, cfg, template_home=template,
            environ={"DEMO_ALPHA_KEY": ALPHA_KEY, "DEMO_BETA_KEY": BETA_KEY})
        server = make_server(None, host="127.0.0.1", port=0, tenant_manager=manager)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            s, b, _ = request(url, "GET", "/api/health")
            show("health (público)", s, b)
            s, b, _ = request(url, "GET", "/api/status")
            show("status sem chave", s, b)
            s, b, _ = request(url, "GET", "/api/whoami", key=ALPHA_KEY)
            show("whoami alpha", s, b)
            s, b, _ = request(url, "GET", "/api/whoami", key=BETA_KEY)
            show("whoami beta", s, b)

            s, b, _ = request(url, "POST", "/api/tools/call", key=ALPHA_KEY,
                              body={"name": "list_files", "args": {"path": "."},
                                    "session_id": "alpha-s"})
            show("alpha list_files", s, b)

            s, b, _ = request(url, "POST", "/api/tools/call", key=ALPHA_KEY,
                              body={"name": "write_file",
                                    "args": {"path": "nota-alpha.txt", "content": "segredo-alpha"},
                                    "session_id": "alpha-s"})
            show("alpha write_file (pede aprovação)", s, b)
            approval_id = b.get("details", {}).get("approval_id")

            s, b, _ = request(url, "POST", "/api/approvals/approve", key=BETA_KEY,
                              body={"approval_id": approval_id})
            show("beta tenta aprovar aprovação de alpha", s, b)

            s, b, _ = request(url, "POST", "/api/approvals/approve", key=ALPHA_KEY,
                              body={"approval_id": approval_id})
            show("alpha aprova", s, b)
            s, b, _ = request(url, "POST", "/api/tools/call", key=ALPHA_KEY,
                              body={"name": "write_file",
                                    "args": {"path": "nota-alpha.txt", "content": "segredo-alpha"},
                                    "session_id": "alpha-s", "approved_id": approval_id})
            show("alpha write_file (aprovado)", s, b)

            s, b, _ = request(url, "POST", "/api/tools/call", key=BETA_KEY,
                              body={"name": "read_file",
                                    "args": {"path": "../../alpha/workspace/nota-alpha.txt"}})
            show("beta tenta ler workspace de alpha", s, b)

            s, b, _ = request(url, "POST", "/api/tools/call", key=ALPHA_KEY,
                              body={"name": "list_files", "args": {"path": "."}})
            show("alpha excede cota de ferramentas", s, b)

            s, b, _ = request(url, "POST", "/api/chat", key=ALPHA_KEY,
                              body={"message": "/status", "session_id": "alpha-s"})
            show("alpha chat 1", s, {"reply": b.get("reply", b)} if "reply" in b else b)
            s, b, _ = request(url, "POST", "/api/chat", key=ALPHA_KEY,
                              body={"message": "/status", "session_id": "alpha-s"})
            show("alpha chat 2 (cota diária)", s, b)

            s, b, _ = request(url, "GET", "/api/usage", key=ALPHA_KEY)
            data = b.get("data", {})
            show("alpha uso", s, {"totals": data.get("totals"),
                                  "tokens_measured": data.get("tokens_measured")})
            s, b, _ = request(url, "GET", "/api/usage", key=BETA_KEY)
            show("beta uso (isolado)", s, {"totals": b.get("data", {}).get("totals")})

            s, b, _ = request(url, "GET", "/api/audit/verify", key=ALPHA_KEY)
            show("alpha auditoria verify", s, b)
            s, b, _ = request(url, "GET", "/api/audit/export?format=json", key=ALPHA_KEY)
            data = b.get("data", {})
            show("alpha auditoria export", s, {
                "tenant": data.get("tenant"),
                "events": len(data.get("events", [])),
                "chain": data.get("chain"),
            })
        finally:
            server.shutdown()
            server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
