# 可视化入口对外契约

可视化入口是可视化子域唯一对外的开放主机服务。本目录是它已发布语言的单一事实源：owner 是可视化入口（gradus-viz），consumers 是讲解（经它的防腐层）与工具上下文的适配工具。字段语义以 `AGENTS.md` §6.1「可视化入口的通用语言」为准，本文件登记契约与调用规则，不重复词表。

服务实现还没有完全对齐本契约，差别见 [ARCHITECTURE.md](../ARCHITECTURE.md)。

| Where | What |
|---|---|
| `contracts/*.v1.json` | JSON Schema draft 2020-12，手写（不是 pydantic 导出）。`x-roles` 把示例角色映射到 `$defs` 里的形状。 |
| `contracts/examples/<schema>/<role>.<case>.json` | 合成示例（无真实用户数据），覆盖规格的正例与反例。 |
| `tests/test_entry_contracts.py` | 离线契约测试：示例过校验、字段名黑名单、闭集一致、规格反例。不 import 服务实现，不访问网络。 |

## 契约清单

| 契约 | 角色 | 用在哪里 |
|---|---|---|
| `viz.capabilities.v1` | response | `GET /capabilities`：能力清单，只列当前可用的类别 |
| `viz.render_batch.v1` | request | `POST /render/batch`：一批可视化请求，唯一的调用方式 |
| `viz.receipt.v1` | receipt / batch | 回执：受理响应的 `items` 各项与 `GET /artifacts/{artifact_id}` 查询响应同形；取消成功（`POST /artifacts/{artifact_id}/cancel`）也返回回执 |
| `viz.artifact_delete.v1` | handle | `DELETE /artifacts/{artifact_id}`：按产物句柄删除 |
| `viz.error.v1` | envelope | 所有非 2xx 响应（204 除外）的统一形状 |

## 调用规则

- 一批是唯一调用方式，单份就是只有一项的一批。受理即返回：新受理 202，重放 200；每项一张回执，之后各自画、各自成败。查询用 `GET /artifacts/{artifact_id}`，返回同一种回执。
- 鉴权：除 `/health` 外都要 Bearer。用户界面经产物代理按句柄读取入口页与资源文件（`GET /artifacts/{artifact_id}/files/{path}`），不直连可视化服务。
- `artifact_id` 由调用方预生成（32 位小写十六进制，不可猜测），批内唯一。产物归属（会话、轮次、用户）只记在调用方，请求里不带。
- 幂等：`idempotency_key` 加内容哈希标识一批。内容字段是各项的 `artifact_id`、`category`、`description`、`facts`、`notations`、`title`，按发送原样计算，顺序敏感，不做 Unicode 归一化。同键同内容、或同一组 `artifact_id` 加同内容，重放不重画，返回各项当前状态；同键不同内容 409 `batch_conflict`；句柄已属于另一批 409 `artifact_conflict`。
- 删除：`DELETE` 幂等，句柄不存在或已删除同样 204，因为会话删除失败会重试。会话删除时由会话一侧按句柄逐个调用；可视化不读会话库。删除先取消进行中的渲染；删除后重放原批不重画，被删句柄的重放回执为 `failed/cancelled`，单独查询返回 404。
- 取消：`POST /artifacts/{artifact_id}/cancel` 把等待中的产物转为 `failed/cancelled`，返回回执；不在等待状态返回 409 `not_pending`。
- 动画类别（clip）一个请求只演示一步，不可再分；多步在一批里交多个请求，互相独立。

## 错误码

两层闭集。单份请求的失败走回执（`viz.receipt.v1` 的 `error`）：

| code | 含义 |
|---|---|
| `invalid_category` | 类别不可用（不在能力清单内） |
| `empty_facts` | 事实为空 |
| `queue_full` | 排队已满 |
| `timeout` | 超时 |
| `gate_failed` | 质量检查未过 |
| `render_failed` | 画图失败 |
| `cancelled` | 已取消 |
| `restarted` | 服务重启导致渲染中断 |

整批拒绝与传输层错误走信封（`viz.error.v1`）：`invalid_request`、`too_many_items`、`batch_conflict`、`artifact_conflict`、`catalog_unavailable`、`store_unavailable`、`not_found`、`not_pending`、`unauthorized`。提供方内部的失败细节只进日志。

## 上限与理由

| 限制 | 值 | 理由 |
|---|---|---|
| 每批份数 | 1–8 | 同时画几份由服务配置控制 |
| `idempotency_key` | 1–200 字符 | 现有实现 `batch.py` `BatchRequestIn` |
| `description` | ≤1500 字符 | 两个提供方提示词窗口取小：animate `provider.py:53` `brief[:1500]`、static `provider.py:93` `merged[:2000]`，保证说明不被静默截断 |
| 单条文字事实 | ≤1000 字符 | static `provider.py:95` 事实窗口 `facts[:1000]` |
| 事实条数 | ≤20 | 新设工程上限（现有实现无对应限制）：事实是逐条核对的短清单 |
| 小表格 | ≤8 列 × 50 行，字符串单元格 ≤100 字符 | 新设：词表限定「小表格」，更大的数据由调用方汇总后再放进事实。现有 `data_ref` 直读线无大小上限，此上限是契约新约束 |
| `title`、记号含义 | ≤200 字符 | `projection.py` `_optional_text` 的 `[:200]` |
| 记号符号 | ≤64 字符 | 新设：名称或符号是短标签 |
| 记号条数 | ≤32 | 新设工程上限 |
| 失败说明 | ≤500 字符 | `batch.py`、`projection.py` 的 `scrub(...)[:500]` |

两条跨字段约束 JSON Schema 表达不了，受理时核对：表格每行格数与列数一致；`artifact_id` 批内唯一。

## 测试检查什么

- 所有示例通过对应角色的 schema 校验；每个契约 2–3 个示例，每个角色至少一个。
- 字段名黑名单：聊天原文、学生信息、人设、产物归属、步骤、替代文字、数据引用、模板/通道/门禁等内部词不得出现在任何 schema 的 `properties` 里。
- 闭集一致：请求、回执、能力清单三处类别 enum 相同；呈现方式为 `inline_html`、`inline_video`、`fullscreen`。
- 规格反例：空事实、禁止字段、状态约束（等待不带呈现方式/入口页/错误，就绪必带呈现方式与入口页，失败只带错误）、各项上限。

## 变更契约

对外契约的建立、改名或扩字段要先经项目负责人同意，PR 打「待用户审阅」标签。兼容变更（新增可选字段）保持版本；不兼容变更在 v1 旁加 v2。不带 `schema_version` 字段，版本由文件名与 `$id` 承载。消费方保存哈希校验副本后，变更按 gradus 的成对 PR 惯例走（provider 先合入，consumer 随即重同步）。
