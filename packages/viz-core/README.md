# viz-core

各包共用的基础层，不引用别的包，也不知道有哪些提供方（provider）。

## 模块

| 模块 | 职责 |
|---|---|
| `catalog.py` | 类别声明、`CategorySpec`、`Problem`、`merge_catalog`。已知 capability 与 renderer 的唯一来源 |
| `render.py` | `RenderRequest`、`RenderResult`、`Artifact`、`Presentation`、`RenderContext`、`Provider` 协议 |
| `contracts.py` | 服务与浏览器审计层共用的结果合同 |
| `context.py` | 不透明 `ContextSnapshot` / `ContextSource` 与 `request.json` 助手 |
| `deps.py` | 依赖容器与唯一组装点 |
| `jobs.py` | job 目录 `<VIZ_WORKDIR>/<UTC 时间戳>-<随机 hex>/`、TTL 清理、统计 |
| `execution.py` | 并发闸门与取消安全。HTTP 面与 MCP 面共用同一实例 |
| `proc.py` | 子进程执行器。超时杀整个进程组，可选地址空间限额 |
| `jev.py` | Jev 闭集决策客户端 |
| `vizconfig.py` | 模型配置与环境变量的唯一读取点：`ComponentModelConfig` 读各组件自己的 `model.registry.json`（见下节）；`ModelTable` 校验端点与角色表。`registry()`、`ModelRegistry` 和模块级的 `endpoint()`/`role()`/`api_key()` 读仓库根的 `config/model.registry.json`，已弃用，但 viz-router 和 viz-static 还在用 |
| `llm/` | 统一模型客户端 `ModelClient`：`chat`/`responses`（`openai`）、`messages`（可选 `anthropic`）全部流式，Jev 决策经 `decide`；规则见下面的“模型客户端” |
| `testing.py` | `FakeModelServer`：127.0.0.1 上的脚本化 SSE/JSON 假服务，供各包测试模型调用；`registry_from_example()` 把组件示例配置改指到假服务 |
| `prompts.py` | 确定性提示词加载器 |
| `registry.py` | 通道、MCP 工具、诊断的数据形状（条目由各包用 `ChannelSpec` 声明） |
| `textutil.py` | 文本截断与整理小工具 |
| `files/` | 文件源端口：`dir_source`（job 目录与表格绑定）、`db_source`、`api_source` |

## 模型配置

viz-core 只提供机制（`ModelClient`、配置格式、校验、加载器），不带任何端点、模型或 URL。
每个组件（如 viz-router、viz-static）自带配置：

1. 组件提交 `config/model.registry.example.json`，`base_url` 只用占位主机：
   `*.invalid`、`*.example`、`*.test`、`*.localhost`、`localhost`，以及
   `example.com`、`example.net`、`example.org` 及其子域。`api_key_env` 必须是变量名
   （`^[A-Z_][A-Z0-9_]*$`），不能是密钥值。
2. 实际配置是 `model.registry.json`，不入库（组件的 `.gitignore` 忽略它）。
3. 位置：默认 `<组件默认目录>/model.registry.json`；组件指定的环境变量（例如
   `VIZ_STATIC_CONFIG_DIR`）非空时改用该目录。文件名固定。默认目录必须是以组件源文件
   为锚点的绝对路径，例如 `Path(__file__).resolve().parents[n] / "config"`，不依赖工作目录。
4. 格式：顶层只有 `endpoints`、`roles`（另可有 `_` 开头的注释键）；字段见 `vizconfig.py` 的
   `EndpointConfig` 与 `RoleConfig`。加载时校验全部端点与角色。密钥只在环境变量里，配置只写变量名。

```python
from pathlib import Path

from viz_core.llm import ComponentModelConfig, ModelClient

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"   # 组件自己的 config/
cfg = ComponentModelConfig.load(CONFIG_DIR, "VIZ_STATIC_CONFIG_DIR")
client = ModelClient(config=cfg, log=..., cancel=...)
client.check(("writer", "planner"))
```

- 加载错误都写明目录来源：`env VIZ_X_CONFIG_DIR=/x` 或 `default /y`。
- 缺文件：`ModelConfigError`，消息含查找的完整路径、目录来源、环境变量名与应复制的示例文件（总在默认目录）。
- 环境变量指向文件而不是目录：单独的 `ModelConfigError`。
- 不是 UTF-8、读不了、JSON 错误或校验失败：`ModelConfigError`，消息含文件路径。
- 实例只能由 `load`、`from_file`、`check_example` 构造（构造函数私有），所以都已校验。
- CI 校验示例：`ComponentModelConfig.check_example(path, roles=(...))`（无需密钥；拒绝非占位主机与不是变量名的 `api_key_env`）。
- 测试端到端：`FakeModelServer.registry_from_example(example, tmp_dir)` 写出指向假服务的配置，
  再以环境变量指向 `tmp_dir` 加载。
- `ModelClient()` 不传 `config` 时读仓库根的 `config/model.registry.json`（已弃用）。

## 提示词加载

`PromptLoader` 的顺序固定：

1. `VIZ_PROMPTS_DIR` 的每个条目，按顺序。
2. provider 包内 `src/viz_*/prompts/`。
3. 缺资产时报可操作的错误。

加载器不缓存可变状态。

## 契约要点

1. `RenderRequest(brief, facts, context_ref, data_ref, title, jobid, options)`。
2. provider 专属参数只进 `options`。
3. `Provider` 协议：`name`、`channels`、`override(request, snapshot, *, classified_channel)`、`async render(ctx)`；`classified_channel` 是路由器传入的分类结果，返回非空通道名即改路由。
4. `RenderResult` 只带元数据与不透明句柄，不带产物字节。

## 测试

```bash
PYTHONPATH=src python -m pytest -q
```
