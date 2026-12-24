"""Model configuration: the only place that reads ``model.registry.json`` and env.

Two ways to load the endpoint and role table:

- ``ComponentModelConfig``: each component (such as viz-router,
  viz-static) owns its config.  The file is ``<dir>/model.registry.json``;
  ``<dir>`` is the component's default directory (normally its own
  ``config/``) unless the component's env variable (for example
  ``VIZ_STATIC_CONFIG_DIR``) names another one.  The real file is not
  committed; each component commits ``config/model.registry.example.json``
  with placeholder URLs.  viz-core ships no endpoints, models or URLs.
- Deprecated: the central root registry (``config/model.registry.json`` of
  the current working directory, or ``VIZ_REGISTRY_PATH``) read through
  ``registry()``, ``ModelRegistry`` and the module-level ``endpoint``/``role``/
  ``api_key``/``key_configured``/``jev_router``.  viz-router and viz-static still
  use it; it is cached until ``reset()``.

Keys live only in env variables; the registry stores variable names, and this
module never prints a key value.  ``os.environ`` is read only here.
"""

from __future__ import annotations

import json
import os
import math
import re
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Protocol

_DEFAULT_REGISTRY = os.path.join(os.getcwd(), "config", "model.registry.json")

_lock = threading.Lock()
_cache: dict[str, Any] | None = None


def reset() -> None:
    """清缓存（测试用；生产进程启动读一次）。Deprecated with ``registry()``."""
    global _cache
    with _lock:
        _cache = None


