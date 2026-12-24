"""Shared prompt loader: deterministic precedence + live temp overrides."""
from __future__ import annotations

from pathlib import Path

from viz_core.prompts import PromptLoader, load_text


def test_env_override_beats_package_default_and_changes_composition(tmp_path: Path):
    package = tmp_path / "package"
    default = package / "prompts" / "role"
    default.mkdir(parents=True)
    (default / "sp.md").write_text("DEFAULT SP", encoding="utf-8")
    (default / "constraints.md").write_text("DEFAULT C", encoding="utf-8")

    override = tmp_path / "override"
    (override / "role").mkdir(parents=True)
    (override / "role" / "sp.md").write_text("OVERRIDE SP", encoding="utf-8")
    loader = PromptLoader(package, env={"VIZ_PROMPTS_DIR": str(override)})
    assert loader.read_text("role/sp.md") == "OVERRIDE SP"
    assert loader.read_text("role/constraints.md") == "DEFAULT C"
    assert loader.compose(("role/sp.md", "role/constraints.md")) == "OVERRIDE SP\n\nDEFAULT C"

    (override / "role" / "sp.md").write_text("EDITED", encoding="utf-8")
    assert loader.compose(("role/sp.md", "role/constraints.md")).startswith("EDITED")
    assert load_text(package, "role/sp.md", env={"VIZ_PROMPTS_DIR": str(override)}) == "EDITED"


def test_env_path_order_is_deterministic(tmp_path: Path):
    first, second = tmp_path / "first", tmp_path / "second"
    (first / "x").mkdir(parents=True)
    (second / "x").mkdir(parents=True)
    (first / "x" / "a.md").write_text("FIRST", encoding="utf-8")
    (second / "x" / "a.md").write_text("SECOND", encoding="utf-8")
    loader = PromptLoader(tmp_path / "pkg", env={"VIZ_PROMPTS_DIR": "%s:%s" % (first, second)})
    assert loader.read_text("x/a.md") == "FIRST"


# ---- require_*, built, fill --------------------------------------------------

import hashlib  # noqa: E402
import json  # noqa: E402

import pytest  # noqa: E402

from viz_core.prompts import PromptAsset, PromptMissing  # noqa: E402


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _package_with_build(tmp_path: Path, version: str = "sb-4.0") -> Path:
    package = tmp_path / "pkg"
    _write(package / "prompts" / "build" / "sp.md", "BUILT SP\n")
    _write(package / "prompts" / "build" / "VERSIONS.json",
           json.dumps({"builds": {"sp": {"version": version, "sha256": "x"}}}))
    return package


def test_require_text_and_json_read_or_raise(tmp_path: Path):
    package = tmp_path / "pkg"
    _write(package / "prompts" / "a" / "sp.md", "SP")
    _write(package / "prompts" / "a" / "q.json", '{"k": [1, 2]}')
    loader = PromptLoader(package, env={})
    assert loader.require_text("a/sp.md") == "SP"
    assert loader.require_json("a/q.json") == {"k": [1, 2]}
    with pytest.raises(PromptMissing, match="a/missing.md"):
        loader.require_text("a/missing.md")
    with pytest.raises(PromptMissing):
        loader.require_json("a/missing.json")
    with pytest.raises(LookupError):
        loader.require_text("")
    # optional readers keep their defaults
    assert loader.read_text("a/missing.md", "dflt") == "dflt"
    assert loader.read_json("a/missing.json", {"d": 1}) == {"d": 1}


def test_require_text_follows_override_precedence(tmp_path: Path):
    package = tmp_path / "pkg"
    _write(package / "prompts" / "a" / "sp.md", "PKG")
    override = tmp_path / "ovr"
    _write(override / "a" / "sp.md", "OVR")
    assert PromptLoader(package, env={"VIZ_PROMPTS_DIR": str(override)}).require_text(
        "a/sp.md") == "OVR"


def test_built_reads_package_artifact_with_version_and_sha(tmp_path: Path):
    package = _package_with_build(tmp_path)
    asset = PromptLoader(package, env={}).built("sp")
    assert isinstance(asset, PromptAsset)
    assert asset == PromptAsset(
        text="BUILT SP\n", version="sb-4.0",
        sha256=hashlib.sha256(b"BUILT SP\n").hexdigest(), source="package")


def test_built_from_override_dir_has_override_version(tmp_path: Path):
    package = _package_with_build(tmp_path)
    override = tmp_path / "ovr"
    _write(override / "build" / "sp.md", "OVERRIDE SP")
    asset = PromptLoader(package, env={"VIZ_PROMPTS_DIR": str(override)}).built("sp")
    assert (asset.text, asset.version, asset.source) == ("OVERRIDE SP", "override", "override")
    assert asset.sha256 == hashlib.sha256(b"OVERRIDE SP").hexdigest()


def test_built_has_no_cache(tmp_path: Path):
    package = _package_with_build(tmp_path)
    loader = PromptLoader(package, env={})
    assert loader.built("sp").text == "BUILT SP\n"
    _write(package / "prompts" / "build" / "sp.md", "EDITED")
    _write(package / "prompts" / "build" / "VERSIONS.json",
           json.dumps({"builds": {"sp": {"version": "sb-4.1"}}}))
    asset = loader.built("sp")
    assert (asset.text, asset.version) == ("EDITED", "sb-4.1")


