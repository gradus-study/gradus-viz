"""`data_ref` 落点 —— 作业目录内文件读取（`DirFileReader`，适配器）+ 表格绑定（`CsvTableBinder`，服务）。

两条来路共用这一个读取口：表格文件直接指过来（`data_ref="attach/a.csv"`），或者调用方先把
pdf/docx/pptx 里的表格转成 CSV（`data_ref="table/x.csv"`）。谁把文件放进去，与读取和绑定无关。

`data_ref` 只能指向**本作业目录**内的文件 ——
绝对路径、`..`、跨作业一律拒绝。作业目录本身已经过 `JobStore.resolve` 的双重校验，
本模块在它之下再做一层相对路径防线。
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from viz_core.files import FileNotFoundInSource, FileSourceError

# 允许绑定成 `data` 的扩展名（其余格式报"可照做"的错——模型该先转换）。
BINDABLE_SUFFIXES = (".csv", ".tsv", ".xlsx", ".xls")

_SAFE_NAME_RE = re.compile(r"^[\w.\-一-龥]+$")


class DirFileReader:
    """读**一个作业目录内**的文件（适配器）。路径安全在构造时已由 `JobStore` 保证，
    本类只补相对路径防线：拒绝绝对路径 / `..` / 越出作业目录。"""

    def __init__(self, job_dir: Path) -> None:
        self._job = Path(job_dir).resolve()

    def read(self, data_ref: str) -> tuple[Path, bytes]:
        """解析 `data_ref` 并返回 `(绝对路径, 字节)`。取不到/不合法 → `FileSourceError` 子类。

        解析顺序：原样（相对作业根）→ `table/` 前缀 → `attach/` 前缀
        （注入行教模型用 `table/…` 或 `attach/…`，但裸文件名也兜住）。
        """
        ref = (data_ref or "").strip().strip("/")
        if not ref:
            raise FileNotFoundInSource("data_ref 为空")
        cand = Path(ref)
        if cand.is_absolute() or ".." in cand.parts:
            raise FileSourceError(
                f"非法 data_ref {data_ref!r}：必须是不带 `..` 的作业目录相对路径")
        for try_ref in (cand, Path("table") / cand, Path("attach") / cand):
            target = (self._job / try_ref).resolve()
            if self._job != target and self._job not in target.parents:
                raise FileSourceError(f"data_ref 越出作业目录：{data_ref!r}")
            if target.is_file():
                return target, target.read_bytes()
        raise FileNotFoundInSource(
            f"作业目录里找不到 {data_ref!r}（找过原样、table/、attach/ 三处）。"
            "请先用终端工具确认文件已生成，再核对 data_ref 拼写。")


class CsvTableBinder:
    """表格字节 → kit 数据契约 `{x, y, names}`（服务；给定字节即纯函数）。

    绑定策略：第一列 = x，其余列 = y（每列一条线），names = 表头。
    两列表退化为单序列（`y` 不套数组）—— 与 `LineParams`/`BarParams` 的两形态一致。
    数字列能转数值就转；转不了的保留原字符串（模板侧能画分类轴）。
    """

    def bind(self, filename: str, content: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
        """返回 `(data, preview)`。`preview` = {columns, rows(前2行), n_rows}（回执用）。"""
        suffix = Path(filename).suffix.lower()
        if suffix not in BINDABLE_SUFFIXES:
            raise FileSourceError(
                f"暂不支持直接绑定 {suffix or '(无扩展名)'}；"
                "请先用终端工具把表格转成 CSV 写到作业目录 table/ 下，再 data_ref 引用它")
        rows = self._rows(filename, content)
        if not rows:
            raise FileSourceError(f"{filename} 解析出 0 行数据 —— 检查文件内容是否为空")
        header = [str(h) for h in rows[0]]
        body = rows[1:]
        if not body:
            raise FileSourceError(f"{filename} 只有表头没有数据行")
        cols = list(zip(*body)) if body else ()
        if len(header) < 2:
            raise FileSourceError(
                f"{filename} 只有 {len(header)} 列；绑定需要 ≥2 列（第 1 列 x，其余 y）。"
                "请在终端里整理列序后重试")
        x = [self._num(v) for v in cols[0]]
        y_cols = [[self._num(v) for v in cols[i]] for i in range(1, len(cols))]
        names = header[1:]
        data: dict[str, Any] = {"x": x}
        data["y"] = y_cols[0] if len(y_cols) == 1 else y_cols
        if len(y_cols) > 1:
            data["names"] = names
        preview = {"columns": header, "rows": [list(r) for r in body[:2]], "n_rows": len(body)}
        return data, preview

    def _rows(self, filename: str, content: bytes) -> list[list[Any]]:
        suffix = Path(filename).suffix.lower()
        if suffix in (".xlsx", ".xls"):
            import pandas as pd          # 函数内 import（与 kit/deps.py 同口径）

            df = pd.read_excel(io.BytesIO(content), header=0)
            return [[c for c in df.columns]] + df.astype(object).where(df.notna(), None).values.tolist()
        text = content.decode("utf-8-sig", "replace")
        sep = "\t" if suffix == ".tsv" else None       # None → csv.Sniffer 自动认逗号/分号
        if sep is None:
            try:
                sep = csv.Sniffer().sniff(text[:2048]).delimiter
            except csv.Error:
                sep = ","
        return list(csv.reader(io.StringIO(text), delimiter=sep))

    def _num(self, v: Any) -> Any:
        """能安全转数字就转（int→float 不强求），不能就原样字符串。"""
        s = str(v).strip()
        if not s:
            return v
        try:
            return int(s)
        except ValueError:
            pass
        try:
            return float(s)
        except ValueError:
            return v


def safe_attach_name(name: str) -> str:
    """附件落盘的安全文件名：保留 basename，剔控制符与路径分隔符。"""
    base = Path(str(name or "").replace("\\", "/")).name.strip()
    base = re.sub(r"[\x00-\x1f]", "", base)
    return base if base and _SAFE_NAME_RE.match(base) else "attachment.bin"
