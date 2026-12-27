# 自定义工作流分支

在 **数据生成 → 自动生成 → 自定义分支** 选择一种制作方式。两种方式都接受 UTF-8 TXT 或 Markdown。

| 目标 | 选择 | 哪些环节调用模型 | 进度与结果 |
| --- | --- | --- | --- |
| 围绕文档生成新的对话 | 周易 · 多轮占例 · 标准 SFT | 指导员选行、原生回答、追问、自动评审及必要的返修 | 工作监看、任务管理、数据管理 |
| 照录或比较已有原文 | 周易 · 原文研读 | 默认全程本地规则处理，可单独启用模型拟写背诵提问 | 分支右侧进度与下载 |
| 输出已确定的记录 | 独立文本插件 | 由插件决定 | 分支右侧进度与下载 |

## 生产一批周易占例

[周易分支](../lib/contexts/workflows/application/zhouyi/consultations.py) 接收完整的六十四卦与《繫辭上》《繫辭下》《說卦》《序卦》《雜卦》。底本需要有《乾第一》式标题、卦符、上下卦、卦辞和各爻。使用 [KR1a0001](https://github.com/kanripo/KR1a0001) 时需先整理原始标记，按章节保留标题、正文、爻辞与小象。不同标点或分段的版本可能需要适配解析器。

1. 安装[本地向量依赖和多语 MiniLM](architecture/google-reasoning-bank-integration.md)。桌面程序使用本地缓存。缺少模型、关闭向量或快照不匹配时，标准占例分支会提示处理，禁止悄悄退回纯词法检索。
2. 选择底本、任务名、对话数与每段最多轮数。随机种子可以复现虚构来访者的姓名、生辰、出生地、提问时间、所在地和生活处境。指导员决定对话中哪些条件有用。人物设定不构成对真实事件的预测依据。
3. 在节点上确认指导员、SFT 和评审模型，启动后打开工作监看。首问依据当前片段和邻段选行，追问跟随真实回答。原生推理与回答同次生成。多轮入库时，同一次对话的开场不会再单独计一条。
4. 在数据管理里选择已入库批次，再按目标平台导出。查看源记录时能看到推理、选行和检索回执。上传百炼时按训练目标检查最终文件保留的字段。

**选片与全文检索** 共用同一份清洗结果。没有正文的独立书名前言仍参与索引。分支的候选上限只限制出题位置，不缩小作答时可查的文档。每次回答保留指导员选定的原文，再按当前用户问题和必要的历史指代检索同一文件的合格内容。精确引语优先，其他片段用 BM25 与向量召回，最多补充三段。原文阅读、人工题目和纯视觉场景继续遵守各自的材料范围。

**原作者修剪与事实返修**

新建周易占例和普通原生知识问答时，指导员配置里的“局部修剪知识推理中的后台旁白”默认开启，可以单独关闭。复制历史任务沿用原选择。只有命中后台措辞提醒或不可见的检索提示时，原回答模型才会在同一会话里提交局部补丁。比如“根据材料，《乾》上九……”可去掉“根据材料，”，保留篇名与引文。读者已看见原文的阅读题不走这一步。

修剪只处理推理，保留原稿和修改记录。内容错误另由评审标出段落，交回原作者修正。评语用省略号连引时，程序会在原来选取的材料中逐段核对，再把能够唯一定位的完整原文交给作者。找不到出处、顺序不符或跨材料的引文不能授权改稿。修剪完成不代表内容已经通过评审。

**怎样核实一次生产**

- 在任务的 `source-context/manifest.json` 对照 `document_units`、`material_scope` 和 `index_reuse`。只有清洗结果、顺序及嵌入模型版本一致才能复用文档索引。新问题仍需计算查询向量。
- 检查 `qa_contract.source_line_ranges` 和 `native_generation.answer_lookup`。多轮逐项看 `turn_reviews[].native_generation`。命中清单的 `retrieval.channels` 区分原文、词法与向量。向量排名只表明入选路径，`contains_vector_span` 才说明返回窗口是否包含那个向量片段。余弦相似度无法证明结论正确。
- 评审可以在原调用里提炼方法。任务内的后续作者按学习目标和当前对话风格选用已校验经验。看 `events.jsonl` 的 `author_experience_applied`，再核对该轮 `author_experience` 中的条目与请求摘要。没有提案、风格不合或空间不足时可以没有注入。并发中已经发出的请求不追补。跨任务长期采用仍需单独确认。
- 旧版占例可从历史任务按原配方恢复。旧记录的文件校验状态不代表经过模型评审。

## 新增标准文档分支

只需实现[出题上下文](../lib/contexts/workflows/application/document_branches.py)。下面的例子按当前位置提供不同的阅读动机。插件不需要自己调用模型、开线程、切片、复刻评审或写入训练集。

```python
from lib.contexts.workflows.application.document_branches import DocumentBranch, QuestionScenario


def prepare(source: str, seed: int) -> QuestionScenario:
    perspectives = ("第一次接触", "实践后复盘", "比较两种办法")

    def situation(focus: str, index: int) -> dict:
        return {"perspective": perspectives[(seed + index) % len(perspectives)]}

    return QuestionScenario("结合阅读动机，让来访者谈一件自己遇到的事。", situation)


branch = DocumentBranch("阅读动机", "以不同的使用经历设计中文问答。", 1, prepare)
```

在插件的 `pyproject.toml` 注册入口，安装后重启工作台。

```toml
[project.entry-points."shujian.document_branches"]
reader = "my_package.reader:branch"
```

`prepare` 接收完整底本，可校验版本和建立只读目录。`situation` 每次接收当前清洗片段和从零开始的序号。只传入出题条件，不传标准答案。需要跳过独立卷首时可用 `QuestionScenario.context_only` 指定精确文本。修改生成语义时递增分支版本，恢复旧任务时保留对应版本。

## 独立的文本转换

研读任务按底本定位原文和爻位。开启模型拟写追问时，仅问题由本地模型以非思考模式生成，答案依旧照录。该模式以及下方的独立插件自行提供完整记录，文件校验不包含标准 SFT 评审。需要模型推理、检索和自动评审的业务优先选择上面的标准分支。

### 安装独立插件示例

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
