# 致谢和第三方许可

自己写的代码和文档用 [MIT](LICENSE)。下面是用到的别人的成果。

## 随仓分发的文件

都在 `packages/viz-static/src/viz_static/vendor/`，没有改动，许可文本放在旁边，发布公共文件时一起发布。来历和校验值见 `vendor/markmap/PROVENANCE.md`。

| 组件 | 许可 | 版权 | 许可文本 |
|---|---|---|---|
| [markmap-lib](https://github.com/markmap/markmap) 0.16.0 | MIT | Copyright (c) 2020 Gerald | `markmap/LICENSE-markmap-lib` |
| [markmap-view](https://github.com/markmap/markmap) 0.16.0 | MIT | Copyright (c) 2020 Gerald | `markmap/LICENSE-markmap-view` |
| [D3](https://github.com/d3/d3) 7.9.1 | ISC | Copyright 2010-2026 Mike Bostock | `markmap/LICENSE-d3` |
| markmap 两个文件里内联的库：js-yaml、cheerio、htmlparser2、parse5、remarkable、css-select、entities、@gera2ld/jsx-dom 等 | MIT、ISC、BSD-2-Clause | 见许可文本 | `markmap/THIRD_PARTY_LICENSES.txt` |
| [d3-flextree](https://github.com/klortho/d3-flextree) 2.1.2，内联在 markmap-view 里 | WTFPL | Chris Maloney | 同上 |

d3-flextree 的 WTFPL 允许任意使用，是 MIT、ISC、BSD、Apache-2.0 之外唯一接受的例外。

## 发布时从 Python 包里取出的文件

| 组件 | 许可 | 版权 | 许可文本 |
|---|---|---|---|
| [plotly.js](https://github.com/plotly/plotly.js) 4.0.0，取自 Python 包 `plotly` 7.0.0 | MIT | Copyright (c) 2016-2024 Plotly Technologies Inc. | `vendor/LICENSE-plotly.js.txt`；文件里还带着它内含组件的声明 |

## 网页里打开的外部页面

[iCn3D](https://github.com/ncbi/icn3d)：三维分子和蛋白用 iframe 打开 NCBI 托管的页面，没有复制代码。NCBI 写的部分属于公有领域；它包含哥伦比亚大学的 DelPhi 代码，**未经许可不得商用**。商用前要自己确认，或者关掉 `icn3d` 模板。

## 参照过的作品

| 作品 | 许可 | 用在哪里 |
|---|---|---|
| Mind Map Builder、iCn3D 3D Molecule & Protein Viewer，作者 [@G30](https://openwebui.com/u/g30)（Open WebUI 社区工具） | MIT | `kit/embedded.py` 重新实现了功能，沿用了嵌入地址和查询参数等细节 |
| [Visuals Toolkit V4](https://openwebui.com/posts/visuals_tookkit_v4_4d404b4b)，作者 Cole（Open WebUI 社区工具） | MIT | `kit/charts.py` 参照了图表种类和命名，没有复制代码 |
| [Manim Community Edition](https://github.com/ManimCommunity/manim)，Copyright (c) 2018 3Blue1Brown LLC | MIT | `kit/palette/viz_palette.json` 里的 `manim` 一组色值，现在没有模板使用 |
| [Okabe–Ito 配色](https://jfly.uni-koeln.de/color/)，Masataka Okabe、Kei Ito，2008 | 没有许可声明，只引用色值 | 图表的分类色 |
| [viridis 色标](https://bids.github.io/colormap/)，Nathaniel J. Smith、Stéfan van der Walt | CC0 1.0 | 图表的顺序色标 |

## 安装的依赖

不随仓库分发，由 `pip` 或系统包管理器安装，版本见 [DEPENDENCIES.md](DEPENDENCIES.md)。做成镜像再分发时，要保留它们各自的许可文件。

| 许可 | 组件 |
|---|---|
| MIT | fastapi、mcp、pydantic、plotly、schemdraw、graphviz（Python 包）、openpyxl |
| BSD-3-Clause | uvicorn、httpx、starlette、rdkit、networkx、numpy（另含 0BSD、MIT、Zlib、CC0 的部分）、pandas、scipy |
| Apache-2.0 | playwright；检查环境里的 openai、anthropic |
| matplotlib 许可（基于 PSF） | matplotlib |
| MIT-CMU | pillow |
| MPL-2.0 | certifi。没有修改它，保留许可声明即可 |
| EPL | [Graphviz](https://graphviz.org/license/) 的 `dot`，作为单独的程序调用 |
| LGPL-2.1-or-later | librsvg 的 `rsvg-convert`，镜像里的单独程序 |

没有 AGPL 或 GPL 的直接依赖。`numpy` 和 `scipy` 的安装包自带 GCC 运行库（GPL-3.0 附运行库例外，以及 LGPL-2.1 的 libquadmath），原样安装使用即可；再分发镜像时保留包里的许可文件。
