# viz-router

给一份请求选画法的大类（通道），再交给能画它的提供方。它不认识具体的提供方，由服务传进来。

`router.py` 按这个顺序定通道：

1. 内部选项 `force_channel`（批量接口按类别设好）。
2. 问 Jev（只做选择题的决策模型），代码在 `classify/`。
3. 提供方的 `override(...)` 可以改，例如说明里点名了图型。

然后交给第一个声明了这个通道的提供方。

通道清单和题面在 `src/viz_router/prompts/jev/`，`routes.json` 写每个通道是什么。Python 里不写通道清单和题面。可以用 `VIZ_PROMPTS_DIR` 覆盖。

测试：在仓库根目录运行 `ci/run.sh --only viz-router`。
