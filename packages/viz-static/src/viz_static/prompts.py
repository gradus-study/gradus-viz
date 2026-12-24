"""Prompt-asset access for the static provider.

All role system/user wording and the Jev template-choice payload live under
``packages/viz-static/prompts/``.  The loader itself is owned by
``viz_core.prompts`` so every package follows the same search precedence
(``VIZ_PROMPTS_DIR`` first, then this package's ``prompts/`` directory).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from viz_core.prompts import PromptLoader

PACKAGE_ROOT = Path(__file__).resolve().parent

ROLE_SP = "roles/%s/sp.md"
ROLE_CONSTRAINTS = "roles/%s/constraints.md"
ROLE_USER = "roles/%s/user.md"
ROLE_PROBLEMS = "roles/%s/problems.md"
PERSONA = "personas/%s.md"
JEV_QUESTIONS = "jev/%s/questions.json"


def _loader(env: Mapping[str, str] | None = None) -> PromptLoader:
    return PromptLoader(PACKAGE_ROOT, env)


def persona_from_env(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return str(source.get("VIZ_PERSONA") or "").strip()


def load_role_prompt(role: str, *, persona: str = "",
                     env: Mapping[str, str] | None = None) -> str:
    """Compose role identity -> optional constraints -> optional persona overlay."""
    loader = _loader(env)
    parts = [ROLE_SP % role]
    if loader.resolve(ROLE_CONSTRAINTS % role) is not None:
        parts.append(ROLE_CONSTRAINTS % role)
    selected = str(persona or "").strip()
    if selected and loader.resolve(PERSONA % selected) is not None:
        parts.append(PERSONA % selected)
    return loader.compose(parts)


def load_role_user(role: str, *, env: Mapping[str, str] | None = None) -> str:
    return _loader(env).read_text(ROLE_USER % role).strip()


def load_role_problems(role: str, *, env: Mapping[str, str] | None = None) -> str:
    return _loader(env).read_text(ROLE_PROBLEMS % role).strip()


def load_question_asset(decision: str = "template_choice",
                        env: Mapping[str, str] | None = None) -> dict[str, Any]:
    data = _loader(env).read_json(JEV_QUESTIONS % decision, default={})
    return data if isinstance(data, dict) else {}


def load_jev_instructions(decision: str = "template_choice", *,
                          asset: str = "",
                          env: Mapping[str, str] | None = None) -> str:
    if asset:
        return _loader(env).read_text(asset).strip()
    return _loader(env).read_text(
        "jev/%s/instructions.md" % decision).strip()


__all__ = [
    "PACKAGE_ROOT",
    "load_jev_instructions",
    "load_question_asset",
    "load_role_prompt",
    "load_role_problems",
    "load_role_user",
    "persona_from_env",
]
