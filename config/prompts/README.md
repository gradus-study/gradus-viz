# 部署时的提示词覆盖

默认是空的。提示词的默认内容在各包的 `src/viz_*/prompts/`，这里只放某次部署要换掉的文件，路径和默认的一样。

`viz_core.prompts` 先找 `VIZ_PROMPTS_DIR` 里的目录（容器里是 `/app/config/prompts`），再找包里的默认文件，都没有就报错。

| 内容 | 路径 |
|---|---|
| 角色的提示词 | `roles/<角色>/sp.md` |
| 附加的约束 | `roles/<角色>/constraints.md` |
| 语气 | `personas/<名字>.md`，用 `VIZ_PERSONA` 选 |
| Jev 的题面 | `jev/<决策>/questions.json`、`jev/template_choice/instructions.md` |
| 通道清单 | `jev/routes.json` |

拼接顺序是角色、约束、语气。语气不能替换角色的提示词。
