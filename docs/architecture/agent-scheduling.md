# Agent 生产调度

![自动评审、原会话追问、作者返修与交付收据的关系](agent-scheduling.svg)

[放大查看调度图](agent-scheduling.svg) · [各角色提示词与维护入口](agent-features.md) · [多轮问答工作流](../../lib/contexts/workflows/README.md)

后续规划见[多模型接力返修](multi-model-repair.md)。算力充足后，将对比原作者追加核查和其他模型接手的实际收益。

## 普通文档问答怎样从原文走到入库

新建普通文档任务，启用指导员、原生联合回答、内置引导修订时，纯文本问答默认使用集中评审。在「自动工作流 → 评分与修正」中可以切换到独立盲读复核。现有任务按原配方恢复。

```mermaid
flowchart TD
    source["可复用原文与索引"] --> select["指导员在局部窗口内批量选片、选行"]
    select --> bind["程序按行号取回原文，保存出处"]
    bind --> question["本轮用户发言"]
    question --> scope{"训练目标"}
    scope -->|阅读| excerpt["仅用用户可见的节选"]
    scope -->|知识应用| retrieve["保留选片，按问题从同一文档补检片外证据"]
    source --> retrieve
    excerpt --> author["作者生成推理与答案"]
    retrieve --> author
    question --> memory["按本轮问题检索经验证的方法"]
    memory -->|相关才注入| author
    author -->|还有追问| question
    author -->|对话完成| lead["一次核对整段问答、推理与证据"]
    lead -->|通过| accept["按等级入库"]
    lead -->|勘误有原文依据且允许修订| fix["按轮合并勘误，原作者按句子编号局部修改"]
    lead -->|依据不完整或不能修订| hold["隔离，保留断点与分歧"]
    fix -->|有效修改| revised["修订后未复审 · 可导出，不计通过"]
    fix -->|失败或没有实质修改| hold
    accept -->|非 B 级且有可迁移经验| memory
```

**选片限定出题焦点。** 知识题的作者同时拿到原选片与按当前问题找到的补充段落。选片中的引文不会占满补充名额。阅读题仍只用用户可见的内容。追问重新检索，补充原文和经验都留在生成端。

**经验传递方法。** 新任务启动时挂接工作区已签收的可用经验，同批后续题也可使用已经确认的方法。每轮在作者作答前自动检索，不需要模型先发起工具调用。没有相关经验时不注入。评语、经验和检索分数不写入训练对话。

**定位一条错稿。** 从 `guided_review.attempts` 找到对应版本，核对 `answer_lookup` 中的原文、`author_experience` 中的命中与 `author_experience_lookup` 中的查询信息。选择独立盲读后，还可以查看 `independent_basis` 和交付核查的 `checks`。详见[文档交付与返修](../../lib/contexts/review/README.md)和[经验检索](../../lib/contexts/workflows/README.md)。

## 用 /goal 发起长期目标

在工作流的补充生成要求中，用 `/goal ` 或 `goal/ ` 开头，后面写希望得到的成果。也可从命令行使用。输入文件替换为自己的业务资料。

```sh
python -m lib.cli workflow --targets sft --input rules.txt --brief "/goal 让学生只看题面就能独立核算费用，保留容易混淆的边界条件"
```

这是本项目解析的任务要求。它复用已配置的生成和审核模型，不额外启动驻留服务。若要跨批次运行，沿用批量生产的各类目标、停止条件和恢复入口。明确给出目标会启用原生回答和引导式自动评审，可能产生模型费用。省略审核配置时最多返修两次，可在创建时改用自己的上限。手工审核、关闭指导员、指定独立生成推理或旧稿返工与该模式冲突时，保留原选择并提示冲突。移除前缀即可按原配置新建普通任务。

```mermaid
flowchart LR
    G[目标与已提交进度] --> P[指导员选择任务和可见条件]
    P --> W[原生作者生成或追问]
    W --> L{领导读取完整稿}
    L -->|release| E[核验收据并按格式导出]
    L -->|check| C[独立核对可见答案]
    C -->|通过| E
    C -->|明确缺陷| R[原作者定点返修]
    L -->|repair| R
    R --> L
    L -->|hold| H[暂存未解决项]
    E --> B[提交批次并更新经验信号]
    H --> B
    B -->|仍有目标和可用材料| G
```

