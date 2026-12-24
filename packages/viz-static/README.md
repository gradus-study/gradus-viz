# viz-static

画静态图和可以操作的图。通道 `chart`、`diagram`、`engine`。

## 能力

`src/viz_static/capabilities.json` 声明 5 个类别：

| 类别 | 通道 | 形式 | 状态 |
|---|---|---|---|
| `diagram` | `diagram` | 静态 SVG（电路、受力、结构式、反应式、流程、时序） | available |
| `diagram` | `engine` | 思维导图（markmap） | available |
| `chart` | `chart` | Plotly 图表，含 3D 曲面 | available |
| `structure3d` | `engine` | iCn3D 3D 结构查看器（NCBI iframe） | available |
| `geogebra` | `engine` | GeoGebra 指令规划，`application/vnd.geogebra.commands+json` | planned |

GeoGebra 还没做。`GET /capabilities` 默认只列 available，`include_planned=1` 时附上还没做的。

## 布局

```text
src/viz_static/
├── provider.py                 StaticProvider。channels = ("chart", "diagram", "engine")
├── capabilities.json           类别声明
├── settings.py                 Settings（VIZ_STATIC_PUBLIC_BASE）
├── prompts.py                  提示词加载
├── card.py                     自包含卡片壳
├── public_refs.py              公共文件引用
├── publish.py                  公共文件发布
├── chart/
│   ├── impl.py                 模板登记、渲染到 job、PFAST
│   ├── http.py
│   ├── pfast.py
│   └── sanitize.py
├── audit_html/
│   ├── impl.py                 `/audit/html` 实现
│   ├── browser.py              无头 Chromium
│   ├── checks.py
│   ├── http.py
│   ├── probes.py
│   ├── public_files.py
│   ├── session.py
│   └── tools.py
├── kit/
│   ├── registry.py             模板注册表
│   ├── charts.py               Plotly 图
│   ├── diagrams.py             SVG 结构图
│   ├── embedded.py             mindmap、icn3d 嵌入模板
│   ├── contracts.py
│   ├── checks.py
│   ├── style.py
│   ├── svg_theme.py
│   ├── unify_svg.py
│   ├── palette/viz_palette.json
│   ├── schemas.json
│   └── tests/
├── render/
│   ├── template_router.py      模板选择
│   ├── autofit.py              参数拟合（LLM）
│   ├── autocode.py             代码生成
│   ├── compute.py              data_ref 计算
│   ├── params_errors.py
│   └── schema_table.py
├── prompts/
│   ├── roles/autocode/{sp.md,user.md,problems.md}
│   ├── roles/autofit/{sp.md,user.md}
│   └── jev/template_choice/{questions.json,instructions.md,narrow_instructions.md}
└── vendor/                     plotly 许可、markmap 本地包
```

包只 import `viz_core`，不 import 其他 provider 或服务。

## 提示词资产

加载顺序（`viz_core.prompts.PromptLoader`）：

1. `VIZ_PROMPTS_DIR` 的每个条目。
2. 本包 `src/viz_static/prompts/`。

Python 角色脚本只加载并执行资产。

## 公共文件

产物从本地公共文件加载脚本，不从 CDN。默认 CSP 允许同源。

```bash
python -m viz_static.publish <VIZ_PUBLIC_ROOT>/vizstatic
```

命令写入 `<dir>/<version>/`：

1. `plotly-<version>.min.js`（取自已安装的 Python `plotly`）。
2. `markmap/`（d3、markmap-view、markmap-lib 与许可文本）。
3. `manifest.json`（文件表、sha256、版本）。

版本号取内容 sha256 前 12 位。部署时每个版本一个新目录；`/viz-public/` 缓存一年。

产物引用 `VIZ_STATIC_PUBLIC_BASE`，默认 `/viz-public/vizstatic/{version}/`。

PFAST 检查：

1. `plotly_public`：产物引用当前版本的公共 Plotly 文件。
2. `no_external`：无 http(s) 脚本、样式、iframe、`@import`、`url()` 外部引用。只有 `icn3d` 模板的 NCBI iframe 例外。

## 测试

```bash
PYTHONPATH=packages/viz-core/src:packages/viz-static/src \
  pytest packages/viz-static/tests -q
```

`VIZ_KIT_DIR` 可指向挂载的 kit 目录；缺省用包内 `src/viz_static/kit`。
