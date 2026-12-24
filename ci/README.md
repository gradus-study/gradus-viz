# 检查

一条命令跑完合并前要过的全部项目，本机和 GitHub Actions 跑的是同一个脚本。不调用模型，不需要密钥。

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r ci/requirements.lock
.venv/bin/python -m playwright install --with-deps chromium   # 另需系统里的 Graphviz 和中文字体

ci/run.sh                              # 全部
ci/run.sh --only viz-core,viz-static   # 只跑部分：root、viz-core、viz-router、viz-static
ci/run.sh --base origin/main           # 换一个比较基准
```

不想在本机装这些，可以把 `VIZ_CI_IMAGE` 设成一个备好环境的镜像，脚本会在里面跑。镜像里要有 `/opt/viz-venv` 和 `/opt/ms-playwright`。其他变量见 [env.example](env.example)，复制成 `ci/env.local` 就会生效。

## 查什么

| 检查 | 内容 |
|---|---|
| `git-diff-check` | 和基准相比的全部改动里有没有多余空白，包括没提交的和新文件。第三方文件的例外写在 `.gitattributes` |
| `compileall` | Python 语法 |
| `ruff` | 只在包的 `pyproject.toml` 配了 `[tool.ruff]` 时跑，现在都没配 |
| `pytest` | 各包、服务、`contracts/` 和这些脚本自己的测试 |

比较基准依次取 `--base`、`GITHUB_BASE_REF`、远端的默认分支。退出码：0 通过，1 有检查没过，2 参数或环境不对。

结果写到 `.ci/results/<时间>/`：`summary.json` 是汇总，每项一个日志。[known_failures.txt](known_failures.txt) 登记已知的失败：照跑照报，但不算没过。

`packages/viz-static/src/viz_static/kit/tests/` 不在里面，因为产物的逐字节对比依赖画图库和字体的版本；改模板时单独跑，见 [kit 的说明](../packages/viz-static/src/viz_static/kit/README.md)。

## GitHub Actions

`.github/workflows/ci.yml` 在 PR、推送到 `main` 和手动触发时跑。只改文档的 PR 跳过检查；`packages/*/src/` 下的 `.md` 是提示词，算代码。

在哪里跑由仓库变量 `CI_RUNS_ON` 决定，不设就用 GitHub 的 `ubuntu-latest`。公开仓库不要设成自己的机器，因为谁都能开 PR。分支保护只要求 `ci-result` 这一项。
