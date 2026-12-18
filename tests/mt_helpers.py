"""Helpers de teste para servidor multi-tenant (stdlib only)."""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.daemon import make_server
from prototype_agent.tenants import TenantManager


def seed_template(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra um.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- fato base\n", encoding="utf-8")
    return root


def make_manager(base: Path, tenants: dict, env: dict[str, str] | None = None,
                 template: Path | None = None) -> TenantManager:
    config_path = base / "tenants.json"
    config_path.write_text(json.dumps({"tenants": tenants}), encoding="utf-8")
    template = template or seed_template(base / "template")
    return TenantManager.from_file(base, config_path, template_home=template,
                                   environ=env or {})


class ServerHarness:
    def __init__(self, manager: TenantManager, **server_kwargs):
        self.manager = manager
        self.server = make_server(None, host="127.0.0.1", port=0,
                                  tenant_manager=manager, **server_kwargs)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def request(self, method: str, path: str, *, key: str | None = None,
                body: dict | bytes | None = None,
                headers: dict[str, str] | None = None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            if isinstance(body, bytes):
                data = body
            else:
                data = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
        if key is not None:
            hdrs.setdefault("Authorization", f"Bearer {key}")
        req = Request(self.base + path, data=data, headers=hdrs, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def json_request(self, method: str, path: str, **kwargs):
        status, raw, headers = self.request(method, path, **kwargs)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = None
        return status, data, headers