领导的决策借用已有的完整稿评审调用。主审可选择直接交付、独立复核、定点返修或暂存。直接交付仍要逐轮提供可定位的证据并通过原评分门槛。主审判断完整、仅引用不合法时，工具通道可沿原会话补交一次引用，评分和核查内容保持原样。返修只改有依据的助手轮，下一次决定绑定新稿。无稿、预算轮次耗尽、修改没有进展或证据无法定位时保留未解决记录。导出数量只代表系统准入，仍应抽查用户是否真的具备解题条件以及例外说明是否成立。

精简规划适用于默认的带行号文档，支持知识问答和阅读问答。指导员可直接出题、圈定需要公开的情景条件、要求澄清或安排分情况作答。自适应规划可沿用材料耗尽或没有新情景的跳过理由。单个多轮任务允许把有共同材料的多份问题计划作为后续意图，追问仍读取真实对话。手工出题、独立问题角色、长期知识会话和自定义模板保留自己的规划协议，目标进度供调度参考。

在 `production_lead.goal` 查看目标、各格式剩余量、动作次数和近期处置。未设置数量目标时剩余量为空。恢复时只从已提交的批次收据重建。评审中提出的经验沿用原有保存和采用机制，只有经返修再通过的改进才可能给下一组作者试用。原题事实、没有证实的猜测和模型提议都不会自动成为全局规则。任务冻结时启用的多轮示范与自定义经验继续生效。没有运行中的模型权重更新。

## 在返修中保留正确成果

新建 `/goal` 任务时，程序把 [preserve-correct-work](../../lib/prompts/preserve-correct-work/SKILL.md) 与同目录的六轮带教对话冻结在配方里。首稿只向领导说明可用的返修方式。原作者收到局部编辑委托、领导复核这份返稿时，才在各自会话中加载技能。系统不会把这段练习当作用户要求写入训练消息。

领导根据整题决定修改范围。比如验算符号错了，分摊金额仍成立，在 `repair` 的 `defect` 中定位一处可独立替换的原文，用 `retain` 指出一处可以原样保留的成果。若基础假设变化牵连全篇，留空 `retain`，走原有重答路径。已冻结的旧任务沿用原协议。

原作者读取自己的请求前缀和当前稿，由 `replace_passage` 提交替换文字或暂存原因。作者用的 Chat 模型需要支持工具调用。原始会话无法核验、原文不唯一、修改覆盖整段通道或改坏保留项时，记录问题并暂存。多轮任务复用对应轮次当时的请求，不能从后来的对话倒填答案。

领导在 `prior_revisions` 看到原决策、实际改动和当前稿。新稿仍需通过原有质量与交付检查。若局部返稿的放行工具携带额外说明，可在原会话确认一次，确认不能修改评分、证据或原判。返修过程保存在 `guided_review.attempts`，其中 `revision.passage_edit` 记录原文、替换文字、字段和摘要。只有已经提交的历次决定和实际处置会进入后续对话。自动放行仍需独立抽查，不能直接当成长期有效经验。

## 在同一个目标里连续带教

需要领导逐题学习时，创建一个 `/goal` 任务，把新题放在同一个任务中。通过 Python 的 `create_run` 传入 `goal_coaching`。控制台输入目标本身不会自动读取旧任务。调用者先选出有证据的旧误判，整理当时的原稿、决定和纠错依据，让领导逐轮回应，然后传入这些已完成的对话。

```python
goal_coaching = {
    "turns": [
        {"source": record_sha256, "feedback": case_and_correction, "reflection": lead_reply}
    ],
    "author_input": "question_only",
}
```

每轮 `source` 是调用者记录的唯一小写 SHA-256 摘要，用于追踪来源，调用者负责核对原件。创建时冻结带教对话。领导按用户反馈与自身回应的顺序读取它们。提供带教轮次后，同一批的主审也依次决策，前一题的有效决定进入后一题的对话。指导员和作者仍可批量工作。若希望上一题结束后才规划、生成下一题，将 `production.round_size` 和 `qa_director.batch_size` 都设为 1。

