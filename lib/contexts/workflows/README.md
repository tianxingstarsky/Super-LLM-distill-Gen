# 工作流

## 目标驱动的问答生产

对可计算或可枚举的问题，可以输入 `/goal +python`、空格和目标。原作者会在送审前自行编写验算代码。[安装、运行与验算记录](application/README.md#送审前由教师写-python-验算)

新建 SFT 或多轮任务时在生成要求中输入 `/goal`、空格和目标。指导员安排学生可见的条件，领导根据完整稿决定是否另查末答、返修、暂存或交付。使用和恢复见[生产调度](../../../docs/architecture/agent-scheduling.md)。调用路径覆盖 `tests/test_production_goal_creation.py`、`tests/test_workflow_production_lead.py`、`tests/test_guided_review.py`。

## 跨节点生产调度

新建普通或批量任务时，选自动评审（`review_repair.mode=auto`）会冻结 `workflow-production-lead/2`。手工审核、未开评审、指定旧稿再返修以及历史任务保持原流程。无需另配负责人模型。

- 指导员每组出题完成后，先去重，再用原评审模型处理可交付的 SFT 和多轮候选。涉及明确算式差异的回答优先调度，结果仍按输入顺序写回。算式和复算值只给评审定位。引用、反例、条件和已经改正的错误都要回到原话判断。
- 返修使用任务原有策略和轮限。原本开启的独立末答检查仍看不到评语。已有收据与当前内容匹配时，打包会复用。原生 CoT 和 SFT 共用正文，DPO、ORPO 和 RLAIF 共用同一对答案的比较。独立 CoT 或修剪还会改写正文时，等正文确定后再评。CPT 和 Agent 轨迹保留自己的准入规则。
- 返修后重新通过且能定位改进依据时，下一组作者会收到一条预设核查提示。低分、评审格式错误、未复评的改稿都不能作为成功经验。跨生产轮次只追认已提交的收据。
- 在 `events.jsonl` 查 `production_window_reviewed`，可见本组的算式提醒数、试用方向与下一组建议。`quality.json` 的 `production_lead.targets` 按格式统计可入库、已通过、返修后通过、未评和拒绝。返修后通过属于已通过，未复评改稿属于未评。可入库和通过是不同维度。多种导出格式可共享一次调用，调用总数看运行用量。

### 片选、全文检索与经验检索

指导员在局部窗口内按行选择出题内容。程序绑定原文与行号，知识应用的作者保留该选片，还能按本轮提问从同一文档检索额外证据。阅读题的可用范围以用户看到的节选为准。新任务由 `answer_focus_complement=1` 识别这项行为，旧配方沿用已冻结的检索策略。

普通知识或混合问答使用本地清洗时，限制出题单元数量不会主动截断同一份文档的可检索文字。追加通过清洗的片段仅供检索，不增加出题或 CPT 导出数量。若启用模型清洗且设了上限，只有已清洗通过的部分可用，程序不会为补充索引擅自调用模型。可检查 `input_summary.answer_index` 中的 `indexed_extra`、`excluded` 与 `cleaning_limited`。

### 在作答前自动提供相关经验

新建任务时启用指导员、原生联合回答和自动评审，保留推理经验开关。SFT 使用默认的首稿评审进化，多轮使用带 `guided_rounds` 的指导式评审。普通任务与配额生产都支持，无需 `/goal`。新配方保存 `production_lead.author_experience.version=2`，旧配方恢复时沿用原策略。

启用推理经验的新任务会冻结 `author_experience.proactive` 和 `workspace_methods`。程序从当前用户、当前输出工作区已经签收的方法中装载候选。旧任务未发布过跨批引用时，不会直接拿旧稿或未经确认的提案补足。关闭推理经验时不挂接这套方法。重启同一任务仍使用原快照。

评审可以在原有调用里提交可迁移的方法。只有已归档、通过收据校验的条目才能进入同一学习目标下的后续作者请求。单并发时逐题评审，多并发时同组并行，下一组再使用建议。只考虑 `common` 和本轮实际选中的对话风格，每类保留最近八条。

新建普通文本任务冻结 `author_experience.verified_review` 后，还会回放[文档问答的交付收据](../review/README.md)。被交付否决的主审通过意见、未修好的稿件和 B 级稿件只留审计。退稿经验需要对应的改动实际进入已放行的终稿，且截至该轮的对话保持不变。B 级样本仍可按原策略入库。

每轮作答前和定点返修时，程序主动用本轮用户问题查询本地 ReasoningBank，阅读题会剥离带标记的资料正文。即使仅有一条候选，也要通过向量检索。新配方在 `production_lead.author_experience.min_cosine` 固定余弦相似度下限，小样本试验暂定为 0.35。未索引、检索不可用或分数过低时跳过，不按时间顺序补足。每次最多两条，共计不超过 4096 字节，空间不足时跳过整条。

修订后未复审的稿件不参与经验积累。建议仅进入回答模型的私有系统消息。训练对话和全局采用版本保持不变，经验版本保留供审计的完整原对话。在 `events.jsonl` 查看 `author_experience_applied` 或 `author_experience_skipped`，核对查询摘要、向量模型、分数和跳过原因。用 `native_generation.author_experience` 中的版本、评审和条目摘要追溯已采用的建议。多轮记录逐轮查看 `turn_reviews`。这份收据可核对作者实际收到的上下文，不能证明回答质量提高。覆盖用例见 `tests/test_author_experience.py`。

### 同稿评审分歧

当 SFT 或多轮评审以缺少依据为由拒绝，且有数量或引文能在本次已提供的证据中对应，程序会在原会话追问一次。评审可维持或改判，必须区分事实有无依据、说话人归属和适用条件。只匹配原评审可见的文字。资料阅读任务不会因此得到全文。若首评已经通过或没有具体冲突，不加这一轮。

评审观察的 `response_details.review_dialogue` 保存首评、追问位置和结果。严格工具续交如只缺评分或保留引文，会沿同一会话要求补交一次，记录在 `response_details.field_completion`，不覆盖已填字段。重复原疑点且理由不变时保留分歧，提交不全时不记通过。改判仍要过原校验与已开启的独立末答检查。

数学证据评审在新批次启用 `tutor-review-dialogue/1`，沿用原有复核次数上限。评语复算冲突时，原问题、首评、演示和工具记录都保留。新批次不会因为字符数达到旧阈值而丢弃较早的工具推理。专门要求独立阅读的检查仍使用隔离会话。实际长度仍受模型上下文窗口约束。

### 全局采样设置

启动服务或新任务前可设置 `DATAFORGE_WORKFLOW_TEMPERATURE`（0 到 2）和 `DATAFORGE_WORKFLOW_TOP_P`（大于 0，至多 1）。例如在 PowerShell 中设置：

```powershell
$env:DATAFORGE_WORKFLOW_TEMPERATURE = "1.0"
$env:DATAFORGE_WORKFLOW_TOP_P = "0.95"
```

只设置一个时，另一个沿用原请求配置。删除环境变量并重启服务即可恢复新任务的默认值。任务将覆盖值保存到 `recipe.json` 的 `workflow_sampling`，断点续跑不读取新值。聊天和 Responses 客户端的普通请求、流式请求和严格工具提交共用这份配置。Anthropic 的参数策略不变。数学教师批次优先使用显式命令行参数。

设置的是请求值。上游是否支持或实际采用，取决于服务与模型。可对照任务中的 `models.*.sampling_requested` 和服务端记录。若服务不支持某参数，取消对应环境变量后新建任务。它们不改变思考强度。

[数学生产调度](../../../docs/architecture/tutor-batch-supervision.md) 在单教师文本任务中按需复算、返修、检查训练准入并给下一题传递核查方向。

[跨任务质量调查](../../../docs/architecture/tutor-batch-supervision.md) 可按批次或目录核对评审、导出与原稿，保留独立复核的证据。

## 数值题入库

单教师、纯文本数学任务可以对首稿和返修稿使用同一个离线入口。传入原始题目和独立保存的参考值。函数回放收据，不再请求模型。

```python
from lib.bootstrap.tutor_dialogue import prepare_tutor_math_target
from lib.contexts.datasets.contracts import paired_training_records

row = prepare_tutor_math_target(
    "runs/math", case_id="square", question="What is seven squared?", reference="49",
)
if row["status"] == "eligible":
    thinking, direct = paired_training_records(row)
    for view in (thinking, direct):
        view["guided_training_target"] = row["guided_training_target"]
else:
    print(row["reason"])
```

首稿只用原题作输入。返修稿保留该题实际收到的前稿和反馈，旧稿不参与监督。另开批次返修时传入 `parent` 指向原批次。数值冲突、多个不同的候选结果、缺少题设和引用后台指令需要分别处理，不能把示例中的数字当作所求值。`eligible` 表示这组检查通过，复杂证明仍需要独立核对。

启用 [`declared/1`](../../../configs/README.md) 后，明确标出的数值可以写在方框里，也可在解答末尾用 `答案：7`、`Answer: 7` 或 `Final answer: 7` 单独给出。解析只读取副本。方框与声明冲突、多个声明或无法确定数值时，保留原稿并标为 `unresolved_final_value`。核对顺序是先从答复独立确定数值，再与参考值比较。缺省配置沿用原方框规则。

若最后一次审查只有决定、没有依据，原批次保持 `invalid_review`。普通单稿批次可从原批次提取完全相同的 `case_id`、`question` 和 `teacher_work`，以相同模型、配置和环境单独审查一次（`--max-calls 1`）。将该审查目录作为 `replacement_review` 传入上面的入口。只接受两套收据均可回放且新审查有依据的结果。已经明确退回的稿件和启用单题负责人的批次不能走此路径。

## 复用单教师的返修稿

数值题的 `conversation/1` 纯文本任务可从已复审的返修稿构造一道披露式纠错题。使用独立保存的题目与参考值离线读取，参考值不进入生成请求。

```python
from lib.bootstrap.tutor_dialogue import prepare_tutor_correction
from lib.contexts.datasets.contracts import paired_training_records

record = prepare_tutor_correction(
    "runs/math", case_id="square", question="What is seven squared?", reference="49",
)
if record["status"] == "eligible":
    thinking, direct = paired_training_records(record)
    for view in (thinking, direct):
        view["guided_training_target"] = record["guided_training_target"]
else:
    print(record["reason"])
```

同次任务的多轮修改按实际顺序保留。单独用 `revise_from` 创建的补修任务要传入 `parent` 指向原任务目录，程序会重新核对父稿、模型和收据。源文件改动、缺少父稿或题目不一致时停止投影。首稿直通、带工具或图片的任务使用各自的原导出流程。

模型只学习末次修正答复。原题、历次收到的前稿与核查意见作为纠错练习的输入。工作流的问题可被引用，模型私有指令、其他题目的示范、评审的内部思考与末次判定都不进入练习。两种训练视图共享同一答案，同题按一次统计，按题目分组切分训练集和评测集。审查范围是可见解答，不能据此认定每一步原生推理已经验证。无可核对的数值结论、正文存在可证伪的等式、复述私有指令等情况均保留原收据待处理。

[开放式问答](../../../docs/open-conversations.md)在普通和批量工作流内复用原有指导员、原生 SFT、多轮与评审调度。事实归 `domain/open_qa.py`，只进入授权角色的请求。对已有问法重新作答由 `application/answer_open_conversations.py` 编排，原 `application/open_conversation.py` 负责保留原答的兼容模式，两者共用 `infrastructure/open_conversation.py` 的本地收据与发布流程。

[学术转录与同题对照](../../../docs/academic-transcription.md)介绍独立视觉稿、程序稿、原图校订和知识问答的对照提炼。

[持续处理仓库任务](../../../docs/architecture/cli-sandbox.md#持续处理仓库任务) 将主任务交付、候选经验试用和跨题采用分开。队列恢复及版本隔离见 `tests/test_repository_worker.py`。

管理一次生成任务的创建、执行、恢复、停止和过程查询。数据集交付与人工审核分别属于 datasets 和 review。

## 知识问答与资料问答

在自动工作流的对话指导员里选训练用途。知识问答用清洗后的原文支持回答，训练问题不附私有材料。资料问答保留可见节选。新配方冻结 `reading_excerpt_policy_version=1` 后，回答、追问、同题优化及审查只依据节选和对话，缺少必要节选时不回退到全文。旧配方按原冻结版本复用。

“启用多轮示范”给作者和审查员各自的示范，不把练习写进训练集。新建原生知识问答默认开启局部修剪，可在指导员配置中关闭。原作者只修改可定位的来源旁白，保留原生推理和派生稿的对应关系。评审意见、导出放行与经验采用分别记录，整段对话只审一次，未评的新稿不记作已通过。验证见 `tests/test_native_dialogue_style_contexts.py`、`tests/test_knowledge_reasoning_editor.py` 和 `tests/test_review_evolution_transport.py`。

## 本机师生对话与自动审查

使用支持聊天、工具调用和 `/slots` 的本机服务。一个槽位至少有 90,000 上下文。新批次默认每次请求最多输出 250,000 tokens，受单槽容量和服务声明的输出上限约束。可用 `--max-tokens` 调整，最低 32,768。输入、思考和交付共用同一窗口。262,144 的窗口想输出满 250,000，输入与模板合计最多占 12,144。程序不会为此截掉历史。若遇容量不足需自行调配引擎上下文，截断回复不算通过。恢复旧批次时省略该参数会沿用冻结值。默认连接本机 8080 端口。`--model` 填服务实际提供的模型 ID。先将题目保存为 UTF-8 JSONL，例如 `questions.jsonl` 的一行可以是

```json
{"case_id":"area-01","question":"一个立方体的体积是 1 立方英尺。它的表面积是多少平方英寸？请说明。"}
```

```sh
python -m lib.tutor_dialogue --input questions.jsonl --model MODEL_ID --output .dataforge/tutor-run
```

未指定任务配置时沿用 `tutor-dialogue/1.19.1-model-review`。带 `--task-profile` 时使用 `tutor-dialogue/1.20-task`。先按要交付的稿件选择模式。

| 要交付的稿件 | 选项 | 审查范围 |
| --- | --- | --- |
| 学生回答 | `--review-mode answer`（默认） | 只判原题所求的末答。证明题的证明本身就是答案。 |
| 同一解法的多份学生回答 | `--answers 2` 或 `--answers 3` | 按 `answer` 判定，在末答正确的稿件中比较讲解。 |
| 经过双稿审查的学生回答 | `--review-mode full` | 同时审查教师解稿与一份学生交付稿的推导、验算和结论。 |
| 教师直接交付的解答 | `--teacher-drafts 1`、`2` 或 `3` | 审查每份教师稿全文，包括推导、验算和最终交付。跳过学生环节。 |

每次审查都在新的上下文中进行。每份单稿、每组候选或每次双稿审查各用一次模型请求。审查员不调用工具，看不到教师前缀、本题旧稿、历史意见或原生推理。默认只看独立审查示范、原题和完整稿件。启用 Agent 环境时另附本稿的工具回执，配图讲解可附带图文冲突线索。

数学判断由模型作出。程序检查非空意见、唯一有效决定和选稿所需的候选字母。格式不合格记为 `invalid_review`，不会默认选第一稿。新版 Agent 环境允许明确的末尾决定和候选字母被换行分开。

### 同题适配不同的 Agent 环境

把原题放进 `questions.jsonl`。同一份题既能让具备执行权限的助手解答，也能交给纯文字助手。下面两行只改变工具权限，互相看不到对方的答案。日常生成每题一行即可，省略 `available_tools` 由宿主提供本轮可用能力。

```json
{"case_id":"local","question":"从 1 到 50 有多少个数能被 3 或 5 整除而不能被 6 整除？列出它们，并说明如何去重。","available_tools":["check_python"]}
{"case_id":"plain","question":"从 1 到 50 有多少个数能被 3 或 5 整除而不能被 6 整除？列出它们，并说明如何去重。","available_tools":[]}
```

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-adaptive.json --input questions.jsonl --output .dataforge/capability-run --agent-environment auto
```

| 选项 | 本机教师实际可用的能力 |
| --- | --- |
| `auto` | 通用配置默认值。任务允许且已安装隔离笔记本时，作者可自行选择是否运行 Python。缺少组件时直接用文字。 |
| `text` | 不发送执行工具。代码问题仍可交付源码、手工推演，不能声称已运行。 |
| `python` | 要求配置允许 `check_python` 且安装了 `requirements-tutor.txt`。权限开通不强迫调用。 |

这个入口使用单教师与独立审查。每行的工具列表只能收窄宿主授权，不能开启新能力。调用数不足以完成工具续答与审查时，先保证能交付和核查正文。执行失败有余量时可纠正一次，随后根据已有信息作答。无论何种题型，都不另发一次选路请求。与旧的 `--notebook` 选项分开使用。恢复时沿用冻结的模型、环境和任务版本，换权限请新开批次。

#### 校读解释和例子

审查员在同一次请求里看正反例和待审原稿。示范以其他题的交付稿和对应判断成对出现，当前题原文相同的示范会排除。起草教师不会看到审查示范。主结论正确，仍需核对说明中的对象、运算、适用条件和实际执行行为。错误想法已明确撤回、解法等价或只是风格不同时，可以保留原稿。

可选的 `review_index` 使用 `markdown/1` 格式。独立审查教师稿时，程序按候选编号和起始行号列出含强调或行内代码的原始段落，保留完整正文。审查员能对照原话，避免把自己纠正后的说法当成作者原文。索引不会执行代码，也不判断对错。没有标记的普通稿件沿用 `review`。有索引时使用 `review_index.review`，同时加载标有 `"requires": "marked_passages"` 的示范。允许的工具、交付字段和审查请求次数不变，标记密集的长稿可能增加输入和核对耗时。

维护示范时优先用同一题的一对稿件，让读者能看出什么改动会改变判断。减少无关背景，避免示范中的人物或事件被带进另一题。关闭索引时同时移除依赖索引的示范，更新版本后在新目录[对比冻结稿](#离线对比审查版本)。这只改变后续请求的上下文，不更新模型权重。

#### 修正已写好的稿件

每行准备 `case_id`、`question`、`teacher_work`。只想知道原稿是否合格时用 `--max-calls 1`。需要教师处理退稿时显式开启修订，使用单教师模式，每题至少留出三次调用。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-adaptive.json --input drafts.jsonl --output .dataforge/draft-repair --agent-environment text --repair-existing
```

首审通过即保留原文。退稿后，教师在原请求和原稿之外收到单独标明来源的观察，可采纳其中一部分，也可以保留原有解法。新版 `revision` 配置里的 `examples` 只在修订时加入教师对话，示范如何区分真实缺陷、失实建议和两者混合的意见。调整审查职责用 `revision.reviewer`，调整返稿说明用 `revision.author`。独立复核只看当前交付、题目和本稿执行证据，不继承上一票。工具调用也占用配额。用尽次数仍未通过的稿件保留待查。

查看每题 `outcome.json` 的 `election.candidates`、`reviews` 和 `teacher_work` 对照首稿、审查意见和末稿。导入稿没有本机执行证明，允许执行代码时也不能倒推原稿已经运行过。首稿正确率、退稿改对率和改坏率需另外用独立依据核对。不要用末次审查通过率代替这三项。

单教师审查启用 `bind_single_draft` 后，如果审查有依据且末行仅为 `PASS` 或 `REVISE_TEACHER`，程序把决定绑定到唯一原稿。原始回复保持不变。错号、相互冲突的决定或缺少依据仍视为无效，多稿竞选仍须明确给出编号。没有此设置的旧批次沿用原协议。

通用配置 1.10 还启用 `revision.accept_labeled_revise`。仅单教师单稿且有审查依据时，末行的 `REVISE A` 可退回给唯一的教师。这个简称不能用于放行或指定学生。原始决定仍在审查回执中。

在 `outcome.json` 查看实际执行的代码、返回值或错误。用 `lib.tutor_export --inspect` 查看 `agent_mode`、`python_offered`、`python_runs` 和 `python_errors`。执行成功不能代替核对输入、推导和要求。将已确认的调用做成示范见下文 `--verify`。不同权限分开维护教学前缀。常规训练导出仍保留一问一答，同题对照不能同时当两道独立题入库。

配图模式 `geometry-illustrated-1.1` 可辅助核对简单 SVG 的顶点对应、延长方向和底边归属。坐标是待核线索。没有线索也要审查证明。仅正文出现可定位的冲突时，原作者可在修订工具中提交一次局部更正，程序保留其余正文、重新送审。图本身冲突、歧义或补丁不适用时保留原稿待核。复核旧的配图解答，在原输入行保留题目、编号和原题图片，把 `render_report` 换成 `"geometry_followup":"recheck"`。用 `--revise-from` 指向原配图解答目录，选择新版配图配置和 `--teacher-drafts 1`，输出到新目录。此过程不会更改原图和既有导出。

### 切换任务类型

用 `--task-profile` 可以从当前整套配置中按名称选取课例，例如 `"@math"`（数学）、`"@adaptive"`（通用任务）或 `"@geometry-proof"`（几何证明）。在 PowerShell 中请保留引号。也可以直接指定独立的 JSON 文件路径。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile "@math" --input questions.jsonl --output .dataforge/math --teacher-drafts 1
```

按名称新建批次时，`manifest.json` 的 `task_profile` 保存选中课例的全文，`context_tuning` 记录课例名、配置名、版本和整套配置的摘要。恢复时可省略 `--task-profile` 或沿用原名称，两种方式都读取清单快照。要试用改过的课例，请使用新的输出目录。

以 [通知整理配置](../../../configs/tutor-notice.json) 为例。程序读取任务配置，按角色组装消息，继续使用原来的起草、送审、退回和断点机制。新建任务时可以复制这一个文件，换一组指令和示范。

```json
{"case_id":"meeting","question":"整理成参会提醒。周二会议从线上改到一楼，时间仍是下午三点。"}
```

将该行保存成 `notice.jsonl`，运行以下命令。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-notice.json --input notice.jsonl --output .dataforge/notice --teacher-drafts 1 --next-prefix .dataforge/notice-trial.json
```

| 字段 | 归属 |
| --- | --- |
| `id`、`version` | 标识任务和修订版本。内容随批次冻结。更新配置后使用新目录，恢复旧批次可省略配置。 |
| `teacher`、`student` | 分别定义起草和交付的职责。学生只处理当前任务。 |
| `teacher_thinking` | 可选布尔值。默认开启，设为 false 仅让起草教师直接交付，审查仍使用高强度思考。 |
| `review` | 说明本任务哪些差错会影响使用。审查员独立判断，程序保留原判。 |
| `examples` | 其他任务实例的 `question`、`draft`、`feedback` 和 `verdict`。判定填 `pass` 或 `revise`，程序按审查对象写入决定。可以留空。当前题原文相同的示范不会发送。 |
| `tools` | 默认示例为 `[]`。可列出 `calculate`、`check_python`。后者还要求单教师模式和显式 `--notebook`。无权使用的工具请求不执行。 |

带配置的学习版本使用 `tutor-lessons/2`。下一批用相同的 `--task-profile` 和 `--prefix`，全量配置需一致。切换任务请先不带前缀。只含教师解答的版本也能用于师生流程，含教师审查对话的版本不能混入学生审查。

### 看图、验收和返工

这些入口运行在本地。用 `configs/tutor-code.json` 处理小型 Python 纯函数，用 `configs/tutor-design.json` 制作桌面 SVG，用 `configs/tutor-olympiad.json` 解读数学题图。建议在独立目录试一小批，保持题目、参考答案、渲染结果与运行目录分开。示例中的 MODEL_ID 取本机实际模型 ID。

#### 原卷题图

可选字段 `image` 指向输入文件所在目录内的单张静态 PNG 或 JPEG，安装 Pillow。服务需在 `/props` 声明 `modalities.vision=true`。图片随批次冻结，正文仍是用户原话。教师、学生、审查员与后续修改看到同一张题图。原图改变后请开新批次。同一句作答要求配不同的图可以组成示范，已在示范里用过的图不能再当新题。只按图片原始字节识别重复，跨分辨率和重绘版本仍需另查。

```json
{"case_id":"polygon","question":"求阴影面积，并说明理由。","image":"figures/polygon.png"}
```

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-olympiad.json --teacher-drafts 1 --input exercises.jsonl --output .dataforge/polygons
```

独立核对读图、假设、关键等式、单位和结论。官方解答与隐藏用例不要放进输入或前缀。仅返回选项、没有有效审查决定时保留 `invalid_review`。若只需补审，保留原题和图片，把原稿完整填入 `teacher_work`，在新目录用 `--teacher-drafts 1 --max-calls 1`。这次只记录补审的用量，统计成本要加上前序批次。

#### 先画图再证明

若需要从题图恢复几何关系或尝试辅助线，先用同一份原题做一次独立作图。作图和证明都用支持视觉的同一模型。安装 `requirements-tutor.txt` 和 [SVG 本地渲染工具](../../../scripts/design/README.md)，准备上文格式的 exercises.jsonl。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-geometry-draw.json --input exercises.jsonl --output .dataforge/sketch --teacher-drafts 1 --notebook
node scripts/design/render_geometry.cjs --run .dataforge/sketch --output .dataforge/figures
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-geometry-proof.json --input .dataforge/figures/solve.jsonl --output .dataforge/solutions --teacher-drafts 1 --revise-from .dataforge/sketch
```

在 figures 目录逐题对照原题、`given.png` 和 `render.png`。检查顶点顺序、点线依赖及辅助点是否由条件独立构造。模型可用隔离笔记本核算坐标，数值吻合仍需一般性证明。若图不可信，可从解答清单中移出该行，沿用普通原卷解题路径。

解题者看到自己的 SVG 和渲染图。独立审查只使用原题和正式证明，读者不应依赖草图才能读懂。两批用量分别计入。仅把 solutions 交给导出流程，验收时另查证明是否偷偷沿用了图上的特殊位置。普通解题命令不会触发制图。

#### 同一道题再写一版

只解题时沿用上面的命令。想训练按要求作图和不用图也说得清的两种能力时，选择一批已经通过审查的本地单教师解答。选原题本身允许两种作答形式的题。用 `--case` 选题，可重复指定。几何证明批次可省略题号，从混合奥赛卷起步时须明确选题。以下命令从没有辅助图的首解开始。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-geometry-proof.json --teacher-drafts 1 --input exercises.jsonl --output .dataforge/first
python -m lib.tutor_geometry --run .dataforge/first --output .dataforge/companion
python -m lib.tutor_export --run .dataforge/first --geometry-companion .dataforge/companion --inspect .dataforge/pair-checks.jsonl
```

已有解答就跳过第一条。起点也可以是上节的 `.dataforge/solutions`，后两条命令中的 `--run` 都指向该目录。方向按来源确定。

- **先解后画**。原作者在同题对话里看自己的解答，写分层 SVG，工具渲染后接着写配图版正文。需本机视觉、笔记本和上述 Node 渲染依赖。审查员收到原题、SVG 和新正文，不看前一稿。源代码检查不能代替看实际图像。
- **先画后解，再写文字版**。原作者看到已核对的图、配图解答和写文字版的请求。审查员只看原题和新解答。原题若有图片，仍保留原图。要练习完全没有图片的聊天，从有完整条件且不含图片的题干开始。

按原命令恢复时重用收据，保留原题、模型和对话中的公开作品。独立审查、内部推理和其他题的记录不回填给作者。只对首解续接一次。看 `draw/` 中的作图请求、`figures/<题号>/` 的两层图及 `solution/` 中的新解。反向续写复用首解已有的图。每个阶段单独记录调用与用量，核算整题时还要计入首解和作图阶段。

两稿接续生成可能共享错误。逐份对照原题，检查构造说明、点序、实际渲染、证明依据与末答。检查表按 `geometry_pair` 关联，分别填 `split` 与 `evidence`。某一版可以单独 `hold`，两版若均发布必须同属 `train` 或同属 `evaluation`。检查表及首解不能拿另一批替换。

```sh
python -m lib.tutor_export --run .dataforge/first --geometry-companion .dataforge/companion --decisions .dataforge/pair-checks.jsonl --output .dataforge/pair-release
```

交付仍为单轮问答。两版在原题后分别写明作答形式，配图目标含已渲染的 SVG 代码及完整解答，文字目标只有正文。训练输入不附加另一版解答或辅助图。按原题数量统计覆盖面，两版只算一道题。

#### 代码与设计

代码题的隐藏用例按题号保存为 JSON。签名顺序取自任务约定，`question_sha256` 使用原始题目 UTF-8 字节。准备正常输入、边界输入和能区分常见错误的反例。

```json
{"pick":{"question_sha256":"QUESTION_SHA256","function":"pick","parameters":["items"],"tests":[{"args":[[0,9]],"expected":0}]}}
```

```sh
python -m lib.tutor_code_check --run .dataforge/code --checks checks.json --output .dataforge/checks-report.json
```

该命令复用 `requirements-tutor.txt` 中的独立 Monty 运行器。检查单个函数、参数、返回值与类型和调用前后的输入状态。源码和调用合计不超过 4096 字节，输出连同输入状态不超过 2048 字节，单例 0.5 秒。执行出错与答案不符分别报告。通过只覆盖已列输入，仍须阅读实现，检查边界、命名和复杂度。不要将不受支持的 Python 功能判为数学或业务错误。

设计任务默认直接制作，审查仍可思考。使用[离线 SVG 检查](../../../scripts/design/README.md)生成 `inspection.json` 与 `render.png`。审查模型初次看到的是源码。请再看真实画面，尤其检查暗部轮廓、文字遮挡、数据比例及阅读顺序。像素可见不能证明设计优秀。

```sh
node scripts/design/inspect_svg.cjs --input .dataforge/art/poster/outcome.json --field teacher_work --spec poster-spec.json --output proof/poster
```

#### 检查发现问题后

新建输入文件，保留题号、原题、原图，另写 `feedback`。若有实际渲染图，将 `render_report` 指向上一步的检查报告，路径相对新输入文件。不要在该行再填 `teacher_work`。

```json
{"case_id":"poster","question":"设计一张放映海报。","feedback":"投影机与夜空颜色过于接近，缩小后难以识别。","render_report":"proof/poster/inspection.json"}
```

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-design.json --teacher-drafts 1 --input revisions.jsonl --revise-from .dataforge/art --output .dataforge/art-edited
```

先重放原批次收据，核对任务归属、原题及可选的作品与渲染摘要。只有作者收到旧稿、反馈和预览。审查新作品时不回灌旧稿或外部意见。原目录保留，修订后的作品需要重新检查。下一批学习可用 `lib.tutor_lessons --select` 选已核准示范，用 `--false-pass` 单独纠正误放行的评审，避免把带错作品当成教师答案。

#### 导出

```sh
python -m lib.tutor_export --run .dataforge/code --code-report .dataforge/checks-report.json --run .dataforge/art-edited --render-report proof/edited/inspection.json --run .dataforge/polygons --inspect .dataforge/decisions.jsonl
python -m lib.tutor_export --run .dataforge/code --code-report .dataforge/checks-report.json --run .dataforge/art-edited --render-report proof/edited/inspection.json --run .dataforge/polygons --decisions .dataforge/decisions.jsonl --output .dataforge/release
```

两个命令之间逐条填写 `split` 与 `evidence`。未核实保持 `hold`，自有训练样本用 `train`，隔离评测题用 `evaluation`。证据应写明实际核对了什么及限制。检查单是操作者的确认记录，不能替代独立验算。输入、稿件、收据或检查报告改变后重新生成检查单。一个题号的多版可以一起核对，同一题只选一版。代码须有对应批次的完整通过报告，设计须有对应 SVG 和 PNG 的无错误报告。重复参数可附多批。

交付目录 `tutor-release/1` 中的 `train.jsonl`、`evaluation.jsonl` 沿用 messages 和可选 images 相对路径。只选原问题与终稿，数学解答正文保留推导。旧稿、原生推理、审查记录和内部反馈仍在本地收据。若要训练原生推理，先独立验证该部分。来源、判定和行号见 `audit.jsonl`，汇总见 `manifest.json`。耗时区分排队在内的请求耗时和引擎报告的预填充加解码时间。导出不会训练模型或发布样本。

### 证据核查与返修验收

分歧复盘与新题对照见[评审上下文校准](../../../docs/architecture/reviewer-calibration.md)。普通作者任务沿用原经验路径。

用于本地纯文字数学单作者任务。启动前准备兼容的本地模型服务。把 `MODEL_ID` 换成实际模型标识。新题 JSONL 每条有 `case_id` 和 `question`，可加 `reference`（数值请用整数或字符串），有独立解法时再加 `worked_solution`。旧稿放在 `teacher_work`。带编号的外部盲测使用另一份输入，只传问题、编号和 `steps` 数组。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-math.json --input questions.jsonl --output .dataforge/answers --evidence-review
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-math-en.json --input drafts.jsonl --output .dataforge/repairs --evidence-review --repair-existing --self-challenge --max-calls 6 --effort high
```

- 普通新题由教师独立作答，负责人核对稿件和参考。数值只核对末答，证明和举例仍要审。非数值或无法定位的结果标为 `unresolved`。确认存在冲突时，自动放行会被挡住。检查是否误把中间量放进了结果框。
- 有争议的题可加 `--self-challenge`。只有质疑模式要求首稿先找反例。负责人可选 `PROBE`，最多对该稿追问一次。意见有算错、缺依据或裁决存在矛盾时，在同一调用上限内至多补核一次。复核本身也可能出错。仍有冲突时查 `assessment_audit` 和相应收据，不自动改成成功。
- 返修优先传递能定位到作者原文的争议行和程序核算结果。评语全文保留在收据中。找到争议行不代表它一定有错。独立读者核查双方共同引用的原句时看不到两人的结论。只有解答与自身的原生推理能成为作者输出。导入稿不会直接成为新生成的训练记录。
- 缺省思考档为 `high`，支持相应参数的本机服务可用 `xhigh`。这表示请求设置，实际支持程度以引擎为准。换配置要新建批次。恢复原批次复用原命令和目录。

**检查修改方向。** 先导出验收表，再逐稿独立核对。每稿填写 `outcome`（`success` 或 `failure`）和可复查的 `evidence`，未知时两项留空。不能改题目、稿件、顺序和摘要。表内不预填模型意见。

```sh
python -m lib.tutor_calibration inspect --run .dataforge/repairs --output .dataforge/checks.json
python -m lib.tutor_calibration score --run .dataforge/repairs --assessments .dataforge/checks.json --output .dataforge/changes.json
python -m lib.tutor_calibration learn --run .dataforge/repairs --assessments .dataforge/checks.json --case CASE_ID --library .dataforge/lesson-bank --local-url LOCAL_URL_WITH_V1 --model MODEL_ID --output .dataforge/proposal.json
```

`score` 分别计算相邻修改与首稿到终稿的变化。只保留一个版本时单列。独立验收与自动裁决分开，不能据此更改原批次。前两条命令离线运行。`learn` 只为选中的、每稿均有确认依据的返修生成候选。用同一任务配置在另一题上加 `--teacher-memory EDITION_ID 1 --library .dataforge/lesson-bank` 试用，并与不带该项的请求对照。没有实测收益时维持候选状态。

**外部盲测。** 从 [ProcessBench](https://huggingface.co/datasets/Qwen/ProcessBench) 取四份 JSON 放在 `SPLIT_DIR`。用空目录抽样。题号与源文件摘要保存在 `selection.json`。只在最后一步打开标签。

```sh
python -m lib.tutor_calibration sample --source SPLIT_DIR --seed 20261216 --per-group 1 --output .dataforge/selected
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-math-en.json --input .dataforge/selected/blind.jsonl --output .dataforge/decisions --evidence-review
python -m lib.tutor_calibration benchmark --run .dataforge/decisions --labels .dataforge/selected/labels.json --output .dataforge/accuracy.json
```

盲测应保留全部样本。审查命令退出码 2 代表存在未通过的稿件，含有故意选取的错稿时应继续评分。检查 `decision` 和 `first_error`。只审不修时，明确退修的状态会是 `budget_exhausted`。首错按 0 起算，正确为 -1，未决为空。若要专查早期错误，在新批次加 `--verify-prefix`。只给第二位读者看首错位置之前的段落，后文不可见。前缀无错不能推翻整稿的退修。每题总上限两次，与补核共用。结果提供原记录与离线重读两种口径，未确定首错位置不算准确。小样本准确率与官方全榜指标不同。

详见[验收记录](../../../docs/architecture/tutor-evidence-acceptance.md)。本机输出包含问题、推理与收据，请保留在本地目录。

### 作者自我质疑与单题负责人

纯文字数学题可以加 `--self-challenge`。适用于需要检查中间断言的题目。普通批次默认关闭。同一个本地模型在不同对话里承担作者、质疑者和负责人。负责人接管原来的审查席位。

新题在 JSONL 每行放 `case_id` 和 `question`。已有稿件则每行再放 `teacher_work`，另起一个批次。英文题可换用 `configs/tutor-math-en.json`。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-math.json --input questions.jsonl --output .dataforge/math-unit --self-challenge
python -m lib.tutor_dialogue --model MODEL_ID --task-profile configs/tutor-math.json --input drafts.jsonl --output .dataforge/math-corrections --self-challenge --repair-existing --max-calls 6
```

作者从原题和解答出发找反例或独立验算。原句定位只给行号和引文。负责人看到原题、当前稿、历次分歧和已有检查证据，可以保留成立的原解、退回具体缺陷、暂存缺题或用 `DEFER` 留下未决争议。发现算式冲突时仍然阻止放行。新稿直接交负责人，只有负责人认为补查会改变决定时才用 `PROBE` 追问同一作者。每稿最多一次定点追问，并为下次决定预留调用。

新题至少需要三次调用。导入稿件默认用两次调用做盲审，允许修订时加 `--repair-existing` 并预留至少四次调用。预算用尽、证据不全或争议未决都不能计为通过。导入稿件没有原生作者收据，不能直接投影为训练目标。

断点按 `manifest.json` 中的 `work_unit` 版本回放。查 `outcome.json` 的 `reviews[].draft_call` 找到实际受审稿，零表示导入稿。`challenge_calls` 对应质疑收据。生成训练目标时取最终作者稿和对应的原生推理，质疑和负责人意见只用于审计。

### 离线对比审查版本

先把相同的待审稿分别交给两个版本。每行包含 `case_id`、`question` 和相同的 `teacher_work`。两批都用 `--teacher-drafts 1 --max-calls 1`。不要把答案标签写进题目或经验。独立核实后将标签保存为单独的 JSON 对象，例如 `{"correct":"PASS","wrong":"REVISE_TEACHER"}`，键对应实际题号。

对比作者自我质疑时，实验组改用上述数学配置与 `--self-challenge --max-calls 2`，保持同一题目和稿件，关闭返修。`DEFER` 和没有完整裁决的样本列入未完成。

对同题自适应配置，使用 `--agent-environment text` 可以只审已有的完整稿件。把上一版配置保存为 `control.json`，编辑新版本的 `review` 和 `examples`，保持作者和交付指令不变。两批使用不同目录。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --input drafts.jsonl --output .dataforge/control --task-profile control.json --agent-environment text --teacher-drafts 1 --max-calls 1
python -m lib.tutor_dialogue --model MODEL_ID --input drafts.jsonl --output .dataforge/trial --task-profile configs/tutor-adaptive.json --agent-environment text --teacher-drafts 1 --max-calls 1
```

这种批次只发送审查请求，不重新生成或执行代码。外部稿件不会凭空获得历史运行回执。若待判内容依赖历史工具证据，应从原批次核实回执，不能只复制正文。审查决定为 `REVISE_TEACHER` 时，单次调用额度已用完，运行状态会显示 `budget_exhausted`。对照按保存的决定计分，缺少决定仍算未完成。

```sh
python -m lib.tutor_compare --baseline .dataforge/control --candidate .dataforge/trial --labels expected.json
```

该命令只重放收据，比较模型决定与外部标签。检查两批的题目、稿件、模型、接口、任务类别和输出上限。若有误放行、误退回等新增退步，或两版持平、样本只覆盖一种标签、决定不完整，则建议保留原版。只有出现改进且没有退步时才建议扩大验证。没有自动发布或更改模型权重。

### 学生交付

- 每行可提供 `teacher_work` 跳过教师首稿。有了教师稿，还可提供 `student_answer` 作为第一份回答。单稿时两者齐备就直接送审。其余输入字段不会发给模型。
- `answer` 模式下，末答错误、缺项或互相矛盾时退修。仅中间推导或附加说明有问题时，审查员可写入意见，末答正确仍可放行。要检查推导请选 `full`。
- 默认每题一份回答。多份回答只用于 `answer`。各稿共用同一教师解稿，在独立上下文中作答，可能沿用同一个错误。第二稿侧重如何发现解法，第三稿侧重取舍和边界。获选原文直接交付。

### 教师直接交付

`--teacher-drafts` 不能与 `--answers` 或 `--review-mode full` 同用。输入中不要带 `student_answer`。最终解稿保存在 `teacher_work`，`student_answer` 为空。

选 `--teacher-drafts 1` 可从原题开始，也可直接审查现有教师稿。若只想每题审查一次，在 `drafts.jsonl` 每行都提供 `teacher_work`，并设置 `--max-calls 1`。以下示例直接送审一份完整解答。

```json
{"case_id":"area-01","question":"一个立方体的体积是 1 立方英尺。它的表面积是多少平方英寸？请说明。","teacher_work":"棱长为 1 英尺，即 12 英寸。每个面的面积为 144 平方英寸，六个面共 864 平方英寸。"}
```

```sh
python -m lib.tutor_dialogue --input drafts.jsonl --model MODEL_ID --teacher-drafts 1 --max-calls 1 --output .dataforge/teacher-review
```

审查员要求修改时，以上命令会保存原稿和意见，以 `budget_exhausted` 结束该题。若希望同一批次能改稿和复审，创建时就要为这两次请求留出预算。

选 `--teacher-drafts 2` 或 `3` 时，每行只提供 `case_id` 和 `question`。各路教师从同一教学前缀独立求解，互不可见。单槽服务会依次生成。各路使用相同的采样配置，确定性解码可能产生相同的解稿。

```sh
python -m lib.tutor_dialogue --input questions.jsonl --model MODEL_ID --teacher-drafts 2 --max-calls 10 --output .dataforge/teacher-pair
```

### 选稿与退修

- 学生多答和教师多稿都按题目与原文的摘要确定匿名顺序。完全相同的原文只展示一次。若全部未通过，只退回审查员指定的一稿，修改后单独复审。
- 需要教师修正时，审查员用第一人称提出疑点。程序把疑点附在教师原稿后，供教师接着核对和推导。疑点仅用于返修，不写入教师的原生推理或正式交付。原稿和审查收据分别保留。走学生交付时，教师改稿后学生重新作答。
- 仅学生交付出错时，学生对照原题、教师解稿、上一份交付和对应反馈修改。每次改稿都将新的交付送回独立审查。

### 教师的教学前缀与计算工具

可加 `--prefix lessons.json`。文件含 `messages` 数组，以完成的教师答复结束。系统消息由本次协议提供。只有教师加载完整教学前缀，首稿和返修均保留，历史工具调用不会重放。请先核实教学样例确已修正，不要混入待测题和答案键。

预算允许时，教师可按需把多项计算集中在一轮工具调用中，收到结果后完成解答。数值计算器支持受限数学表达式。需要枚举或计数时，可为 `--teacher-drafts 1` 启用可选的 `--notebook`。新批次只有单路教师能使用笔记本。

```sh
python -m pip install -r requirements-tutor.txt
python -m lib.tutor_dialogue --input questions.jsonl --model MODEL_ID --teacher-drafts 1 --notebook --max-calls 10 --output .dataforge/teacher-single
```

笔记本使用独立 Monty 进程运行受限 Python，每次从空环境开始。代码上限 4096 字节，输出上限 2048 字节，执行时间上限 0.5 秒。使用 `itertools.combinations` 等枚举，精确分数表达式可交给 `calculate`。`fractions`、NumPy 和 SymPy 不可导入。仅接受实际工具请求，正文中的代码永不自动执行。一次工具往返后的模型续答也占用请求次数。

恢复时保留 `--notebook` 和原目录。计算收据按题目和代码复用，可在 `observations` 中查到调用序号、作者和结果或错误。核对时要看代码使用的条件，执行成功也可能算错对象。已被后续请求使用的笔记本收据缺失或被改动会中止恢复。

### 用验收结果提炼经验

代码、通知、静态 SVG 和数学四种本地配置从 1.3 起支持三种相互隔离的对话。首稿只读已完成的示范。退修时，作者看原稿、可能有误的意见和保留正确部分的改稿。审查员读独立的评判示范。显式指定 ``--prefix`` 的教学历史优先于内置首稿示范。配置中的 ``revision.teach_drafts`` 仅影响新批次。建议先在一个环境验证，切换工具权限时重新判断哪些结论有执行证据。

新批次冻结的 `draft_examples_version=2` 还处理一种异常。当无工具首稿正常结束却只有推理、正文为空时，若能保留审查所需次数，教师可再提交一次正文。第一份收据原样保存，不把推理复制为成品。第二次仍空则标为未完成。旧批次继续沿用原协议。

要让一次错放或一次成功影响以后的生成，先确定最终作品实际解决了什么，再提炼候选。下面的 ``binding`` 是已配置的生成模型绑定，``run`` 是已完成的单教师批次目录。``outcome`` 和 ``evidence`` 来自对终稿的实际验收。只读预览和按记录回放不会发送模型请求。

```python
from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
from lib.bootstrap.tutor_dialogue import tutor_experience, learn_tutor_experience

preview = tutor_experience(run, case_id)
print(preview["question"], preview["answer"])
# 阅读交付后再确认 success 或 failure，并提供可复核的验收依据。
bank = google_reasoning_bank_application(binding)
proposal = learn_tutor_experience(
    run, case_id, bank=bank, manifest_sha256=preview["manifest_sha256"],
    answer_sha256=preview["answer_sha256"], outcome=outcome, evidence=evidence,
)
if proposal["status"] == "candidate":
    print(proposal["id"], list(enumerate(proposal["upstream_memory_items"], 1)))
```

首次显式提炼可能产生一次模型调用。相同输入和策略复用收据。只有模型的通过标签、未改动的外部稿或缺少真实教师回复的记录，不能代替验收。图片保留来源摘要，不用于视觉经验归纳。使用 ``parent_id`` 继续同一配置的版本，配置不一致时请重建候选。

只选择一条可迁移的经验，给相同配置的新批次试用。编号从 1 开始。下面的命令不激活其他条目，也不让审查员看到这条建议。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --teacher-drafts 1 --task-profile configs/tutor-notice.json --agent-environment text --teacher-memory EDITION_ID 1 --input next.jsonl --output .dataforge/next
```

另开对照批次时省去 ``--teacher-memory``，并使用新的输出目录。恢复已有批次沿用其冻结的条目。对照时分别保留审查决定、返稿、独立验收与请求用量。同题改对能说明该题已修复，跨题有效性须另用新任务核对。

### 用 MaTTS 对照同题教师稿

已有两次独立作答时，直接用 `inspect` 离线回放。适用于 `--teacher-drafts 1` 搭配任一 `configs/tutor-*.json` 或自定义任务配置。两次都要有实际作者交付，题号、题目、图片、导入原稿等冻结输入及完整任务配置必须相同。匿名选稿、只有审查记录的导入稿和无配置的旧数学协议不进这条入口。几何作图只验收草图，证明另用对应配置。提炼使用图片摘要，视觉判断仍需核对原图。

例如将论文中可以提供给模型的节选和问题放进 `paper.jsonl` 的同一条 `question`。以下是格式示意。

```json
{"case_id":"study-a","question":"节选：本组共抽查十条记录，其中七条呈阳性。问题：本组检测呈阳性的记录有多少条？"}
```

```sh
python -m lib.tutor_dialogue --input paper.jsonl --model MODEL_ID --task-profile configs/tutor-adaptive.json --teacher-drafts 1 --agent-environment text --output .dataforge/paper-a
python -m lib.tutor_dialogue --input paper.jsonl --model MODEL_ID --task-profile configs/tutor-adaptive.json --teacher-drafts 1 --agent-environment text --output .dataforge/paper-b
python -m lib.tutor_matts inspect --run .dataforge/paper-a --run .dataforge/paper-b --case study-a --output .dataforge/assessments.json
```

可重复 `--run` 加入更多不同终稿。验收表用相对于它自身的批次路径，保留问题、终稿、配置和收据摘要。只填写每个 `attempts` 条目的 `outcome`（`success` 或 `failure`）及 `evidence`（实际核对依据）。例如，回答“十条”混淆了抽样总数和阳性数，回答“七条”与节选的阳性数一致。按实际稿件判断。模型审查意见可能有误，只有标签不够。没有确认的成功和失败，或稿件相同，就保留原批次，不发起对照提炼。

```sh
python -m lib.tutor_matts learn --assessments .dataforge/assessments.json --library .dataforge/tutor-memory --local-url http://127.0.0.1:8080/v1 --model MODEL_ID
```

`learn` 重新核验每份交付和收据，通过 Google ReasoningBank 的 `WebArena/induce_scaling.py` 一次对照所选轨迹。可将 `--local-url` 换成 `--backend BACKEND` 指定已配置服务。提炼服务会收到题目、真实作者推理与动作、记录到的工具结果、审查观察和验收依据，可能产生费用。相同输入、父版和设置复用收据。使用 `--parent EDITION_ID` 可延续同一配置的版本。

返回 `no_update` 时不创建版本。返回 `candidate` 时先阅读 `upstream_memory_items`，再用输出的 `id` 和从 1 开始的条目编号在新题试用。候选不会自动激活。需用同一个库，省略 `--library` 时用个人默认库。

```sh
python -m lib.tutor_dialogue --input held-out.jsonl --model MODEL_ID --task-profile configs/tutor-adaptive.json --teacher-drafts 1 --agent-environment text --library .dataforge/tutor-memory --teacher-memory EDITION_ID 1 --output .dataforge/paper-trial
```

程序入口为 `lib.bootstrap.tutor_dialogue.inspect_tutor_contrast(runs, case_id)` 和 `learn_tutor_contrast(runs, case_id, bank=bank, assessments=form)`。离线验证见 `tests/test_tutor_dialogue.py`。

### 让下一批从已完成的题里学习

`--teacher-drafts 1` 可将本批的完整解答做成下一批的多轮上下文。教师和审查员仍用高思考强度，每次审查只请求一次，不开放工具。新版本不改变模型权重、旧批次或已有训练数据。

```sh
python -m lib.tutor_dialogue --model MODEL_ID --teacher-drafts 1 --input batch-a.jsonl --output .dataforge/a --next-prefix .dataforge/trial-a.json
python -m lib.tutor_dialogue --model MODEL_ID --teacher-drafts 1 --input batch-b.jsonl --prefix .dataforge/trial-a.json --output .dataforge/b --next-prefix .dataforge/trial-b.json
```

每一批结束后离线核对已有收据，继承完整的父版上下文，自动追加本批已放行的教师终稿。没有放行就不创建新文件。如果有题未通过，命令仍返回退出码 2，应查看批次结果。自动得到的 `trial` 只适合试用，模型有可能误放行。不会自动加入本批的退稿、审查意见或验算，也不会自动设为默认。已结束的单教师批次可直接运行下一条命令，不用再次推理。

```sh
python -m lib.tutor_lessons --run .dataforge/a --output .dataforge/checked-a.json --select item01 item02 --reviews item01 --verify "CALL_ID=穷举核对了两种计数，抽样等可能仍需根据题意证明。"
```

- `--select` 只选已核实的放行稿。未指定题号和误放行标注时生成试用版。题号取自 `case_id`。
- `--reviews` 要求该题每轮意见都可靠。审查员看到其他题的原稿与当时判断、修正稿与复核判断。教师只学通过的解答。退回理由有误时只选择解答。原生推理保留在收据中，角色之间不传递。
- `--false-pass "item03=这里把所有组的人次总和写成了每一组的人次，末答正确但旁证需修正。"` 把确认的误放行转成审查员的纠错示范。原判和修改原因分开保存。该题不会进入教师上下文，也不可同时列入 `--select`。仅标注误放行时，不会顺带选入其他题。再次测试请使用没有出现在示范里的题目。
- `--verify` 可重复传入。用收据里 `tool_calls[].id` 替换 `CALL_ID`，写清结果能核对什么、还需要怎样的证明。可用 `--checks .dataforge/previous` 指向同题同稿的历史批次，包含旧版 1.18.1 审查员的验算。默认从本批教师取证。只接受紧随调用返回、代码和题稿一致的成功笔记本记录。重建时不执行历史代码。
- 代码示范单独做成后续问答，保存实际执行者。仅在教师当前能用 `check_python` 时展示代码。关闭笔记本或已无工具轮次时展示同一验算的数值、范围与证明边界。审查员没有笔记本权限。
- 试用和对照使用相同的新题、模型、预算及分离的输出目录。检查完整解法、误放行、误退回、模型请求数与耗时。发布前独立核对。迁移变差时在下一批的 `--prefix` 换回父版。程序能拦截原题原文重现，改写题和近似题需要另行检查。
- 每版保存父版摘要和来源收据摘要。新版本请用新文件名。上下文逐批增加，长批次注意模型可容纳的总长度。需要精简时，从较早父版重新选择示范，保留历史文件。

### 请求预算、结果与恢复

- 新批次默认每题最多 10 次模型请求，含工具续轮、返稿与复审。通过即停。新建时可用 `--max-calls` 调整，恢复时省略该参数沿用原上限，包括原有的 8 次任务。显式改动已冻结上限需要另建批次。
- 教师从原题独立求解时，至少需要教师份数加一次审查。单路教师每题都有现成稿时最低为一次。
- 走学生交付时，`--max-calls` 每题至少为 3，且须容纳教师首稿、全部候选和首次审查。以 `--answers 3` 为例，从原题开始至少需要 5 次，已有教师稿需 4 次，同时提供教师稿和第一份回答需 3 次。任何一题预算不足都会在批次开始前报错。工具续轮只能使用留足交付和审查后剩余的次数。
- 若剩余次数无法覆盖退修后的交付和复审，则保留未通过稿并以 `budget_exhausted` 结束。批次全部放行时退出码为 0，有未通过题时为 2。
- 自适应配置允许作者核实后保留原解。原定复审会收到署明来源的争议点。连续两次交付和退回意见都相同时，状态为 `unresolved_dispute`，当前题保留两次记录并停止自动重试，后续题照常继续。核对题设和争议点后可从原批次另开返修。
- 查看每题的 `outcome.json` 和按序号保存的请求。只有 `review_passed` 代表审查员放行。它不等于独立核验，也不会直接写进训练集。预算耗尽、正文截断、工具或审查格式异常均不放行。原命令可恢复已确认请求。请求状态未知时先核实服务端记录，避免重复派发。输入、角色或收据不符时停止恢复。
- 选稿时查看 `outcome.json` 的 `election.candidates` 和 `election.order`。后者将字母映射到从 0 开始的候选下标。`selected` 指首轮获选稿，全部退回时它为空，`repair_base` 指首轮待修稿。最终是否放行看 `status`。导入的学生首稿 `call` 为 0，导入的教师稿 `start_call` 和 `call` 均为 0。教师独立求解的请求区间为 `start_call` 到 `call`，未完成稿件只在 `incomplete` 里记录区间，不参与选稿。分析通过率时还需单独对照标准答案，所有未交付的题也计入分母。
- 恢复时沿用 `manifest.json` 的版本、模式与候选数。更改任务输入、模型、审查模式、候选数或请求上限时使用新的输出目录。

入口和维护分工见[功能目录](../../../docs/architecture/agent-features.md#多轮教学与自动审查)。定向验证使用 `tests/test_tutor_dialogue.py` 和 `tests/test_tutor_calculation.py`。

### 对照完整教学对话与修正依据

`--prefix` 传入完整的教学对话，包括错稿、转向依据和失败的工具记录。分析时可以另存一份按消息位置标注的对照表，保留原上下文。未经同题验证，不用选段替代完整教学对话。

1. 按原题分组，核对题目条件、实际要求和后续更正。最后一轮可能只在讨论旁注。先找到能独立回答原题的版本。
2. 对比退稿意见、前后解稿和实际验算。标记最早被证据推翻的步骤和依赖这一步的结论。把它们从正确示范的候选里排除，原始对话不变。某次程序执行成功只说明代码跑通了，还须检查它计算的对象。
3. 解题示范保留原题、通向正确结论的关键推导和末答。若有价值的是改变方向的理由，把反例、边界检查或修正依据保留在解答里。不能确认的片段留待核查，不能只凭末答相同入选。
4. 单独教纠错时，将待检验的旧断言标在题目里，让示范回答解释检验方法和修正后的推导。不要把错误旧稿当作另一条正确的助手回答。两种示范分别使用，留出题不可混入任一前缀。

例如，问七个连续奇数之和时，旧稿把第二组写成 15 到 29。可以保留“按七项分组”的思路和“首尾相差 12”的核对依据，重新确认末项为 27、和为 147。若只想教纠错，才在输入里引用待核查的错误分组。

### 旧批次的审查与恢复

以下规则仅用于恢复旧清单。若要使用新版，请新建输出目录。

- 1.19 已改为模型直接核对。1.19.1 在全文核对中加入了两份总数相同的示范稿，区分分项归属错误和单纯的叙述顺序不同。教师在没有工具可用时会收到直接交付正文的提醒。原有批次不会更换审查示例。

#### 1.7 至 1.11 的师生审查与教师选稿

1.7 使用双稿全审，1.8 只审学生末答，1.9 和 1.10 用于学生多答选稿。1.10 在正确候选间优先比较对关键做法来由的讲解，1.9 仍用原选稿提示。1.11 直接从独立教师稿中按末答选稿，正确稿之间再比推导。旧批次的教师选稿从原题开始，不导入现成教师稿。

教师和审查员均可调用数值计算器，一次审查可能产生多次请求。表达式和返回保存在 `observations`。工具标签误写进正文时，可在预算内重新收尾一次。师生模式开始审查时若还剩至少 4 次请求，会为可能的教师修正、学生重答和复审预留 3 次。收尾请求可能占用预留次数。教师最后一次改稿时可能移除旧题工具演示，保留本题已有推导、反馈和计算记录。

仅 1.7 的双稿全审执行以下检查。

- 程序先复算两份稿里能可靠识别的数值等式。有反例时直接把原式、位置和各边的值送回作者，记录在 `reviews`，来源为 `calculator`。这一步无需模型请求。未找到矛盾不代表证明正确，仍需审查员判断。
- 审查时额外标出两稿中不同的小标题和范围断言，附原文与行号。索引只用于定位，保留两稿全文。审查员先写证据，末行提交唯一决定。已明确纠正的试探可以保留，能举出反例且没有撤回的断言应退给作者。
- 部分审查意见既指出事实冲突，又以措辞或末答正确为由放行。程序依据中英文表述识别这类疑点，将该决定标为 `provisional`，请原审查员对照原稿澄清一次，计入总次数。再次冲突则以 `review_conflict` 保留两稿和反馈。措辞匹配可能有遗漏或误报，不能替代完整的数学验证。
- 数学解稿在送审前还会检查单行美元符号公式内的悬空乘号。原文片段与位置随反馈退回对应作者，保留原始收据。它只适用于完整运算式，讲解运算符本身的示例可能被误标。

#### 1.12 至 1.18.1 的单路教师审查

1.12 加入原题与解稿并列核查。审查员同时读原题、当前解稿和验算记录。修稿时再附上轮稿件和分歧。程序将短符号串按位置展开，方便发现漏字、换序。审查员从第一处实质分歧给出反馈，指出哪些思路仍可用。教师据此继续推导，交付可独立阅读的完整解答。1.13 起，历次验算按调用序号和角色随本题修稿传递。

放行时查看 `reviews[].evidence` 中的题面、稿中、末答三处引文。程序只确认引文存在于相应原文，无法据此证明数学等价性或保证摘录就是最终结论。只有放行指令、没有有效证据的回复记为 `invalid_review`。退回后仍须留出一次修稿和一次复审。

1.14 要求修稿末答沿用已定义的事件代号，复审时单独检查条件有无变化。若整条公式引文定位失败，程序会兼容行内和块级美元符号、命令的双重转义及公式末尾的英文句号。仍须匹配完整算式，核查记录只保存原稿中的实际引文，原始审查回复另存。

1.14.1 还可定位带原文前后缀的单个公式。数字分子带括号时，单个数字分母的花括号可以省略，例如 `\tfrac{62}9` 与 `\tfrac{62}{9}`。多位分母、符号和周围文字不得改写。已归档的 1.14 审查决定保持原样。

1.15 让单路教师在首稿、每次返稿和工具异常收尾时都保留传入的完整教学对话。返稿还保留本题历次解稿和对应的审查意见，最近一次反馈携带累计验算记录和题面索引。审查员不接收旧题对话，教师不接收审查员的私有推理。恢复旧批次沿用冻结协议，1.12 至 1.14.1 的返稿仍不带旧题对话。

1.16 开始，单路审查员看到带行号的本题和本稿。审查员选择 `Q` 开头的题面行和 `D` 开头的推导、答案行，程序从原文取回内容，免去重抄公式。原始解稿和教学对话不加行号。1.17 也接受末尾带完整条件、推导、答案标签的括号式编号。空行、越界行、跨来源编号都不能当作证据。不要用旧稿行号解释新稿。

查看 `reviews[].delivery_issues` 可了解明显的中英文错配、无教师成功收据的工具声明、可复算的数值矛盾等问题。审查员自己的工具记录不替教师作证。若审查员建议通过而程序有明确反证，实际决定为 `REVISE_TEACHER`，另存 `model_decision` 和 `model_feedback`。返稿后重新核对当前正文，沿用同一题的请求上限。

1.17 还核对连写不等式中的数值等式，提示缺失右侧的关系式。对换思路前可能遗留的等式，`verify_transitions` 将原句带入同一次审查，请审查员用定义和实例验证。这里只能定位部分转折写法，不能证明任意符号推导正确。已有工具收据也不保证实际验算范围覆盖全部结论。

1.18 接受审查末尾标明三项来源的连续行号区间，按原文取回整个区间，拒绝倒序、越界或来源错位的引用。若教师声称与列举结果一致，但该工具结果只出现于验算式，审查员也明确指出列表中没有该值，程序会退修。普通解答还会检查是否夹带修稿旁白。原题要求讨论旧稿时允许保留相关说明。仍在每题原上限内处理，不新增独立审查轮。

1.18.1 统一处理末尾三项编号中的“条件”和“本题条件”等标签及括号写法。只规范定位标签，三处引文都从对应的题面或当前稿件提取。审查意见里散落的编号不能替代缺失的证据。

启用可选计算笔记本的旧批次中，首稿仍使用数值计算器。审查和教师续推可以使用笔记本。审查员可集中调用一轮工具。续推时，若首轮计算有误且剩余请求能覆盖收尾和复审，教师还可更正一次计算。是否继续由模型决定。计算过程和工具错误都保留，复审可以区分不同角色和轮次。

## 披露式推理与指导作答

独立的 `GenerateGuidedAnswer` 以当前保留稿、学生已确认的发现和已经披露的线索为快照生成续写。使用 `python -m lib.guided_answers --help` 查看导入、运行和离线导出入口。原生日志和撤回稿保存在各题档案中。需要解题说明的题在答案键匹配且说明通过审核时进入 `accepted.jsonl`。只有原推理的来源可补写正式答复，保存在 `unverified.jsonl`。回归见 `tests/test_guided_answers.py`。

从 3.4 起，程序可从单行加粗的结论标题提取数值，也能核对英文计数题结尾重述的数量和唯一 `\boxed{…}` 值。重述的数量须与原题一致。题目范围、条件或备选值不明确时保留未判，解题说明继续交由指导员核查。已有运行按清单中的协议版本恢复。

从 3.5 起，学生可见正文因输出上限截断时，整题仍进入隔离。题目预先登记的 `finite_set` 规则可以核对正文中完整、肯定的变量取值集合，原文跨度、规则来源和轮次保存在该次尝试的 `program_confirmed` 中。再次写出同一结论时会关联最早确认的段落。其他小计和整段推导保存在原始回执中，截断不会触发新调用。

从 3.6 起，可仅凭终答交付的有键题可在题源标记 `answer_requirement: "final_only"`。学生在独立首轮直接作答。程序核对完整回复，匹配后按 `training_route: "nonthinking_direct"` 保存原文，调用在此结束。有解答过程的正文或未命中的答案进入指导流程。经指导员核实的完整解答标为 `reviewed_solution`。`summary.json` 的 `accepted_by_route` 统计通过案例。4.9.1 将独立解题、修正和教师示范的监督目标另存为 `training-targets.jsonl`；旧协议的 `accepted.jsonl` 格式保留。

3.7 中，有键首稿带实际解题过程且通过审核时，`unaided_reasoning` 路线保留终答标签前的原文推导。实际收到过提示的题走 `guided_reasoning`，程序按时间编排学生每次作答、已发布提示以及此前交付失败的答案。两条路线均由原学生模型从思考结束位置续写正式回答。训练消息的 `reasoning_content` 保存已检查的推导或完整公开轨迹，`content` 保存新答案。新答的答案键须再次匹配。新答有误且尚有轮次时，学生携带自己的旧结论、交付原文及核对提示重新求解。个别正式请求的原稿和结束状态保存在每题归档中。可选的 `task_system` 保留原任务的系统约束。

若首次正式终答错误恰好落在普通学生轮次上限，`finalization` 会记录一次专用修正轮 `granted_correction_round`，其余失败按原预算结束。中文计数题的自然终句也可核对，须明确复述原题所问的对象、给出一个数值且量词或单位相合。

3.8 在学生收到提示前单独审核这条披露。3.9 先由教师根据已发布内容续写一段承接说明和一个小提示，再交给独立的披露审查请求。审查要指出题面或已成立学生发现中的逐字依据，并在已有披露时引证上一段实际发布的文字。未通过的提示最多改写、复核一次，两稿与各自凭据保存在 `attempts[].disclosure_work`。题源提示可作为私有参考；用尽后仍可依据当前进度给出新提示。采用持续指导时，缺少新依据或持续无已核实进展的题保存在 `awaiting_guidance`，适合补充证据后继续。教师长期经验写入 `experience.disclosure_teacher`，仅由教师写稿角色使用。

- 对外使用 [api.py](api.py) 中的 `WorkflowRunApplication`。
- [application](application/README.md) 决定执行顺序；[domain](domain/README.md) 决定依赖和状态含义。
- [infrastructure](infrastructure/README.md) 承担持久化、锁和阶段操作。
- 装配入口是 `lib/bootstrap/workflows.py`、`workflow_execution.py`、`dialogue_generation.py`、`production_execution.py`、`node_generation.py` 和 `workflow_requests.py`。

维护执行顺序从 `ExecuteWorkflowRun`、`GenerateDatasetBatch`、`GenerateMultiturnDialogue`、`ExecuteProductionRounds` 和 `GenerateProductionBatch` 开始。SFT、CoT 和推理修剪分别由 `GenerateSft`、`GenerateDirectedSft`、`GenerateCot`、`TrimReasoning` 处理；`GeneratePreferencePair` 负责版本化偏好构造；`RequestNodeModel` 管理一次节点请求与检查点。评分修复用例属于 review 域；供应商请求重试属于 models 域。CPT、部分旧版偏好路径及资料缓存仍有旧实现，不能把已有拆分理解为整个引擎已经迁移。

查找“要调用哪个服务”时，从 [组合根导航](../../bootstrap/README.md) 按业务操作定位。`api.py` 还公开来源辅助生成、配置的推理检查及经验版本用例；它们不是页面启动时自动执行的后台任务。

验证：`tests/test_workflow_execution_application.py`、`tests/test_workflow.py`、`tests/test_workflow_production.py`、`tests/test_workflow_reasoning_route.py`。

节点与请求验证：`tests/test_generation_node_use_cases.py`、`tests/test_node_request_application.py`，以及 SFT、CoT、提示词角色、原生推理和恢复回归。

`api.py` 同时公开 `ImportConversations`：先预览经过外部适配器还原的会话，再确认选入持久资料缓存。手动会话库目前只接 DSH；供应商格式解析属于独立插件，不能进入核心用例。验证见 `tests/test_conversation_import.py` 和 `tests/test_dsh_import_ingestion.py`。
