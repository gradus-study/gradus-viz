# 结构和接口

写现在的代码是什么样。对外接口的目标写在 [contracts/](contracts/CONTRACTS.md)，两者的差别见[下文](#和-contracts-的差别)。

## 一次请求怎么走

```text
主程序 / MCP 客户端
   │
   ▼
services/viz-service      协议、受理、排队、存产物
   │  加载提供方，交给路由
   ▼
packages/viz-router       选通道：chart、diagram、engine，或 none（不画）
   │
   ▼
packages/viz-static       选模板 → 填参数 → 画 → 检查
   │
   ▼
packages/viz-core         各包共用的数据形状和工具
```

1. 入口有三个：批量接口 `POST /render/batch`、MCP 工具、调试用的 `POST /render`。
2. 服务建一个作业目录 `<VIZ_WORKDIR>/<UTC 时间>-<随机串>/`，把请求整理成 `RenderRequest`。
3. 批量接口按类别直接定通道。另外两个入口由 `viz_router` 问 Jev（只做选择题的决策模型）选通道；说明里点名了图型时，以点名的为准。
4. `viz_static` 选模板。调用方没给参数时，让模型按模板的 JSON Schema 填参数，校验没过就修一次。选不到合适的模板时，让模型写一段 Python 画图脚本，在有超时的子进程里运行。
5. 画完做检查：产物有没有引用外部脚本、有没有明确高度、SVG 是否完整。没过就返回 `ok=false` 和具体问题。脚本画的图再用无头浏览器检查。
6. 批量接口把通过的产物拷进产物库，状态改成就绪。

子进程只限时间，不是安全沙箱：能读写服务用户能碰到的文件。所以服务只该放在内网，也不要接受不可信的画图代码。

## 各包

| 位置 | 内容 |
|---|---|
| `services/viz-service/src/viz_service/` | `wiring.py` 路由，`service.py` MCP 工具，`batch.py` 批量，`artifact_store.py` 和 `artifacts_api.py` 产物，`projection.py` 把渲染结果整理成产物，`providers.py` 提供方名单，`settings.py` 设置 |
| `packages/viz-core/src/viz_core/` | `render.py` 请求、结果和提供方接口，`catalog.py` 类别，`jobs.py` 作业目录，`files/` 读数据文件，`jev.py` 决策，`llm/` 模型客户端，`prompts.py` 提示词加载 |
| `packages/viz-router/src/viz_router/` | `router.py` 选通道并交给提供方，`prompts/jev/routes.json` 通道清单 |
| `packages/viz-static/src/viz_static/` | `provider.py` 入口，`render/` 选模板、填参数、写脚本，`kit/` 模板，`chart/` 渲染和检查，`audit_html/` 浏览器检查，`capabilities.json` 类别声明 |

谁能引用谁，见 [AGENTS.md](AGENTS.md#2-包之间谁能引用谁)。

提供方加载失败时服务照常启动，`GET /` 会写明原因，渲染请求返回错误。

## 接口说明

除 `GET /health` 外都要 `Authorization: Bearer <VIZ_SERVICE_TOKEN>`。没有设令牌时服务拒绝启动，除非明确写 `VIZ_SERVICE_AUTH=off`。

### HTTP

| 接口 | 作用 |
|---|---|
| `GET /health` | 是否活着，以及渲染槽位占用 |
| `GET /` | 诊断：提供方、作业目录、文件来源 |
| `GET /capabilities` | 能画的类别，以及每类需要什么事实。`include_planned=1` 时附上还没做的 |
| `POST /render/batch` | 交一批请求，立刻返回，后台画 |
| `GET /artifacts/{id}` | 产物状态 |
| `GET /artifacts/{id}/files/{path}` | 产物文件，入口页是 `index.html` |
| `POST /artifacts/{id}/cancel` | 取消还在等的 |
| `DELETE /artifacts/{id}` | 删除 |
| `GET /artifacts?status=&limit=` | 列表，诊断用 |
| `GET /viz-public/{path}` | 产物要加载的公共脚本，长期缓存 |
| `POST /render` | 调试用，画完才返回 |

`POST /render/batch` 的请求：

| 字段 | 必填 | 说明 |
|---|---|---|
| `idempotency_key` | 是 | 1–200 个字符，标识这一批 |
| `items[].key` | 是 | 批内唯一的名字 |
| `items[].artifact_id` | 是 | 调用方生成，批内唯一 |
| `items[].category` | 是 | `GET /capabilities` 里的类别 |
| `items[].what` | 是 | 要画什么 |
| `items[].facts` | 是 | 必须如实画出来的内容 |
| `items[].steps`、`items[].alt_text` | 否 | 步骤；文字描述，缺省取 `what` 的开头 |
| `session_id`、`turn_id` | 否 | 只作记录 |

- 新的一批返回 202；同一个键、同样的内容再交一次返回 200 和现在的状态，不重画；同一个键、不同内容返回 409。
- 每一项各自成败，状态是 `pending`、`ready` 或 `failed`。`failed` 带错误码，如 `invalid_category`、`queue_full`、`timeout`、`gate_failed`（检查没过）、`render_failed`、`cancelled`、`restarted`。
- 服务重启时还没画完的，改成 `failed/restarted`，不会接着画。

产物页是模型参与生成的网页，要放在 `sandbox="allow-scripts"` 的 iframe 里显示，不给 `allow-same-origin`。iframe 不会带令牌，所以由主程序转发文件请求。服务给产物加上内容安全策略（CSP），默认只允许同源脚本和 iCn3D 的嵌入页。

### MCP

挂在 `/mcp/`，固定 4 个工具：

| 工具 | 输入 | 返回 |
|---|---|---|
| `viz_render` | `brief`、`context_ref`、`data_ref`、`facts`、`title`、`jobid` | 渲染结果的说明，不含产物内容 |
| `viz_escape_code` | `brief`、`code`、`context_ref`、`data_ref`、`title`、`jobid` | 运行给定的画图脚本，返回同上 |
| `viz_status` | 无 | 和 `GET /` 相同 |
| `viz_file_size` | `file_id` | 文件大小和来源，不含内容 |

`context_ref` 指向作业目录里的 `request.json`（最近几轮对话），`data_ref` 指向数据文件；两者只传引用，不传内容。`data_ref` 是作业目录里的相对路径时直接读，否则按 `VIZ_FILE_SOURCE` 去 Open WebUI 的数据库（`db`）或接口（`api`）里取。

### 和 contracts/ 的差别

`contracts/` 定的是主程序接入时要用的接口，服务还没有改过去：

- 请求字段：约定用 `description`、`notations`、`title`，现在是 `what`、`key`、`steps`、`alt_text`；约定的事实是逐条的列表，可以带小表格，现在是一段文字。
- 约定请求里不带 `session_id`、`turn_id` 这类归属信息，现在还收。
- 约定一批最多 8 项，现在默认 3 项（`VIZ_BATCH_MAX_ITEMS`）。
- 返回的产物状态带了内部信息，约定的回执只有句柄、类别、状态、呈现方式、入口页和错误。
- 约定删除是幂等的，句柄不存在也返回 204；现在返回 404。
- 约定没有 MCP 工具，由主程序登记一个转接工具；现在还开着上面 4 个。

改动时以 `contracts/` 为准，`tests/test_entry_contracts.py` 只检查约定本身，不检查服务。

## 设置

模型和地址在 [config/model.registry.json](config/model.registry.json)，只写密钥的变量名。提示词默认在各包里，`VIZ_PROMPTS_DIR` 指向的目录可以逐个文件覆盖。

| 变量 | 默认 | 作用 |
|---|---|---|
| `VIZ_SERVICE_TOKEN` | 空 | 访问令牌 |
| `VIZ_SERVICE_AUTH` | `required` | 只在本机调试时设 `off` |
| `OPENROUTER_API_KEY`、`DEEPSEEK_API_KEY` | 空 | 选画法和模板；填参数和写脚本 |
| `VIZ_REGISTRY_PATH` | `config/model.registry.json` | 模型配置 |
| `VIZ_PROMPTS_DIR`、`VIZ_PERSONA` | 空 | 覆盖提示词；附加的语气文件 |
| `VIZ_WORKDIR` | `/var/lib/viz/jobs` | 作业目录 |
| `VIZ_JOB_TTL_S` | 21600 | 作业目录保留多久，0 为不清理 |
| `VIZ_ARTIFACT_ROOT` | `VIZ_WORKDIR` 旁边 | 产物库，不能放在 `VIZ_WORKDIR` 里面 |
| `VIZ_PUBLIC_ROOT` | 空 | 公共脚本目录，由 `python -m viz_static.publish` 写入；空则 `/viz-public/` 返回 404 |
| `VIZ_STATIC_PUBLIC_BASE` | `/viz-public/vizstatic/{version}/` | 产物引用公共脚本的地址 |
| `VIZ_BATCH_MAX_ITEMS`、`VIZ_BATCH_QUEUE_DEPTH`、`VIZ_BATCH_STATIC_CONCURRENCY` | 3、6、4 | 每批项数、排队上限、同时画几个 |
| `VIZ_PENDING_TIMEOUT_S` | 600 | 一项从受理到画完的时限 |
| `VIZ_ARTIFACT_MAX_BYTES` | 64 MiB | 单个产物的大小上限 |
| `VIZ_ARTIFACT_CSP`、`VIZ_FRAME_SOURCES`、`VIZ_FRAME_ANCESTORS` | 见 `settings.py` | 产物页的安全策略、能嵌入谁、谁能嵌入它（不设就谁也不能） |
| `VIZ_MAX_CONCURRENCY`、`VIZ_QUEUE_TIMEOUT_S` | 1、300 | 浏览器检查和脚本的并发与等待 |
| `VIZ_AUDIT_MAX_HTML_BYTES`、`VIZ_AUDIT_QUEUE_TIMEOUT_S`、`VIZ_AUDIT_BROWSER_TIMEOUT_MS` | 4 MiB、300、10000 | 浏览器检查的上限 |
| `VIZ_FILE_SOURCE` | `db` | `data_ref` 从哪里取，`db` 或 `api` |
| `OWUI_DB_PATH`、`OWUI_API_BASE`、`OWUI_API_TOKEN` | 见 `viz_core/files/` | 上一项的位置和令牌 |
| `VIZ_EXTRA_ALLOWED_ORIGINS`、`VIZ_MCP_ALLOWED_HOSTS` | 空；本机和 `viz-service` | 跨域来源；MCP 接受的主机名 |

## 部署时要知道的

- 只能开一个 uvicorn 进程：排队和并发计数在内存里，产物库是 SQLite。
- 升级后重新运行 `python -m viz_static.publish <VIZ_PUBLIC_ROOT>/vizstatic`。每个版本写到新目录，旧目录留着，已有产物还要用。
- `python -m playwright install` 装的 Chromium 要和 `requirements.txt` 里的 Playwright 版本一致。