作者默认沿用已有生成配置，可以用 `author_note` 单独传递经过核对的通用提醒。上例选择仅给作者题面，与 `author_note` 互斥。仅在默认模板、知识应用、单条用户消息和原文完全相同，且无额外引导、历史或返修要求时使用。阅读、追问、定制指令等仍按原协议发送。带教对话和上题评语留在领导端。

检查 `production_lead.goal.conversation` 中的 `taught`（带教轮数）、`seen`（有可重放对话的题数）、`retained`（当前保留题数）和 `recent_failures`（最近的异常处置）。新任务的 `tool_history=1` 也会记住有完整工具往来的未决分歧，不计为通过。旧任务的 `seen` 只计有效决定。历史按整题滚动保留，最多 256 KiB，实际发包还取决于上下文余量。断点恢复从已提交收据重建。历史决定可能有错，不能用作标准答案。

工具模式会依次保留当时的用户请求、领导助手的工具调用、原生推理和对应工具回执。同题返修的回执包含实际改动，跨题时还会记录最终处置。作者和独立核验者保持各自角色，领导看到他们提交的结果。若不同响应重用了同一个调用 ID，仅在发送历史时给冲突的调用和结果配上同一别名，存档仍使用原 ID。旧版只有普通文本的收据不补造工具调用。

### 从已提交的任务提炼下一批的领导经验

在 Python 中调用 `lib.contexts.workflows.api.propose_lead_coaching`。先核验轮次收据和文件摘要，再按提交顺序流式传入 `(target, record)`，包含未入库的记录。传入的进度必须是同一次已提交的快照。调用方提供 `reflect(messages)`，通过已有模型接入返回领导的文字答复，并负责保存请求收据。仅在明确发起提炼时调用一次。

```python
snapshot = state["production_lead"]["goal"]["conversation"]
trial = propose_lead_coaching(recipe, committed_rows, snapshot, reflect)
# 仅为下一次对照创建新任务，保留原任务和原作者输入方式
goal_coaching = {"turns": [trial["turn"]], "author_input": "question_only"}
```

按快照重建后若顺序、已保留内容或数量不符，提炼会在请求前停止。长任务只携带工作记忆中仍保留的整题和起始带教。结果标记为 `trial`，记录父版和来源摘要。保留原收据方便核对提案是否符合事实。试用时只把该轮经验传给新任务的领导，首稿作者收不到这段经验。评估收益时应固定首稿、推导和题面，用独立标准核对修改前后，另计误放行、误拒和新增错误。

在仅给题面的模式下，返修时作者会收到一条临时系统消息，包含该稿经过定位的修改依据。真实用户问题保持原样。领导提交完整返修工具请求时若另附说明，支持该协议的新任务可在原对话确认一次。确认只能执行原申请，不能改评分、改引文或批准入库。拒绝或无效确认仍然隔离。新稿需重新核查。

### 在论文阅读和知识问答之间分配任务

导入文档后，在补充生成要求里写 `/goal 为读者设计能检验方法适用条件的问答`。选择原生推理的 SFT 或多轮节点，启用对话指导员和自动引导评审。只做阅读时选择 `document_reading`，只做知识应用时选择 `knowledge_application`。混合模式沿用任务中的阅读概率。自定义指导员模板仍用原协议。无需开启 Python 验算。

* 阅读题由程序按行号取出选段并提供给读者。知识应用题的教师可以使用背景，读者只看到问题。指导员按这次分给它的候选数出题，总目标仍由调度器维护。
* 领导在同一任务中按顺序审读可评审的稿件。上一题的判断、工具回执和修改会进入后面的评审对话。模型可能认可原稿、追查依据或发起返修。作者只收到本题的材料和适用的写作提示。需要让上一题影响下一题的首稿时，将每轮数量设为 1。
* 在 `state.production_lead.goal.source_progress` 分路线查看审读、放行和有过返修的样本数。未出稿、未送审或已隔离的条目仍要算进端到端可用率的分母。放行数还需对照原文核验，尤其留意后文的例外能否推翻前面的概括。

跨任务迁移需要明确选择。使用上节的已验证记录和模型调用函数，按需传入交付后发现的异议。先保存复盘原文，再选择可复用的连续片段，例如识别全称断言与例外冲突的方法。不要选原题事实、用户身份或旧答案。