def test_built_missing_text_or_version_raises(tmp_path: Path):
    package = _package_with_build(tmp_path)
    loader = PromptLoader(package, env={})
    with pytest.raises(PromptMissing, match="build/other.md"):
        loader.built("other")
    _write(package / "prompts" / "build" / "other.md", "OTHER")
    with pytest.raises(PromptMissing, match="no version"):
        loader.built("other")
    (package / "prompts" / "build" / "VERSIONS.json").unlink()
    with pytest.raises(PromptMissing, match="versions missing"):
        loader.built("sp")


@pytest.mark.parametrize("name", ["", "../x", "a/b", ".hidden", None])
def test_built_rejects_bad_names(tmp_path: Path, name):
    with pytest.raises(ValueError):
        PromptLoader(tmp_path, env={}).built(name)


def test_fill_replaces_placeholders_once():
    text = "Hi {{name}}, n={{n}}; again {{name}}."
    assert PromptLoader.fill(text, {"name": "A", "n": 3}) == "Hi A, n=3; again A."
    # values are not re-scanned
    assert PromptLoader.fill("{{a}}", {"a": "{{b}}"}) == "{{b}}"


def test_fill_unknown_placeholder_raises_and_lists_all():
    with pytest.raises(ValueError, match=r"\{\{x\}\}, \{\{y\}\}"):
        PromptLoader.fill("{{y}} {{x}} {{ok}}", {"ok": 1})


def test_fill_ignores_unused_variables_and_non_placeholders():
    text = 'ids bar_{0..9} {{0..9}} {"a":{"b":1}} { {x} }'
    assert PromptLoader.fill(text, {"unused": 1}) == text
    loader = PromptLoader("/nonexistent", env={})
    assert loader.fill("{{v}}", {"v": "ok"}) == "ok"   # also callable on an instance


# ---- edge cases --------------------------------------------------------------


@pytest.mark.parametrize("rel", ["../secret.md", "a/../../secret.md", "x/../a/sp.md",
                                 "/../secret.md"])
def test_paths_with_dotdot_never_escape_or_resolve(tmp_path: Path, rel: str):
    package = tmp_path / "pkg"
    _write(package / "prompts" / "a" / "sp.md", "SP")
    _write(package / "secret.md", "SECRET")
    _write(tmp_path / "secret.md", "SECRET")
    loader = PromptLoader(package, env={})
    assert loader.resolve(rel) is None
    assert loader.read_text(rel, "miss") == "miss"
    assert loader.read_json(rel, "miss") == "miss"
    with pytest.raises(PromptMissing):
        loader.require_text(rel)
    with pytest.raises(PromptMissing):
        loader.require_json(rel)


def test_absolute_path_is_read_under_the_root_not_the_filesystem(tmp_path: Path):
    outside = tmp_path / "etc" / "x"
    _write(outside, "OUTSIDE")
    package = tmp_path / "pkg"
    loader = PromptLoader(package, env={})
    for rel in (str(outside), "/etc/x"):
        assert loader.read_text(rel, "miss") == "miss"
        with pytest.raises(PromptMissing):
            loader.require_text(rel)
    _write(package / "prompts" / "etc" / "x", "INSIDE")
    assert loader.require_text("/etc/x") == "INSIDE"     # leading "/" is stripped


def test_symlinked_asset_inside_a_root_still_reads(tmp_path: Path):
    real = tmp_path / "real.md"
    _write(real, "LINKED")
    package = tmp_path / "pkg"
    (package / "prompts").mkdir(parents=True)
    (package / "prompts" / "l.md").symlink_to(real)
    assert PromptLoader(package, env={}).require_text("l.md") == "LINKED"


@pytest.mark.parametrize("text", ["{{ name }}", "{{name }}", "{{\tname}}", "a {{ x}} {{ok}}"])
def test_fill_rejects_whitespace_inside_placeholders(text: str):
    with pytest.raises(ValueError, match="malformed"):
        PromptLoader.fill(text, {"name": 1, "x": 2, "ok": 3})


def test_built_sha_is_of_the_file_bytes(tmp_path: Path):
    package = _package_with_build(tmp_path)
    raw = b"line one\r\nline two\r\n"
    (package / "prompts" / "build" / "sp.md").write_bytes(raw)
    asset = PromptLoader(package, env={}).built("sp")
    assert asset.text == raw.decode("utf-8")          # no newline translation
    assert asset.sha256 == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("doc", ["[]", '"x"', '{"builds": []}', '{"builds": "x"}',
                                 '{"builds": {"sp": "sb-4.0"}}',
                                 '{"builds": {"sp": {"version": 4}}}', "{not json"])
def test_malformed_versions_json_is_prompt_missing(tmp_path: Path, doc: str):
    package = _package_with_build(tmp_path)
    (package / "prompts" / "build" / "VERSIONS.json").write_text(doc, encoding="utf-8")
    with pytest.raises(PromptMissing):
        PromptLoader(package, env={}).built("sp")
