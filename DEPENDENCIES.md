# 依赖

运行时依赖写在 [requirements.txt](requirements.txt)，检查用的整套锁定版本写在 [ci/requirements.lock](ci/requirements.lock)。许可见 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)。

## Python 包

| 包 | 版本 | 用途 |
|---|---|---|
| `fastapi`、`uvicorn` | `>=0.115,<1`、`>=0.30,<1` | HTTP 服务 |
| `mcp` | `<2` | MCP 接口，2.x 的接口不同 |
| `pydantic` | 2.13.5 | 请求和模板参数的校验 |
| `httpx` | `>=0.27,<1` | 模型请求 |
| `playwright` | 1.63.0 | 用无头浏览器检查产物，和 Chromium 的版本绑定 |
| `plotly` | 7.0.0 | 图表；产物里的 plotly.js 也取自这个包 |
| `matplotlib`、`schemdraw` | 3.11.1、0.23 | 受力图；电路图 |
| `rdkit` | 2026.3.6 | 化学结构式和反应式 |
| `graphviz` | 0.21 | 流程图，要有系统的 `dot` |
| `networkx`、`numpy`、`pandas`、`scipy` | 3.6.1、2.5.3、3.0.5、1.18.1 | 模型写的画图脚本可以用 |
| `openpyxl` | 3.1.5 | 读 xlsx |

画图库锁死版本，因为模板的产物逐字节对比（`kit/tests/golden.py`）。升级 plotly、matplotlib 或 schemdraw 要单独做，并重录基线，不要顺手升。

`viz_core.llm` 的客户端可以用 `openai` 和 `anthropic` 两个 SDK，用到时才加载。服务现在没走到那里，所以它们只在检查的锁定文件里。

## 系统包

| 包 | 用途 |
|---|---|
| `graphviz` | 提供 `dot` |
| Chromium | 由 `python -m playwright install --with-deps chromium` 安装 |
| `librsvg2-bin` | 镜像里装了 `rsvg-convert`，仓库里的代码没有调用，模型写的脚本可能用到 |

## 浏览器里的脚本

产物从本服务加载 plotly.js、d3 和 markmap，不用 CDN，由 `python -m viz_static.publish` 写到公共目录。iCn3D 是例外，用 iframe 打开 NCBI 的页面。