```python
from lib.contexts.workflows.api import propose_lead_coaching, source_goal_coaching

trial = propose_lead_coaching(recipe, committed_rows, snapshot, reflect,
                              audit_feedback=inspection_note)
# selected_text 是从 trial["turn"]["reflection"] 中选定的原话。
coaching = source_goal_coaching(recipe, trial, selected_text)
# 新建同路线任务时传 goal_coaching=coaching。
```

领导的复盘和作者经验分开使用。要试用已核对的 ReasoningBank 条目，可在 `source_goal_coaching` 传 `author_note`。它只供新任务作者使用。之前的领导对话示范会保留，旧作者提示不会自动继承。路线不匹配时请改选同路线的候选经验。原任务、已发布的经验库和已有训练数据保持不变。

## 谁能改变一次生产

图中蓝色节点由程序控制，绿色节点可能调用模型。同一个模型可以扮演多个角色。批次负责人 `LeadProduction` 维护本轮进度、安排顺序、选择要交给后续作者的核查方向。模型判断由受调度的角色完成。没有额外常驻的大模型在阅读所有工作区、所有题目的原文。

| 环节 | 本次可以看见的信息 | 能做的决定 | 代码入口 |
| --- | --- | --- | --- |
| 执行与恢复 | 已冻结的配方、来源、状态和收据 | 进入普通批次、批量生产或指定父稿的返工任务 | [ExecuteWorkflowRun](../../lib/contexts/workflows/application/execute_run.py) 和 [会话校验](../../lib/contexts/workflows/infrastructure/execution_runtime.py) |
| 指导员与作者 | 限定材料、任务约束、问答类型、当前对话和可选经验 | 规划问题、生成单轮或多轮回答。指导员分组去重后把候选交给调度 | [普通批次](../../lib/contexts/workflows/application/generate_batch.py)、[指导员](../../lib/infrastructure/workflow_qa_director.py)、[多轮生成](../../lib/contexts/workflows/application/generate_dialogue.py) |
| 批内调度 | 当前目标、分组统计、算式疑点、可试用的核查方向 | 先处理有疑点的候选，保持写回顺序。正文还会变化时延后处理 | [LeadProduction](../../lib/contexts/workflows/application/production_lead.py)、[提前审核条件](../../lib/contexts/workflows/domain/production_lead.py) |
| 完整稿评审 | 每轮用户发言、原生推理、正式回答、允许的证据和调度信息 | 提交判断、分数与可定位的证据。审查员可以撤回或保留自己的质疑 | [审核路由](../../lib/contexts/review/application/review_candidate.py)、[请求组装](../../lib/contexts/review/infrastructure/advisory_review.py) |
| 独立末答检查 | 可见对话、允许的证据。无首评结论、原生推理或返工指令 | 逐轮核对正式答案，指出与原要求不一致的具体位置 | [末答合同](../../lib/contexts/review/domain/answer_delivery.py) |
| 作者返修 | 原问题、许可资料、经过定位的修改点与需保留的内容 | 修改指定轮次，交回完整稿复查。不能代替评审给自己放行 | [逐稿引导](../../lib/contexts/review/application/review_guided_answer.py)、[证据绑定](../../lib/contexts/review/domain/guided_review.py) |
| 交付 | 候选、任务、评审配置、评审与导出收据 | 重验正文和收据，隔离未达标记录，按训练格式导出 | [集合审核](../../lib/contexts/review/application/review_collections.py)、[批量提交](../../lib/contexts/workflows/infrastructure/production_adapter.py) |

## 遇到分歧时保留什么

新建目标启用 `verify_decision` 后，放行意向与实际评分冲突或提交缺少有效动作时，原领导会收到尚未执行的原因，可以维持、改判、委托返修或暂存。纯文本回复没有调用 ID，沿用原助手正文和系统反馈。只缺引文时，在原对话用 `complete_review_evidence` 补定位。返修依据找不到时可选原用户句，不能把作者的推测当作用户条件。补证保留已有评分、核查说明和决定，找不到依据仍不执行。无需让独立核验者代替领导解释旧评语。