def registry(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """读 `model.registry.json`（可被 env `VIZ_REGISTRY_PATH` 改路径；读失败 = 启动硬失败）。

    Deprecated: a component loads its own file with ``ComponentModelConfig.load``.
    """
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        e = os.environ if env is None else env
        path = (e.get("VIZ_REGISTRY_PATH") or _DEFAULT_REGISTRY).strip() or _DEFAULT_REGISTRY
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError(f"registry 不是 JSON object: {path}")
        _cache = data
        return data


def jev_router(env: Mapping[str, str] | None = None) -> Any:
    """造一个 `jev.VizRouter`。key 只从 env 取。

    Deprecated: reads the ``jev`` block of the root registry;
    new code calls ``ModelClient.decide`` with a ``decisions`` role.
    """
    reg = registry(env)
    jev = reg.get("jev") or {}
    from . import jev as _jev

    return _jev.VizRouter(
        endpoint=str(jev.get("endpoint") or ""),
        model=str(jev.get("model") or ""),
        api_key="",
        api_key_env=str(jev.get("api_key_env") or "OPENROUTER_API_KEY"),
        timeout=float(jev.get("timeout") or 45.0),
        context_chars=int(jev.get("context_chars") or 8000),
        min_confidence=float(jev.get("min_confidence") or 0.5),
    )


def jev_key_configured(env: Mapping[str, str] | None = None) -> bool:
    """只报存在性，绝不外露值。Deprecated with ``jev_router()``."""
    return bool(jev_router(env).resolve_key())


# ── Endpoint and role table ────────────────────────────────────────────────
# ``ModelTable`` validates the ``endpoints`` block and the role fields
# (``endpoint``, ``api``, ``wall_s``, ``idle_s``) of one registry document.
# ``ComponentModelConfig`` and the deprecated ``ModelRegistry`` both use it.

ENDPOINT_KINDS = ("openai", "anthropic", "jev")
ROLE_APIS = ("chat", "responses", "messages", "decisions")
API_FOR_KIND = (
    ("openai", ("chat", "responses")),
    ("anthropic", ("messages",)),
    ("jev", ("decisions",)),
)
EFFORT_VALUES = ("", "none", "low", "high", "max")
DEFAULT_CONNECT_S = 10.0
DEFAULT_USER_AGENT = "gradus-viz/0.1"
JEV_MAX_WALL_S = 60.0


class ModelConfigError(ValueError):
    """A role or endpoint is missing from the registry or has an illegal field,
    or a component config file is missing or unreadable.

    The message names the role/endpoint and the field (and, for component
    config files, the file); it never carries a key.
    """


@dataclass(frozen=True)
class EndpointConfig:
    name: str
    kind: str                      # "openai" | "anthropic" | "jev"
    base_url: str
    api_key_env: str               # variable name only, never the value
    connect_s: float = DEFAULT_CONNECT_S
    user_agent: str = DEFAULT_USER_AGENT


@dataclass(frozen=True)
class RoleConfig:
    name: str
    endpoint: str
    model: str
    api: str                       # "chat" | "responses" | "messages" | "decisions"
    max_tokens: int                # > 0; 0 for decisions
    wall_s: float                  # stage wall clock, resend included
    idle_s: float                  # stream idle limit
    effort: str = ""
    json_mode: bool = False
    temperature: float | None = None


class ModelSource(Protocol):
    """What ``ModelClient`` reads: validated roles/endpoints and key values.

    Implemented by ``ComponentModelConfig`` and by the deprecated
    ``ModelRegistry`` class (its classmethods).
    """

    def endpoint(self, name: str) -> EndpointConfig: ...
    def role(self, name: str) -> RoleConfig: ...
    def api_key(self, endpoint_name: str) -> str: ...


class ModelTable:
    """Validates the ``endpoints`` and ``roles`` blocks of one registry document.

    ``source`` (a file path, or "" for the central root registry) prefixes every
    error message so that a failure names the file it came from.  ``env``
    supplies key values; only ``api_key`` reads it.
    """

    def __init__(self, doc: Mapping[str, Any], env: Mapping[str, str], source: str = "") -> None:
        self._doc = doc
        self._env = env
        self._source = source

    def _fail(self, what: str, name: str, why: str) -> ModelConfigError:
        prefix = f"{self._source}: " if self._source else ""
        return ModelConfigError(f"{prefix}{what} {name!r}: {why}")

    def _number(self, raw: Any, what: str, name: str, field: str) -> float:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise self._fail(what, name, f"{field} must be a number")
        value = float(raw)
        if not math.isfinite(value) or value <= 0:
            raise self._fail(what, name, f"{field} must be > 0")
        return value

    def _text(self, raw: Any, what: str, name: str, field: str) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise self._fail(what, name, f"{field} must be a non-empty string")
        return raw.strip()

    def _block(self, key: str) -> Mapping[str, Any]:
        block = self._doc.get(key)
        return block if isinstance(block, Mapping) else {}

    def endpoint_names(self) -> tuple[str, ...]:
        return tuple(self._block("endpoints"))

    def role_names(self) -> tuple[str, ...]:
        return tuple(self._block("roles"))

    def endpoint(self, name: str) -> EndpointConfig:
        """Return the validated endpoint ``name``; unknown or illegal → ModelConfigError."""
        raw = self._block("endpoints").get(name)
        if not isinstance(raw, Mapping):
            raise self._fail("endpoint", name, "not registered")
        kind = raw.get("kind")
        if kind not in ENDPOINT_KINDS:
            raise self._fail("endpoint", name, f"kind must be one of {ENDPOINT_KINDS}")
        connect = raw.get("connect_s")
        agent = raw.get("user_agent")
        if agent is not None and (not isinstance(agent, str) or not agent.strip()):
            raise self._fail("endpoint", name, "user_agent must be a non-empty string")
        return EndpointConfig(
            name=name,
            kind=str(kind),
            base_url=self._url(name, raw.get("base_url")),
            api_key_env=self._text(raw.get("api_key_env"), "endpoint", name, "api_key_env"),
            connect_s=(DEFAULT_CONNECT_S if connect is None
                       else self._number(connect, "endpoint", name, "connect_s")),
            user_agent=DEFAULT_USER_AGENT if agent is None else agent.strip(),
        )

    def _url(self, name: str, raw: Any) -> str:
        url = self._text(raw, "endpoint", name, "base_url")
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise self._fail("endpoint", name, "base_url must be an absolute http(s) URL")
        return url

    def role(self, name: str) -> RoleConfig:
        """Return the validated role ``name``; unknown or illegal → ModelConfigError."""
        raw = self._block("roles").get(name)
        if not isinstance(raw, Mapping):
            raise self._fail("role", name, "not registered")
        ep_name = self._text(raw.get("endpoint"), "role", name, "endpoint")
        ep = self.endpoint(ep_name)
        api = raw.get("api")
        if api not in ROLE_APIS:
            raise self._fail("role", name, f"api must be one of {ROLE_APIS}")
        if api not in dict(API_FOR_KIND)[ep.kind]:
            raise self._fail("role", name, f"api {api!r} does not match endpoint kind {ep.kind!r}")
        wall = self._number(raw.get("wall_s"), "role", name, "wall_s")
        effort, json_mode = self._effort_json(name, api, raw)
        if api == "decisions":
            if wall > JEV_MAX_WALL_S:
                raise self._fail("role", name, f"wall_s must be <= {JEV_MAX_WALL_S:g} for decisions")
            if raw.get("max_tokens") not in (None, 0):
                raise self._fail("role", name, "max_tokens must be 0 for decisions")
            idle_raw = raw.get("idle_s")
            idle = wall if idle_raw is None else self._number(idle_raw, "role", name, "idle_s")
            tokens = 0
        else:
            idle = self._number(raw.get("idle_s"), "role", name, "idle_s")
            if idle < ep.connect_s:
                # The pre-first-event window is idle_s and includes the connect.
                raise self._fail("role", name,
                                 f"idle_s must be >= endpoint connect_s ({ep.connect_s:g})")
            tokens = self._tokens(name, raw.get("max_tokens"))
        return RoleConfig(
            name=name, endpoint=ep_name,
            model=self._text(raw.get("model"), "role", name, "model"),
            api=str(api), max_tokens=tokens, wall_s=wall, idle_s=idle,
            effort=effort, json_mode=json_mode,
            temperature=self._temperature(name, api, raw.get("temperature")),
        )

    def _tokens(self, name: str, raw: Any) -> int:
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            raise self._fail("role", name, "max_tokens must be an integer > 0")
        return raw

    def _temperature(self, name: str, api: str, raw: Any) -> float | None:
        if raw is None:
            return None
        if api == "messages":
            raise self._fail("role", name, "messages api does not accept temperature")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise self._fail("role", name, "temperature must be a number or null")
        return float(raw)

    def _effort_json(self, name: str, api: str, raw: Mapping[str, Any]) -> tuple[str, bool]:
        effort = raw.get("effort", "")
        effort = "" if effort is None else effort
        if effort not in EFFORT_VALUES:
            raise self._fail("role", name, f"effort must be one of {EFFORT_VALUES}")
        json_mode = raw.get("json_mode", False)
        if not isinstance(json_mode, bool):
            raise self._fail("role", name, "json_mode must be a boolean")
        if api == "messages" and effort not in ("", "none"):
            raise self._fail("role", name, "messages api accepts only effort '' or 'none'")
        if api == "messages" and json_mode:
            raise self._fail("role", name, "messages api does not support json_mode")
        return str(effort), json_mode

    def api_key(self, endpoint_name: str) -> str:
        """Key value for ``endpoint_name`` ("" when unset). Only viz_core.llm calls this.

        The value is handed to an SDK constructor or request header and nothing else.
        """
        env_name = self.endpoint(endpoint_name).api_key_env
        return (self._env.get(env_name) or "").strip()

    def key_configured(self, endpoint_name: str) -> bool:
        """Diagnostics: whether the key variable is set. Never exposes the value."""
        return bool(self.api_key(endpoint_name))


class ModelRegistry:
    """Deprecated: the table of the central root registry.

    Use ``ComponentModelConfig`` in new code.  Stateless: every call reads the cached registry
    document via ``registry()``, so ``reset()`` (tests) is enough to pick up a
    different file.  Validation is lazy (per looked-up name).
    """

    @staticmethod
    def _table() -> ModelTable:
        return ModelTable(registry(), os.environ)

    @classmethod
    def endpoint(cls, name: str) -> EndpointConfig:
        """Return the validated endpoint ``name``; unknown or illegal → ModelConfigError."""
        return cls._table().endpoint(name)

    @classmethod
    def role(cls, name: str) -> RoleConfig:
        """Return the validated role ``name``; unknown or illegal → ModelConfigError."""
        return cls._table().role(name)

    @classmethod
    def api_key(cls, endpoint_name: str) -> str:
        """Key value for ``endpoint_name`` ("" when unset). Only viz_core.llm calls this."""
        return cls._table().api_key(endpoint_name)

    @classmethod
    def key_configured(cls, endpoint_name: str) -> bool:
        """Diagnostics: whether the key variable is set. Never exposes the value."""
        return cls._table().key_configured(endpoint_name)


# ── Component-owned config ─────────────────────────────────────────────────

CONFIG_FILE_NAME = "model.registry.json"
EXAMPLE_FILE_NAME = "model.registry.example.json"
TOP_LEVEL_KEYS = ("endpoints", "roles")
# Hosts reserved for documentation and tests (RFC 2606 / RFC 6761).
PLACEHOLDER_SUFFIXES = (".invalid", ".example", ".test", ".localhost")
PLACEHOLDER_HOSTS = ("localhost", "example.com", "example.net", "example.org")
ENV_NAME_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")


class ComponentModelConfig:
    """One component's validated ``model.registry.json``.

    Built only with ``load`` (directory resolution + file), ``from_file`` or
    ``check_example``; the constructor is private, so every instance has been
    validated.  The whole document is validated when loaded: top-level keys
    are ``endpoints`` and ``roles`` (plus ``_``-prefixed comment keys), and
    every endpoint and role must pass the same checks as ``ModelTable``.  Any
    failure raises ``ModelConfigError`` naming the file (and, from ``load``,
    where the directory came from).  Key values are read from ``env``
    (default ``os.environ``) only when ``api_key`` is called.

    Components pass an absolute ``default_dir`` anchored on their own source
    file, not on the working directory, e.g.
    ``Path(__file__).resolve().parents[n] / "config"``.

    Pass the instance to ``ModelClient(config=...)``.
    """

    def __init__(self, *_: Any, **__: Any) -> None:
        raise TypeError("ComponentModelConfig is built by load(), from_file() or "
                        "check_example(); the constructor is private")

    @classmethod
    def _from_table(cls, path: Path, table: ModelTable) -> "ComponentModelConfig":
        config = cls.__new__(cls)
        config.path = path
        config._table = table
        config.validate()
        return config

    # ── construction ────────────────────────────────────────────────────────
    @staticmethod
    def resolve_dir(default_dir: str | Path, env_var: str,
                    env: Mapping[str, str] | None = None) -> Path:
        """The config directory: ``env[env_var]`` when set and non-blank, else
        ``default_dir``.  Relative paths resolve against the working directory,
        so components pass an absolute ``default_dir`` (see the class doc)."""
        return ComponentModelConfig._resolve(default_dir, env_var, env)[0]

    @staticmethod
    def _resolve(default_dir: str | Path, env_var: str,
                 env: Mapping[str, str] | None) -> tuple[Path, str]:
        """``(directory, origin)``; ``origin`` is ``"env NAME=value"`` or
        ``"default <dir>"`` and goes into every load error."""
        if not isinstance(env_var, str) or not env_var.strip():
            raise ModelConfigError("env_var must name an environment variable")
        source = os.environ if env is None else env
        override = (source.get(env_var) or "").strip()
        if override:
            directory = Path(override).expanduser().absolute()
            return directory, f"env {env_var}={override}"
        directory = Path(default_dir).expanduser().absolute()
        return directory, f"default {directory}"

    @classmethod
    def load(cls, default_dir: str | Path, env_var: str, *,
             env: Mapping[str, str] | None = None) -> "ComponentModelConfig":
        """Load ``<dir>/model.registry.json`` with ``dir`` from ``resolve_dir``.

        ``default_dir`` should be absolute and anchored on the component's
        ``__file__``.  A missing file raises ``ModelConfigError`` naming the
        full path looked for, where the directory came from (``env NAME=value``
        or ``default <dir>``), ``env_var`` and the example file to copy (in
        ``default_dir``).  ``env_var`` naming a file instead of a directory has
        its own error.  Bad JSON and failed validation name the file and the
        same origin.
        """
        source = os.environ if env is None else env
        directory, origin = cls._resolve(default_dir, env_var, source)
        if directory.exists() and not directory.is_dir():
            raise ModelConfigError(
                f"{env_var} must name a directory holding {CONFIG_FILE_NAME}, "
                f"but {directory} is a file ({origin})")
        path = directory / CONFIG_FILE_NAME
        if not path.is_file():
            example = Path(default_dir).expanduser().absolute() / EXAMPLE_FILE_NAME
            raise ModelConfigError(
                f"model config not found: {path} (directory from {origin}). "
                f"Copy {example} to {path} and fill in real endpoints, "
                f"or set {env_var} to a directory that holds {CONFIG_FILE_NAME}.")
        return cls._read(path, source, origin)

    @classmethod
    def from_file(cls, path: str | Path, *,
                  env: Mapping[str, str] | None = None) -> "ComponentModelConfig":
        """Read and fully validate one registry file (any file name)."""
        return cls._read(Path(path), os.environ if env is None else env, "")

    @classmethod
    def _read(cls, path: Path, env: Mapping[str, str], origin: str) -> "ComponentModelConfig":
        file = path.expanduser().absolute()
        label = f"{file} ({origin})" if origin else str(file)
        try:
            text = file.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ModelConfigError(
                f"{label}: not valid UTF-8 (byte offset {exc.start})") from None
        except OSError as exc:
            raise ModelConfigError(
                f"{label}: cannot read ({type(exc).__name__}: {exc.strerror})") from None
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ModelConfigError(
                f"{label}: invalid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"
            ) from None
        return cls._from_table(file, ModelTable(cls._shape(label, doc), env, label))

    @staticmethod
    def _shape(file: str, doc: Any) -> Mapping[str, Any]:
        if not isinstance(doc, Mapping):
            raise ModelConfigError(f"{file}: top level must be a JSON object")
        for key in doc:
            if key not in TOP_LEVEL_KEYS and not str(key).startswith("_"):
                raise ModelConfigError(
                    f"{file}: unknown top-level key {key!r}; allowed: {TOP_LEVEL_KEYS}")
        for key in TOP_LEVEL_KEYS:
            if not isinstance(doc.get(key), Mapping):
                raise ModelConfigError(f"{file}: {key!r} must be a JSON object")
        return doc

    @classmethod
    def check_example(cls, path: str | Path,
                      roles: tuple[str, ...] = ()) -> "ComponentModelConfig":
        """CI helper for a component's committed example file.

        Validates it like a real config (no keys needed), requires every name
        in ``roles`` to be registered, forbids userinfo/credentials in every
        ``base_url``, and requires every ``base_url`` host to be a reserved
        placeholder, so that no real endpoint or credential is committed:
        ``*.invalid``, ``*.example``, ``*.test``, ``*.localhost``,
        ``localhost``, and ``example.com``/``example.net``/``example.org`` with
        their subdomains.  Every ``api_key_env`` must be a variable name
        (``^[A-Z_][A-Z0-9_]*$``), never a key value.  Returns the loaded config.
        """
        config = cls.from_file(path, env={})
        for name in roles:
            config.role(name)
        for name in config.endpoint_names():
            ep = config.endpoint(name)
            if not ENV_NAME_PATTERN.match(ep.api_key_env):
                raise ModelConfigError(
                    f"{config.path}: endpoint {name!r}: api_key_env must be an "
                    f"environment variable name matching {ENV_NAME_PATTERN.pattern}")
            parsed = urllib.parse.urlsplit(ep.base_url)
            if parsed.username is not None or parsed.password is not None:
                raise ModelConfigError(
                    f"{config.path}: endpoint {name!r}: example base_url must not "
                    f"contain userinfo/credentials")
            host = (parsed.hostname or "").lower()
            if not cls._placeholder(host):
                raise ModelConfigError(
                    f"{config.path}: endpoint {name!r}: example base_url host {host!r} "
                    f"is not a placeholder (use e.g. https://provider.invalid/v1)")
        return config

    @staticmethod
    def _placeholder(host: str) -> bool:
        if host in PLACEHOLDER_HOSTS or host.endswith(PLACEHOLDER_SUFFIXES):
            return True
        return any(host.endswith("." + base) for base in PLACEHOLDER_HOSTS)

    # ── lookups (ModelSource) ───────────────────────────────────────────────
    def validate(self) -> None:
        """Validate every endpoint and role; raises ModelConfigError naming the file."""
        for name in self.endpoint_names():
            self._table.endpoint(name)
        for name in self.role_names():
            self._table.role(name)

    def endpoint_names(self) -> tuple[str, ...]:
        return self._table.endpoint_names()

    def role_names(self) -> tuple[str, ...]:
        return self._table.role_names()

    def endpoint(self, name: str) -> EndpointConfig:
        return self._table.endpoint(name)

    def role(self, name: str) -> RoleConfig:
        return self._table.role(name)

    def api_key(self, endpoint_name: str) -> str:
        """Key value ("" when unset); only viz_core.llm calls this."""
        return self._table.api_key(endpoint_name)

    def key_configured(self, endpoint_name: str) -> bool:
        """Diagnostics: whether the key variable is set. Never exposes the value."""
        return self._table.key_configured(endpoint_name)

    def __repr__(self) -> str:
        return f"ComponentModelConfig(path={str(self.path)!r})"


# Deprecated module-level accessors of the root registry.
endpoint = ModelRegistry.endpoint
role = ModelRegistry.role
api_key = ModelRegistry.api_key
key_configured = ModelRegistry.key_configured


__all__ = [
    "registry",
    "jev_router",
    "jev_key_configured",
    "reset",
    "SimpleNamespace",
    "ModelConfigError",
    "EndpointConfig",
    "RoleConfig",
    "ModelSource",
    "ModelTable",
    "ModelRegistry",
    "ComponentModelConfig",
    "CONFIG_FILE_NAME",
    "EXAMPLE_FILE_NAME",
    "endpoint",
    "role",
    "api_key",
    "key_configured",
]
