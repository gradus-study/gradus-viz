#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""deps.py —— 可选依赖门面：把裸 `ModuleNotFoundError` 变成一句能照着做的话。

kit 的第三方依赖**全部**是函数内 import（没装它们的环境也能导入 kit），代价是缺库时只有
`ModuleNotFoundError: No module named 'rdkit'`：既不知道哪个模板需要它，也不知道该装什么。
`/chart/run` 靠这里把“缺库”变成可解释的 503，而不是 500。

用法：

    from deps import require
    rdkit_draw = require("rdkit.Chem.Draw", for_what="结构式（molecule / reaction）",
                        hint="pip install rdkit")

零第三方依赖（只用 stdlib），模块级无副作用。
"""
from __future__ import annotations

import importlib
from types import ModuleType


class MissingDependency(ModuleNotFoundError):
    """宿主缺库。继承 `ModuleNotFoundError` ⇒ 既有的 `except ImportError` 仍然接得住。"""


def require(mod: str, *, for_what: str, hint: str = "") -> ModuleType:
    """import `mod`；缺库时抛 `MissingDependency`，消息里带“谁需要它 + 怎么装”。

    ⚠ 只把“缺的就是它自己（或其祖先包）”翻译成本异常：`import` 链条中间别的库缺失
    （如 `matplotlib` 装好了但拉不起来的后端）**原样抛出** —— 否则会把真正的事故线索吃掉。
    """
    try:
        return importlib.import_module(mod)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        root = mod.split(".")[0]
        if missing and (mod == missing or mod.startswith(missing + ".") or missing == root):
            msg = f"template needs {mod!r} (for_what={for_what})"
            if hint:
                msg += f"; {hint}"
            raise MissingDependency(msg) from exc
        raise