作者可把修改范围扩到包含原选区的相邻连续文字。程序按原稿重放替换、保留受保护段并核对前后摘要。改动发生在哪个字段，以 `passage_edit.field` 为准。另一字段可能仍有问题，放行不代表错误已全部修正。

**同稿追问。** 新建自动评审任务的 `workflow-production-lead/2` 在 SFT 或多轮稿件被判缺乏依据时查找具体冲突。触发需要未通过且来源不成立、评语否认依据，并在本次已发送的证据中找到至少两个相符的数量或可定位引文。仅有计算告警、低分或含糊质疑不会触发。误放、承认事实却误解适用条件等情况也可能绕过此检测。详见[触发条件](../../lib/contexts/review/domain/review_dialogue.py)。

**工具往来。** [同稿追问](../../lib/contexts/review/application/review_dialogue.py)保留原评审的材料和首评，严格工具路径追加助手工具调用和对应该调用的回执。普通 JSON 路径追加结构化首评和系统追问。只允许一次同稿澄清。澄清提交仅缺评分或保留引文时，[工具适配器](../../lib/contexts/review/infrastructure/review_evolution_request.py)可在同会话补交一次缺项，不能改写已交字段。首评、独立末答检查和任意工具错误并不自动享有这种补交。

**作者返修。** 只有能够定位的实质问题才可能进入作者返修。评语和调度提示不能冒充用户发言。重复提示、没有依据、提交无效或轮次耗尽会停止相应分支。新稿仍须通过原来的检查。独立末答检查开启时，完整稿通过只代表可以进入下一项检查。

**批次间学习。** 返修后复评通过、能定位改进依据且满足试用条件时，才把通用核查方向带到下一组。批量生产由 [ExecuteProductionRounds](../../lib/contexts/workflows/application/execute_production.py) 先提交收据再推进，恢复时从已确认的收据重建。长期经验另走 [ReasoningBank](google-reasoning-bank-integration.md) 的提炼和版本选择。一次改判不会直接更新模型权重或重写运行中的任务。

## 哪些路线另行处理

- **数学教师**使用 [RunTeacherElection](../../lib/contexts/workflows/application/teacher_election.py) 和[评语核对](../../lib/contexts/workflows/application/tutor_evidence.py)。新证据批次按剩余调用额度在原评审会话核对复算冲突等问题。需要独立阅读时不带入双方的结论。盲稿可以补充核查，不能被评审擅改。[批次监督](tutor-batch-supervision.md)另有只读调查入口。
- **原生 CoT、偏好对和其他数据**有各自的复用与准入条件。相同正文的原生 CoT 可以复用 SFT 评审，独立生成或修剪会改变正文时须等正文确定。DPO、ORPO 和 RLAIF 可以共享同一对候选的匿名比较。CPT、[Agent 轨迹](agent-trajectory-evolution-2026-11-03.md)和[学术视觉转写](../academic-transcription.md)不能用一条 SFT 首评替代各自的检查。
- **开关与历史任务**决定真实路径。人工审核、未开启自动评审、单次建议、旧版冻结配方以及显式返工都可能与主图不同。角色可共用后端，节点请求由[模型适配器](../../lib/bootstrap/workflow_requests.py)和[工具适配器](../../lib/bootstrap/review_evolution.py)进入相应通道。排查采样与调用成本要看实际请求和回执。

## 从一条样本追到最终结果

1. 在任务配方确认 `production_lead`、`guided_review`、`review_repair` 与 `paired_answers`。对照 `events.jsonl` 中的 `production_window_reviewed` 及模型起止事件。
2. 看记录里的 `guided_review.attempts`。每项是一稿，`observation` 是完整稿评审，`delivery` 是独立末答检查。两者的错误应分别定位。
3. 找 `observation.response_details.review_dialogue` 核实原判断、定位和追问结果。缺字段补交见 `field_completion`。首评存在不意味着一定发生追问。
4. 将 `guided_review.stop`、`review_repair`、最终 `status` 与导出文件逐项对齐。协议失败、语义拒绝、证据不足、未评估和合格交付分开统计。含推理与直答两个训练视图按同一段对话计数。
5. 对比实验先固定题目、证据、作者和首评，再核对请求是否真正分叉。未触发追问的题保留在全批分母里，但不能用来证明上下文保留纠正了误判。
