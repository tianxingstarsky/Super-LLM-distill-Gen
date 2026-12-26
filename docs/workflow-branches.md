# 自定义工作流分支

打开 **数据生成 → 自动生成 → 自定义分支**。可以选已有 TXT、Markdown，或上传一份 UTF-8 文件。选分支、调整参数后点「运行分支」。右侧显示实时输出、最近完成的对话和历史任务。离开页面时，服务进程继续执行。服务进程退出后可以从断点继续。

目前接口面向多轮文本 SFT。每个分支独立生成和导出，不会改动普通工作流的提示词或评审。检查原文和场景事实属于分支的职责，生成完成只表示文件校验通过。

## 用现成例子创建分支

把 [示例目录](../examples/workflow-branch/) 复制到自己的项目里，换一个包名、入口名和生成函数。也可以先在运行工作台的 Python 环境中试装原例。

```shell
python -m pip install ./examples/workflow-branch
```

重启工作台，选择「术语与例子」，上传 [terms.txt](../examples/workflow-branch/terms.txt)。原例产生两段两轮对话，无需运行本地模型。移除示例可执行 `python -m pip uninstall shujian-example-glossary`，再重启工作台。

分支是以工作台进程权限运行的 Python 包，只安装可信代码。界面只接收数据文件。编辑插件时可用 `python -m pip install -e ./examples/workflow-branch`。修改代码或入口后重启工作台。

## 接口

1. 在 [pyproject.toml](../examples/workflow-branch/pyproject.toml) 声明入口。名称可使用英文字母、数字、下划线和短横线，最多 64 个字符。内置的 `zhouyi` 已保留。
2. 在 [模块](../examples/workflow-branch/shujian_glossary.py) 里创建 [WorkflowBranch](../lib/contexts/workflows/application/custom_branches.py) 实例。设置显示名、说明、生成函数、参数默认值。布尔值自动显示开关，整数显示数值框，`option_ranges` 限定取值，`option_labels` 指定显示文字。
3. 实现 `generate(source, *, seed, options, chat)`。每次产出一段完整对话。使用稳定 ID 和局部随机数生成器，例如 `Random(seed)`，以便按相同顺序恢复。改变生成逻辑时升级 `version`，避免旧任务混入新结果。

```toml
[project.entry-points."shujian.workflow_branches"]
glossary = "shujian_glossary:branch"
```

| 记录字段 | 含义 |
|---|---|
| `id` | 本批唯一字符串，例如 `term-12` |
| `branch` | 样本类别，一个插件可以产出多类样本 |
| `messages` | 可选 system，随后至少两组 user 与 assistant，最后一条为 assistant |
| `metadata` | 来源、行号或业务参数组成的 JSON 对象，单独保存在溯源文件里 |

**需要模型时**，可用 `chat(task_id, system, prompt, turns)` 生成对话，目标轮数为 2 到 10，实际保留模型完整输出的 2 到 10 轮。也可以用 `chat.text(task_id, system, prompt)` 只生成提问或其它局部文本，再由程序填入有依据的回答。两者默认调用本机 OpenAI 兼容 Chat 接口，按非思考模式请求，地址仅支持回环 IP 下的 HTTP /v1。任务 ID 应随业务项稳定，修改输入会产生新缓存。随机种子控制分支取样，不能保证推理服务每次给出相同文本。

**续跑**会重新遍历生成器，按模型、服务、任务 ID 和请求内容复用同一批次的完成响应。不要在生成器里直接做不可重复的外部写入。运行中断可回到原任务点「从断点继续」。如果原文快照或分支版本变化，需新建任务。界面显示分支失败时查看错误码及服务日志。找不到新分支时，确认插件和工作台使用同一 Python 环境，检查入口重名及导入错误。

**下载**时只把 `bailian.jsonl` 作为一份多轮文本训练文件。百炼版保留正式回答，`records.jsonl` 另存原始字段和来源。整批检查内容重复、重复 ID、无效角色和凭据。超出单文件容量时停止发布，可由分支参数拆分任务。不要同时上传两份。

## 周易示例

[周易分支](../lib/contexts/workflows/application/zhouyi_branch.py) 接收完整的六十四卦与《繫辭上》《繫辭下》《說卦》《序卦》《雜卦》。底本需要有《乾第一》式标题、卦符、上下卦、卦辞和各爻。使用 [KR1a0001](https://github.com/kanripo/KR1a0001) 时需先整理原始标记，按章节保留标题、正文、爻辞与小象。不同标点或分段的版本可能需要适配解析器。

- 只做研读可将占例数设为 0，关闭模型拟写追问。背诵答案逐章照录。经象对读、爻变、卦象比较依据底本和爻位计算。打开模型拟写后只改背诵追问，首篇仍明确要求卷首书名。
- 占例使用虚构人物、出生及起卦的时间地点和生活事件。卦与动爻独立抽取，变卦按爻位计算。人物资料作为模拟背景，不能由这些样本推出姓名、生辰和实际事件之间存在因果关系。每批最多 128 段，每卦最多两段。
- 通用文档问答另有按源复用的检索索引。安装 [本地向量依赖和模型](architecture/google-reasoning-bank-integration.md) 后可用多语种 MiniLM 和全文检索。未安装模型或设置 `SHUJIAN_DOCUMENT_EMBEDDINGS=off` 时用词法检索。周易的精确引文直接从底本定位，不需要向量猜测。
