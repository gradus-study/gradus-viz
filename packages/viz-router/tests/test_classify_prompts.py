"""Jev classify prompts/routes are data assets, not Python literals."""
from __future__ import annotations

import json
from pathlib import Path

from viz_router.classify.prompts import (
    channel_labels,
    channel_questions,
    route_manifest,
    template_prompt,
)


def test_package_route_manifest_is_loaded_and_used():
    routes = route_manifest()
    labels = channel_labels()
    assert {r["channel"] for r in routes} == {
        "none", "chart", "diagram", "engine"}
    assert labels == ("none", "chart", "diagram", "engine")
    questions = channel_questions()
    assert questions["channel"]["type"] == "choice"
    assert set(questions["channel"]["criteria"]) == set(labels)
    assert questions["confidence"]["type"] == "noul"
    assert "criteria" not in questions["confidence"]


def test_temp_route_manifest_adds_candidate_without_code_change(tmp_path: Path):
    override = tmp_path / "prompts"
    (override / "jev").mkdir(parents=True)
    routes = {
        "version": 1,
        "routes": [
            {"channel": "fake_route", "label": "Fake", "description": "fake route",
             "capabilities": ["fake"], "priority": 1},
        ],
    }
    (override / "jev" / "routes.json").write_text(json.dumps(routes), encoding="utf-8")
    env = {"VIZ_PROMPTS_DIR": str(override)}
    assert channel_labels(env) == ("fake_route",)
    questions = channel_questions(env)
    assert list(questions["channel"]["criteria"]) == ["fake_route"]


def test_template_question_assets_are_externalized():
    flat = template_prompt("template_flat")
    choose = template_prompt("template_choose")
    assert "custom" in flat and "meta_criterion" in flat
    assert flat["confidence"]["type"] == "noul"
    assert choose["confidence"]["type"] == "noul"


def test_channel_question_offers_no_animation():
    questions = channel_questions()
    texts = [questions["channel"]["instructions"], *questions["channel"]["criteria"].values()]
    assert not [text for text in texts if "动画" in text]
