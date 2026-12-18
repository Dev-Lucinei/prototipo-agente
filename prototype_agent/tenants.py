"""Multi-tenant: API keys por cliente, casas isoladas e fábrica de cérebro.

Regras de segurança:
- chaves aceitas apenas por referência: `api_key_env` (variável de ambiente)
  ou `api_key_sha256` (hash). Nunca ler chave em claro do JSON/repo.
- chaves em memória viram hash e não são persistidas nem logadas.
- cada tenant tem raiz própria `<base>/tenants/<id>`; IDs são validados e
  confinados ao diretório de tenants.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .core import init_home
from .model import MockBrain, OpenCodeBrain
from .quotas import QuotaConfigError, QuotaLimits


class TenantConfigError(ValueError):
    """Configuração de tenants inválida (falha fechada)."""


class TenantUnavailable(RuntimeError):
    """Tenant configurado mas runtime não pôde ser construído (ex.: segredo ausente)."""


TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def validate_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not TENANT_ID_RE.match(tenant_id):
        raise TenantConfigError(
            f"id de tenant inválido: {tenant_id!r} (use [a-z0-9_-], até 64 chars)")
    return tenant_id


def _as_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise TenantConfigError(f"{field_name} deve ser string ou lista de strings")


def _resolve_hashes(raw: dict[str, Any], environ: dict[str, str],
                    tenant_id: str) -> tuple[str, ...]:
    hashes: list[str] = []
    for env_name in _as_list(raw.get("api_key_env"), "api_key_env"):
        if not ENV_NAME_RE.match(env_name):
            raise TenantConfigError(
                f"tenant {tenant_id}: nome de variável inválido em api_key_env: {env_name!r}")
        raw_value = environ.get(env_name)
        if not raw_value:
            raise TenantConfigError(
                f"tenant {tenant_id}: variável de ambiente {env_name} não definida/vazia (api_key_env)")
        for item in raw_value.split(","):
            key = item.strip()
            if key:
                hashes.append(sha256_text(key))
    for item in _as_list(raw.get("api_key_sha256"), "api_key_sha256"):
        value = item.strip().lower()
        if not SHA256_RE.match(value):
            raise TenantConfigError(
                f"tenant {tenant_id}: api_key_sha256 deve ser sha256 hex de 64 chars")
        hashes.append(value)
    if "api_key" in raw:
        raise TenantConfigError(
            f"tenant {tenant_id}: campo 'api_key' em claro não é permitido; "
            "use api_key_env ou api_key_sha256")
    if not hashes:
        raise TenantConfigError(
            f"tenant {tenant_id}: defina api_key_env ou api_key_sha256")
    # remove duplicatas preservando ordem
    return tuple(dict.fromkeys(hashes))


@dataclass
class TenantConfig:
    tenant_id: str
    key_hashes: tuple[str, ...]
    brain_type: str = "opencode"
    model: str | None = None
    binary: str | None = None
    quotas: QuotaLimits | None = None
    byok: dict[str, Any] = field(default_factory=dict)


def parse_tenant_config(tenant_id: str, raw: dict[str, Any],
                        environ: dict[str, str]) -> TenantConfig:
    validate_tenant_id(tenant_id)
    if not isinstance(raw, dict):
        raise TenantConfigError(f"tenant {tenant_id}: configuração deve ser objeto")
    allowed = {"api_key_env", "api_key_sha256", "api_key", "brain", "quotas", "byok"}
    unknown = set(raw) - allowed
    if unknown:
        raise TenantConfigError(f"tenant {tenant_id}: campos desconhecidos: {sorted(unknown)}")
    key_hashes = _resolve_hashes(raw, environ, tenant_id)
    brain_raw = raw.get("brain") or {}
    if isinstance(brain_raw, str):
        brain_raw = {"type": brain_raw}
    if not isinstance(brain_raw, dict):
        raise TenantConfigError(f"tenant {tenant_id}: brain deve ser objeto")
    brain_unknown = set(brain_raw) - {"type", "model", "binary"}
    if brain_unknown:
        raise TenantConfigError(f"tenant {tenant_id}: brain campos desconhecidos: {sorted(brain_unknown)}")
    brain_type = str(brain_raw.get("type") or "opencode")
    if brain_type not in {"opencode", "mock"}:
        raise TenantConfigError(f"tenant {tenant_id}: brain.type inválido: {brain_type!r}")
    model = brain_raw.get("model")
    binary = brain_raw.get("binary")
    quotas_raw = raw.get("quotas") or {}
    byok = raw.get("byok") or {}
    if not isinstance(quotas_raw, dict):
        raise TenantConfigError(f"tenant {tenant_id}: quotas deve ser objeto")
    if not isinstance(byok, dict):
        raise TenantConfigError(f"tenant {tenant_id}: byok deve ser objeto")
    try:
        quotas = QuotaLimits.from_dict(quotas_raw, tenant_id=tenant_id) if quotas_raw else None
    except QuotaConfigError as exc:
        raise TenantConfigError(str(exc)) from exc
    return TenantConfig(
        tenant_id=tenant_id,
        key_hashes=key_hashes,
        brain_type=brain_type,
        model=str(model) if model else None,
        binary=str(binary) if binary else None,
        quotas=quotas,
        byok=dict(byok),
    )


class TenantManager:
    """Gerencia autenticação e daemons isolados por tenant."""

    def __init__(self, base_root: str | Path,
                 tenants: dict[str, TenantConfig], *,
                 brain_factory: Callable[[TenantConfig, Path], Any] | None = None,
                 template_home: str | Path | None = None,
                 environ: dict[str, str] | None = None) -> None:
        self.base_root = Path(base_root).expanduser().resolve()
        self.tenants_dir = (self.base_root / "tenants").resolve()
        self.tenants_dir.mkdir(parents=True, exist_ok=True)
        self.tenants = dict(tenants)
        self.brain_factory = brain_factory
        self.template_home = Path(template_home).expanduser().resolve() if template_home else None
        self.environ = dict(os.environ if environ is None else environ)
        self._daemons: dict[str, Any] = {}
        self._lock = threading.Lock()
        # chaves duplicadas entre tenants são ambíguas: falha fechada
        seen: dict[str, str] = {}
        for tenant_id, cfg in self.tenants.items():
            validate_tenant_id(tenant_id)
            for key_hash in cfg.key_hashes:
                if key_hash in seen:
                    raise TenantConfigError(
                        f"chave duplicada entre tenants {seen[key_hash]} e {tenant_id}")
                seen[key_hash] = tenant_id

    @classmethod
    def from_file(cls, base_root: str | Path, path: str | Path, *,
                  brain_factory: Callable[[TenantConfig, Path], Any] | None = None,
                  template_home: str | Path | None = None,
                  environ: dict[str, str] | None = None) -> "TenantManager":
        environ = dict(os.environ if environ is None else environ)
        config_path = Path(path)
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise TenantConfigError(f"não foi possível ler tenants file: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise TenantConfigError(f"tenants file com JSON inválido: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("tenants"), dict):
            raise TenantConfigError("tenants file deve ter objeto {'tenants': {...}}")
        extra = set(data) - {"tenants"}
        if extra:
            raise TenantConfigError(f"tenants file campos desconhecidos: {sorted(extra)}")
        if not data["tenants"]:
            raise TenantConfigError("tenants file não define nenhum tenant")
        tenants: dict[str, TenantConfig] = {}
        for tenant_id, raw in data["tenants"].items():
            tenants[tenant_id] = parse_tenant_config(tenant_id, raw, environ)
        return cls(base_root, tenants, brain_factory=brain_factory,
                   template_home=template_home, environ=environ)

    def authenticate(self, raw_key: str | None) -> str | None:
        """Retorna tenant_id para a chave ou None. Comparação em tempo constante."""
        if not raw_key or not isinstance(raw_key, str):
            return None
        candidate = sha256_text(raw_key)
        matched: str | None = None
        for tenant_id, cfg in self.tenants.items():
            for expected in cfg.key_hashes:
                if hmac.compare_digest(candidate, expected):
                    matched = tenant_id
        return matched

    def tenant_root(self, tenant_id: str) -> Path:
        validate_tenant_id(tenant_id)
        if tenant_id not in self.tenants:
            raise TenantConfigError(f"tenant desconhecido: {tenant_id}")
        candidate = (self.tenants_dir / tenant_id).resolve()
        try:
            candidate.relative_to(self.tenants_dir)
        except ValueError as exc:
            raise TenantConfigError("raiz de tenant fora do diretório de tenants") from exc
        return candidate

    def provision(self, tenant_id: str) -> Path:
        root = self.tenant_root(tenant_id)
        init_home(root, template=self.template_home)
        return root

    def _default_brain(self, cfg: TenantConfig, root: Path):
        if cfg.brain_type == "mock":
            return MockBrain()
        return OpenCodeBrain(root, model=cfg.model, binary=cfg.binary)

    def get_daemon(self, tenant_id: str):
        with self._lock:
            if tenant_id in self._daemons:
                return self._daemons[tenant_id]
            cfg = self.tenants.get(tenant_id)
            if cfg is None:
                raise TenantConfigError(f"tenant desconhecido: {tenant_id}")
            root = self.provision(tenant_id)
            try:
                if self.brain_factory is not None:
                    brain = self.brain_factory(cfg, root)
                else:
                    brain = self._default_brain(cfg, root)
            except TenantUnavailable:
                raise
            except Exception as exc:
                raise TenantUnavailable(f"falha ao iniciar tenant {tenant_id}: {type(exc).__name__}") from exc
            # import tardio evita ciclo (daemon importa tenants em fase de servidor)
            from .daemon import AgentDaemon
            daemon = AgentDaemon(root, brain=brain, tenant_id=tenant_id,
                                 quotas=cfg.quotas)
            self._daemons[tenant_id] = daemon
            return daemon

    def describe_tenants(self) -> list[dict[str, Any]]:
        """Metadados seguros para admin (nunca expõe chaves/hashes)."""
        return [
            {
                "tenant": tenant_id,
                "brain": cfg.brain_type,
                "model": cfg.model,
                "quotas": cfg.quotas.to_dict() if cfg.quotas else {},
            }
            for tenant_id, cfg in sorted(self.tenants.items())
        ]
