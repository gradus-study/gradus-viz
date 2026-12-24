# 模板

模型只填参数（JSON），图由这里的模板画。参数先按 pydantic 模型校验，不合规就在画之前报错。

## 文件

| 文件 | 内容 |
|---|---|
| `registry.py` | 模板注册表，每个模板只登记一次 |
| `charts.py` | 22 个图表模板，出 HTML（Plotly，表格和卡片类是纯 HTML） |
| `diagrams.py` | 6 个示意图模板，出 SVG：`circuit`、`force_diagram`、`molecule`、`reaction`、`graphviz_flow`、`sequence` |
| `embedded.py` | 2 个整页模板：`mindmap`（markmap）、`icn3d`（NCBI 页面的 iframe） |
| `contracts.py`、`schemas.json` | 参数模型；从它导出的 JSON Schema |
| `style.py` | 图表的深色主题 |
| `palette/viz_palette.json`、`unify_svg.py`、`svg_theme.py` | SVG 的颜色 |
| `checks.py` | 几何检查：元件重叠、文字压线、文字越界 |

加一个模板：在 `contracts.py` 写参数模型，在对应文件写画图函数并 `register(Template(...))`，再重新导出 `schemas.json`。

## 运行

依赖和仓库根的 `requirements.txt` 一样，另需系统的 `dot`。在本目录运行，`PYTHONPATH` 要包含 `packages/viz-core/src` 和 `packages/viz-static/src`（思维导图模板用到）：

```bash
python3 tests/test_kit.py                      # 测试，末尾应为 0 failure(s)
python3 tests/golden.py                        # 逐字节对比产物
python3 diagrams.py --demo all --out <目录>     # 每个示意图画一张样例
python3 charts.py --out <目录>                  # 每个图表画一张样例
python3 diagrams.py --check-schemas            # schemas.json 是否和模型一致
python3 diagrams.py --dump-schemas             # 重新导出
python3 unify_svg.py <文件.svg> --stats         # 看一张 SVG 用了哪些颜色
```

`golden.py` 的基线依赖 plotly、matplotlib、Graphviz 和字体的版本。环境不同而对不上时，先用没改过的代码在同一环境里跑一遍再判断；有意改了产物才用 `--record` 重录。

## 颜色

- 图表只有一个深色主题，颜色在 `style.py`：背景 `#0c0c0c`，分类色用 Okabe–Ito，顺序色标用 viridis，发散色标是蓝–暗灰–橙，不用红绿对比。除三维曲面外没有网格。参数 `theme` 不起作用，只为兼容保留。
- SVG 分两步换色：`unify_svg` 先把线、文字、底色这些结构色归成变量，`svg_theme` 再换成 `style.py` 的具体颜色并垫上背景。成品里不能留 `currentColor` 或 `var(--*)`，因为 SVG 用 `<img>` 显示，取不到外面的颜色。
- 数据系列、正负、化学元素的颜色有含义，原样保留。

## 改之前要知道的

- **电路**：`circuits` 沿电流方向串联；并联块在自己的横向区间里引出支路，不占主路的位置；`return_line` 补上回流线。只覆盖主路串联加局部并联，桥式电路画不了。
- **反应式**：不配平。`coefficients=True` 显示的是每个分子的原子总数，不是计量数；计量数写在 `caption` 里。
- **Graphviz**：`dot` 不认识 CSS 变量，所以先写占位色 `#123456`，画完再替换。
- **电路的重叠检查**：要用 schemdraw 的 `Drawing.get_segments()`，`Element.get_bbox()` 是局部坐标，会全部误报。重叠面积占较小者 0.35 以上算元件重叠，文字 0.25 以上算压线。
- **清理底色**：只删铺满整张画布的不透明矩形。不能按 matplotlib 的 `patch_N` 编号删，箭头和坐标轴也在里面。
