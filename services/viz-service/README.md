# viz-service

可视化的服务程序：FastAPI 加 MCP。它管协议、受理、排队和存放产物，不选模板，也不发模型请求。

- 怎么在本机跑：[仓库的 README](../../README.md#在本机跑)。
- 接口、设置和部署：[ARCHITECTURE.md](../../ARCHITECTURE.md#接口说明)。
- 测试：在仓库根目录运行 `ci/run.sh --only root`。

`tools/e2e_smoke.py` 把服务真的跑起来，画几张图，再用浏览器打开检查。它会调用付费模型，要先在环境里设好密钥，结果写到 `--out` 指定的目录：

```bash
python services/viz-service/tools/e2e_smoke.py --out <目录>
```
