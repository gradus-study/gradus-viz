"""``data_ref`` read/bind regressions."""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from viz_core.files import FileSourceError
from viz_core.files.dir_source import CsvTableBinder, DirFileReader


def test_data_ref_binding_roundtrip(tmp_path: Path) -> None:
    job = tmp_path
    (job / "table").mkdir()
    (job / "attach").mkdir()
    (job / "table" / "t1.csv").write_bytes(
        "月份,营收,成本\n1月,100,80\n2月,120,85\n".encode("utf-8"))
    (job / "attach" / "原始.tsv").write_bytes("x\ty\n1\t2.5\n".encode("utf-8"))
    (job / "secret.csv").write_bytes("a\n1\n".encode("utf-8"))

    rd = DirFileReader(job)
    p, blob = rd.read("table/t1.csv")
    assert p.name == "t1.csv" and "营收".encode() in blob
    p2, _ = rd.read("原始.tsv")
    assert p2.name == "原始.tsv"
    for bad in ("../secret.csv", "/etc/passwd"):
        with pytest.raises(FileSourceError):
            rd.read(bad)
    with pytest.raises(FileSourceError, match="找不到"):
        rd.read("table/没有.csv")

    data, preview = CsvTableBinder().bind("t1.csv", blob)
    assert data["x"] == ["1月", "2月"]
    assert data["y"] == [[100, 120], [80, 85]]
    assert data["names"] == ["营收", "成本"]
    assert preview["columns"] == ["月份", "营收", "成本"]
    assert preview["n_rows"] == 2

    d2, _ = CsvTableBinder().bind("原始.tsv", (job / "attach" / "原始.tsv").read_bytes())
    assert d2["y"] == [2.5] and d2["x"] == [1] and "names" not in d2

    with pytest.raises(FileSourceError, match="转成 CSV"):
        CsvTableBinder().bind("报告.pdf", b"%PDF-1.4")
    with pytest.raises(FileSourceError, match="0 行"):
        CsvTableBinder().bind("空.csv", b"")

    try:
        import pandas as pd
    except ImportError:  # pragma: no cover - optional dependency
        pytest.skip("openpyxl/pandas not installed")
    df = pd.DataFrame({"x": ["一", "二"], "v": [3, 4]})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False)
    d3, _ = CsvTableBinder().bind("表.xlsx", buf.getvalue())
    assert d3["x"] == ["一", "二"] and d3["y"] == [3, 4]
