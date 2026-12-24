# gradus-viz

[Gradus](https://github.com/gradus-study/gradus)（拾级，帮大学生自学的 AI 导师）的可视化服务：给它一段说明和要如实画出来的事实，它画出静态图或可以操作的图。要不要画、画什么由调用方决定，这里只管怎么画。

> [!WARNING]
> **本项目的代码和文档全部由大语言模型（LLM）编写和维护。** 作者不保证功能可靠或有效，请自行核实，并自行承担使用风险。
>
> **正在开发中，还不建议使用或进行二次开发。** 代码架构还比较混乱，正在整理；接口随时会变。

> [!IMPORTANT]
> **暂不接受团队外的 Issue 和 PR。**

## 能画什么

| 类别 | 内容 |
|---|---|
| 示意图 | 电路、受力、化学结构式和反应式、流程、时序、思维导图 |
| 图表 | 折线、柱状、散点、热力图、三维曲面等 20 多种 |
| 三维结构 | 分子和蛋白，嵌入 NCBI 的 iCn3D 页面 |

有模板就让模型只填参数；没有合适的模板时，让模型写一段画图脚本，运行后自动检查。

## 和主仓的关系

主仓是 `gradus`，放后端、界面、讲解和现行规则。本仓是单独的程序，通过网页接口提供服务。**主仓目前还没有接上它**，而且服务的现有接口和 [contracts/](contracts/CONTRACTS.md) 里定好的对外接口还没对齐，差别见 [ARCHITECTURE.md](ARCHITECTURE.md#和-contracts-的差别)。

## 仓库里有什么

| 目录 | 内容 |
|---|---|
| `services/viz-service/` | 服务：HTTP 和 MCP 接口、批量渲染、产物存放 |
| `packages/viz-core/` | 各包共用的数据形状、作业目录、模型配置、提示词加载 |
| `packages/viz-router/` | 选画法的大类（通道） |
| `packages/viz-static/` | 模板、画图、自动检查 |
| `contracts/` | 对外接口的定义和例子 |
| `config/` | 模型配置和环境变量模板 |
| `ci/` | 检查 |

## 在本机跑

需要 Python 3.13 或更新的版本，以及系统里的 [Graphviz](https://graphviz.org/)（`dot` 命令）。

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m playwright install --with-deps chromium

export PYTHONPATH="$PWD/services/viz-service/src:$PWD/packages/viz-core/src:$PWD/packages/viz-router/src:$PWD/packages/viz-static/src"
export VIZ_WORKDIR="$PWD/data/jobs" VIZ_ARTIFACT_ROOT="$PWD/data/artifacts" VIZ_PUBLIC_ROOT="$PWD/data/public"
export VIZ_SERVICE_TOKEN=<自己定的令牌>
export OPENROUTER_API_KEY=<密钥> DEEPSEEK_API_KEY=<密钥>
mkdir -p data/jobs data/artifacts data/public
python -m viz_static.publish data/public/vizstatic
python -m uvicorn viz_service.main:api --host 127.0.0.1 --port 8000
```

`curl http://127.0.0.1:8000/health` 能通就起来了；其余接口都要带 `Authorization: Bearer <令牌>`。`OPENROUTER_API_KEY` 用来选画法和模板，`DEEPSEEK_API_KEY` 用来让模型填模板参数和写脚本，仓库里不带。模型和地址写在 [config/model.registry.json](config/model.registry.json)，全部环境变量见 [ARCHITECTURE.md](ARCHITECTURE.md#设置)。

用容器：`docker build -t gradus-viz .`，环境变量模板是 [config/.env.example](config/.env.example)。服务只该放在内网，由主程序转发。

## 测试

```bash
pip install -r ci/requirements.lock   # Python 3.14
ci/run.sh
```

不调用模型，不需要密钥。说明见 [ci/README.md](ci/README.md)。

## 参与开发

编码 agent 先读 [AGENTS.md](AGENTS.md)，结构和接口见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 许可

自己写的代码和文档用 [MIT](LICENSE)。第三方组件、随仓分发的文件和它们的许可见 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)。iCn3D 含有未经许可不得商用的部分，商用前先看那里的说明。
