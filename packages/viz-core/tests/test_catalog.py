import dataclasses

import pytest

from viz_core import (
    CAPABILITIES, RENDERERS, STANDARD_CATEGORIES, BatchOptionsProvider,
    CapabilityProvider,
    CategorySpec, Problem, RenderResult, merge_catalog,
)


def spec(**kw):
    base = dict(
        category="chart", title="图表", applies=("data",), not_applies=(),
        facts_needed=("numbers",), example="bar", channel="static",
        capability="static", media_type="text/html", renderer="html",
        status="available")
    base.update(kw)
    return CategorySpec(**base)


class Prov:
    def __init__(self, name, specs):
        self.name = name
        self._specs = specs

    def capabilities(self):
        return self._specs


class Plain:
    name = "plain"


class BatchProv(Prov):
    def batch_options(self, spec, *, what, facts, steps):
        return {}


def test_problem_valid_and_frozen():
    p = Problem("a.b:c-1_x", "msg")
    assert p.code == "a.b:c-1_x"
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.code = "x"


@pytest.mark.parametrize("code", ["", "1abc", "a b", "-x", "a/b"])
def test_problem_rejects_bad_code(code):
    with pytest.raises(ValueError):
        Problem(code, "m")


def test_spec_valid_defaults():
    s = spec()
    assert s.template == ""
    assert set(STANDARD_CATEGORIES) == {
        "diagram", "chart", "clip", "geogebra", "structure3d"}
    assert "static" in CAPABILITIES and "html" in RENDERERS


def test_spec_nonstandard_category_allowed():
    assert spec(category="new_kind").category == "new_kind"


@pytest.mark.parametrize("kw", [
    {"category": ""}, {"category": "9x"},
    {"applies": ()}, {"facts_needed": ()}, {"example": ""}, {"channel": ""},
    {"capability": "nope"}, {"renderer": "nope"}, {"status": "done"},
])
def test_spec_rejects_invalid(kw):
    with pytest.raises(ValueError):
        spec(**kw)


def test_spec_not_applies_may_be_empty_and_planned_ok():
    assert spec(not_applies=(), status="planned").status == "planned"


def test_merge_order_and_skip_unimplemented():
    a = Prov("A", [spec(category="x1"), spec(category="x2")])
    b = Prov("B", [spec(category="x1", template="t")])
    out = merge_catalog([a, Plain(), b])
    assert [(s.category, s.template) for s in out] == [
        ("x1", ""), ("x2", ""), ("x1", "t")]
    assert isinstance(a, CapabilityProvider)
    assert not isinstance(Plain(), CapabilityProvider)
    assert merge_catalog([Plain()]) == ()


def test_merge_conflict_names_both():
    a = Prov("alpha", [spec()])
    b = Prov("beta", [spec()])
    with pytest.raises(ValueError) as e:
        merge_catalog([a, b])
    assert "alpha" in str(e.value) and "beta" in str(e.value)


def test_merge_conflict_within_one_provider():
    a = Prov("alpha", [spec(), spec()])
    with pytest.raises(ValueError):
        merge_catalog([a])


def test_render_result_findings_default_and_old_fields():
    r = RenderResult(ok=True)
    assert r.findings == ()
    assert r.problems == () and r.next == "" and r.bytes is None
    assert r.pfast is None and r.routing == {}
    names = [f.name for f in dataclasses.fields(RenderResult)]
    assert names[-1] == "findings" and names[-2] == "routing"
    r2 = RenderResult(ok=False, findings=(Problem("e1", "m"),))
    assert r2.findings[0].code == "e1"


# --- revision 1 ---
import json


def test_trailing_newline_rejected():
    with pytest.raises(ValueError):
        Problem("a\n", "m")
    with pytest.raises(ValueError):
        spec(category="a\n")


@pytest.mark.parametrize("kw", [
    {"applies": "ab"}, {"applies": ["a"]}, {"not_applies": ["a"]},
    {"facts_needed": "x"}, {"applies": (1,)},
    {"title": 3}, {"example": 5}, {"channel": None}, {"media_type": 1},
])
def test_spec_rejects_bad_types(kw):
    with pytest.raises(ValueError):
        spec(**kw)


def test_problem_message_must_be_str():
    with pytest.raises(ValueError):
        Problem("e1", 5)


@pytest.mark.parametrize("name", [None, ""])
def test_merge_name_fallback_to_class(name):
    class A(Prov):
        pass

    class B(Prov):
        pass

    a, b = A(name, [spec()]), B(name, [spec()])
    with pytest.raises(ValueError) as e:
        merge_catalog([a, b])
    assert "A" in str(e.value) and "B" in str(e.value)


def test_spec_dict_round_trip():
    s = spec(not_applies=("n",), template="t")
    d = json.loads(json.dumps(s.to_dict()))
    assert isinstance(d["applies"], list)
    assert CategorySpec.from_dict(d) == s
    d["status"] = "bogus"
    with pytest.raises(ValueError):
        CategorySpec.from_dict(d)


def test_batch_options_provider_checks_for_the_method():
    assert isinstance(BatchProv("batch", ()), BatchOptionsProvider)
    assert not isinstance(Prov("plain", ()), BatchOptionsProvider)
    assert not isinstance(Plain(), BatchOptionsProvider)
