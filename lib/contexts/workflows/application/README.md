# 工作流用例

`preview_document_edit.py` 在同一原作者会话中处理文档返修的提案、工具反馈和确认。单轮和多轮都由 `optimize_native_sft.py` 接入，模型请求沿用原节点的检查点，单个评审结论可供多轮使用。前轮确认后的答案改动只供后轮核对，不向前轮透露后续问题。

工作台从 `runs.py` 的 `conversation` 读取工作记录，通过 `discussion`、`advise` 查看与追加任务讨论。
`observe_operation` 在命令执行前后记录状态，`activity` 供监管端与工作监看读取。操作状态与候选的审核结论、训练数据的入库状态分别维护。
阵列传入 `overview=True` 读取稿件中的有序问答和评审。默认模式仍按时间展示工作过程。
`production_lead.py` 负责绑定本轮适用留言与评审回复。消息不会作为新一轮样本用户输入。

### 知识问答的作者上下文

`GenerateNativeCot` 每轮通过 `answer_evidence` 端口按用户问题检索。版本 2 只在本次作者请求中把补充原文接到选段之后。`provided_source_context` 仍绑定原先的选段，`native_generation.answer_lookup` 记录检索词摘要、使用的历史轮数、命中数及作者实际收到的资料摘要。多轮回执按轮保存在 `turn_reviews`，训练对话不追加资料或检索元数据。

新任务启用 `answer_sentence_context=1` 时，先确定命中的段落，再用剩余字符额度补到同一清洗片段内的句末。原始命中、顺序和总额度都保留，不能穿过已选行或另一段命中。知识问答评审只复用作者当轮确实收到且摘要一致的检索段。阅读题、限定节选的轮次继续按用户可见范围核查。

### 自动返修的边界

新建原生 SFT 或多轮任务，开启自动评审并设置至少一轮指导返修后，`native_surface_repair_version=1` 会在语义评审前处理原本因来源旁白、内部指令复述而隔离的完整草稿。它复用原作者会话，只开放能定位的句子。首次补丁已修复部分问题、仍有独立问题时，可再针对剩余句子补一次。新稿须重新经过原有检查和正式评审，后续内容返修仍遵守任务的轮次设置。

检查 `native_generation.surface_repair` 的 `targets`、`patch` 和可选的 `followup` 可核对具体变化。成功时 `original` 保存原稿，任一步无法定位、越界、工具不可用或复查仍有问题，保留未改原稿及隔离原因。没有原作者会话、推理不完整、来源无效等情况不自动改写。已归档批次不自动覆盖，重放时应从原任务检查点读取。

### 按片段定稿

分级评审可给单处修订附上替换正文。已有作者会话、可定位的原句和保留范围通过核对后，`OptimizeNativeSft` 复用局部替换写入草案，收据标明 `editor=lead`。回到同一评审对话核对整稿后才能决定是否入库。多处联动或未给替换文字时仍交给作者。回放用 `tests/test_reading_restore.py` 验证。

在创建新 `/goal +cite` 任务的进程中设置 `DATAFORGE_READING_WRITER=adaptive`。只影响文档阅读题，允许同时试用下节的异题示例。清除变量或设回 `continue` 后，新任务恢复原流程。已冻结的任务沿用原配置。

`compose_reading` 在原作者会话中返回取证结果和草稿。推导用 R 编号，回答用 A 编号，同一引文不跨编号。作者调用 `finish_reading`，用空 `edits` 保留整稿，用 `replace` 修正选中片段，或用 `append` 在原句后接着写。一次提交可以同时改两处。未选中的文字由程序保留。所有编号都指向本轮同一份稿件。

第四版的起草指令、示例和工具都使用同一套局部编辑协议。作者先借用已成立的推导，必要时再补解释。改动实际生效后，程序把合并稿和修改位置作为工具回执发回原会话。作者再核对一次，可以接受，也可以直接纠正。原样交稿无需这次模型请求。核对意见不进入训练消息，作者确认也不表示评审通过。

在 `native_generation.reading_composition.turns` 查看试读说明 `reader_check`、修改列表和底稿摘要 `base_sha256`。编号失效、重复或内容为空时整批改动不写入。推导缺少引文时，已完成的文字可以暂存，下一次按回执里的编号补证。查看 `proposal` 和后续 `verify` 可以区分初改和自查。审查时只取草稿与送审正文的净变化 `draft_changes`。

阅读 SFT 的领导在首次审核时可选 `restore`，只恢复原来成立的片段。回退不要求作者重抄，占用已有修订轮次，仍须复审。若两版都不符合读者要求，沿用 `repair` 委托作者改稿。无改动、已返修、原稿摘要或片段位置不匹配时不提供回退。根据实际交付和抽查结果评估质量。

### 让作者试用改稿经验

下节生成的 `practice` 有两种不同用途。试评审时固定待审稿，变更评审经验。试作者时固定草稿和原评审，让作者在写定稿时看到另一篇里的局部改动。两项试验分开跑，候选默认不启用。

在原批次结束后，用新任务试验。沿用原批次的 `goal_coaching`，将完整的试用收据作为 `reading_author_trial` 传给 `create_run`。适用于纯文档阅读 SFT 的 `/goal +cite`。下例中的 `options` 是新任务原有的创建参数。

```python
if practice["status"] == "trial":
    parent = runtime.recipe["production_lead"]["goal"]["conversation"]
    trial_options = dict(options, goal_coaching=parent["coaching"], reading_author_trial=practice)
    trial_id = create_run(output, **trial_options)
```

创建时核对原经验、候选摘要和复盘中的实际改动。若提示 `invalid_reading_author_trial`，检查是否使用了原配置和有提议的收据。若提示 `reading_practice_changed`，回到原收据核对来源及选区，不要手改摘要。

作者取到原文后才会在工具回执的 `other_document_edit` 看到异题原句、待改用语和替换文字。原评语和诊断留在复盘记录里。引导由 `workflow_goal_author.READING_EDIT_TRANSFER_V1` 提供。查看 `native_generation.reading_composition.finish_example` 可区分已提供的 `shown` 和读者消息与学习输入完全相同的 `skipped_reused_input`。改写过的同题需要另行核对。出现前者只表示已向作者提供示例，不代表模型采用或交付合格。

对照时保留首次写稿请求和响应摘要、可见原文、问题及采样配置，比较作者交给领导前的两份成稿。分开记录工具提交失败、推导有误和答复有误。两份成稿内容可能不同，不能代入要求受审正文完全相同的 `screen_reading_practice`。继续沿用原交付检查，尤其注意举例、额外枚举与无依据的确定性断言。验证见 `tests/test_workflow_production_lead.py`。

### 用一处改动教领导判断阅读稿

`lead_coaching.py` 负责跨任务复盘与候选试用。`production_lead.py` 负责当前生产任务的调度。两者共享已核验的评审对话，试用不会替换当前任务的经验。

在完成一批纯文档阅读 SFT 后，宿主可显式调用现有领导的 `reading_practice`。等本批工作结束、收据写入后再调用，避免与运行中的阶段共用状态。示例假设 `runtime` 仍绑定原任务和可用的评审模型。

```python
from lib.contexts.workflows.api import screen_reading_practice

snapshot = runtime.state["production_lead"]["goal"]["conversation"]
practice = runtime.production_lead.reading_practice(snapshot)
report = screen_reading_practice(practice, control_rows, labels, review_trial)
```

1. 默认匿名复盘。若有具体版本的核读意见，可传下节的 `reading_findings`，在历史评审之后核实。复盘使用一次严格工具请求。相同请求恢复时使用原检查点。也可以向 `propose_reading_practice` 提供已经核验的流式记录和宿主的 `submit(messages, tools)`。保留完整返回值、原始请求和实际消耗。
2. `abstained` 表示没有提议。遇到 `unbound_reading_practice`，核对新练习的原句、选区是否唯一及修改后是否仍保留原文。复盘说明仅作审计。程序从题面、拟答、依据、待改句和替换文字构建新问答。可定位只证明改动可执行，语义仍要检验。
3. `control_rows` 按希望试用的顺序提供原配置的受审 SFT 记录，每份均来自一个独立的初始对话。`labels` 是独立核读首稿的决定，须覆盖合格与需返修两种情况。用包含推导的完整受审稿摘要作键。学习输入与试题有重合、基线未决或混入其他对话时，先核实记录。只有完全相同的用户消息能靠摘要识别。
4. 由宿主提供 `review_trial(digest, goal_coaching)`，按摘要取回相同原稿，在隔离任务创建时传入候选 `goal_coaching`，复用作者记录并重新评审。返回本次完整 SFT 行。不能把已带旧评审决定的行直接送审，否则会命中旧决定。保持原文、问题、模型和采样条件相同，单独核验各自的请求回执和产物。
5. 出现原来判对而现在判错、未决或独立确认的末稿退化时，停止后续派发。`stopped` 的 `remaining` 不计入通过或失败。全组比较时，改动过的末稿默认待核。可用 `final_labels` 和已保存的试用行离线重算。`evaluate_further` 只表示值得扩大验证。程序不写入默认配置，未启用试验的任务没有新增模型调用。

### 复用已评审的首轮

文档目标任务同时生成 SFT 和多轮对话时，`production_lead.goal.sft_followup_version=1` 启用首轮复用。按批内位置传递已审稿，`GenerateMultiturnDialogue` 在使用前核对评审收据、来源与问题合同。首稿被修正时使用实际交付的版本。首轮未获准入库时不续写。旧任务、独立多轮、人工增强、推理修剪和自定义出题模板沿用各自的生成路径。

用户模拟沿用 `workflow.reading_user`，交换可见对话的说话视角，生成的发言以 `user` 写回。首答摘要参与多轮检查点标识，用户发言和调用回执保存在 `sft_followup`，不写入训练正文。整段仍按多轮任务评审，不能继承首答评级。对应回归见 `tests/test_workflow_production_lead.py`。

### 从手动校订中学习

同一批的 SFT 和多轮可以同时留档。组训练集时，如果多轮已合格且开头与单轮完全相同，可按 `sft_followup.opening_id` 和实际消息确认重复，只取整段对话。自然结束、未续成或多轮未获准入库时，仍可用已合格的单轮。独立单轮和改过首答的分支需另行判断。

对已交付的文档或知识问答，使用 `lib.contexts.workflows.api` 导出的复盘用例。输入是带原始评审收据的有序记录、该任务的 `production_lead.goal.conversation` 状态快照，以及校订后的完整可见对话。校订对话只含交替的 `user` 和 `assistant` 正文，用户原话保持不变。程序按全部用户轮匹配唯一稿件并验证收据，无法确定对应版本时在调用模型前停止。

~~~python
trial = propose_lead_coaching(
    recipe, committed_rows, snapshot, reflect=reviewer_chat,
    audit_feedback=editor_comment, corrected_messages=edited_record["messages"],
    reflect_author=author_chat,
)
~~~

两个回调各接收自己的消息列表并返回正文。审查员在原有评审和工具记录后看到校订意见。可选的作者复盘只接收原对话正文、编辑意见和校订答复，保存在 `trial["author_reflection"]`。不要把旧推理配给新答案。回调沿用调用方的模型、检查点和用量记录。给出修改意见不会自动启动复盘。

从 `trial["turn"]["reflection"]` 中选一段可复用的审查经验，再为作者挑选适合的提示。两者分开保管。确认采用校订示范后，再为同一学习目标的新任务生成配方。

~~~python
lesson = source_goal_coaching(recipe, trial, reviewer_excerpt, author_note=author_guidance)
# 新建 /goal 任务时传入 goal_coaching=lesson 和 native_answer_examples=True。
~~~

每种问答保留一段当前校订示范。旧版留在父任务，示范只进入该类内置作者模板。启用原文引句时继续保留配对的编辑工具示例。当前题的用户模拟、独立初判和训练正文不继承示范。新题对照要分开记录首答、完整对话和已知错稿复查，不能把同一首答当成两道题。自动评级需与独立核对分列。回归见 `tests/test_workflow_production_lead.py`。

### 用已核实的阅读反馈复盘

从同一次生产的收据按顺序读取记录，传给 `propose_lead_coaching`。有抽查意见时可用 `reading_findings={受审稿摘要: 意见}` 指向某一版 SFT 推导和回答。没有独立意见、需要先屏蔽原判时可用 `blind_reading=True`。两种输入互斥。普通复盘仍支持批次级 `audit_feedback`。

受审稿摘要取该版本 `guided_review.attempts[i].observation.checkpoint.candidate_sha256`。复盘前核对受审内容和保留的对话。未命中、内容错配或无法唯一定位时停止，不调用模型。意见只跟在对应评审工具回执后，原始对话与评审决定不变。原意见由调用方和复盘输入一起归档，候选经验保留 `findings_sha256` 供核对。

候选经验用 `reading_inputs` 记录本次复盘中阅读稿的读者消息摘要。`source_goal_coaching` 合并前代的摘要，仅将挑选的摘录和回顾问题带给后续任务。核对可迁移性时向 `compare_reading_reviews` 传入这组摘要。旧记录若没有这项元数据，需从复盘原文补查。首稿与末稿标注方法见[工作流规则](../domain/README.md)。验证见 `tests/test_workflow_production_lead.py`。

`compose_reading` 可在同一作者的独立会话中定稿。V3 保留原读者消息，只带入实际取得证据的那次助手请求及配对工具响应，完整取证过程单独留存。`propose_lead_coaching` 支持按已提交的阅读记录匿名比较各稿，返回待验证的经验。

### 领导按需带教

带资料的 `/goal` 在创建时为阅读和知识应用分别冻结工作区最近的候选，每条路线最多六个来源。同一来源有更新时取最近一版，旧版仍可追溯。无候选时不请求模型。使用显式 `goal_coaching`、阅读试验或设置 `DATAFORGE_LEAD_LEARNING=0` 可以隔离自动读写，适合历史重放与对照。

问答指导员给出问题后，`LeadProduction.author_groups` 在并发写作前按批次和路线调用 `select_lessons`。领导依据用户问题决定采用哪些方法、能否合并、是否值得用一份校订对话教作者，也可以全部放弃。同一批问题和相同请求可以复用检查点。核查角度只进入主审历史，独立读题时看不到本次稿件。作者开启内置原生示范时可收到所选的公开问答。模拟用户和训练消息不接收带教上下文。

普通与生产批次交付后，从已验证的 SFT 和多轮记录提取领导明确提出的新建议，按路线去重，每批每路最多四条。没有建议就不新增。人工或另一模型完成校订时，调用 `lib.bootstrap.lead_learning.learn_from_delivery(runtime, reflect, corrected_messages=messages, audit_feedback=note)`。传入原运行和只含用户、助手正文的完整校订对话，`reflect` 接收带原始工具往来的复盘消息并返回领导意见。复盘经交付收据和原用户消息核对后自动登记，不用人工选句。低层纯函数 `propose_lead_coaching` 只产生提案。

选取、提案和合格交付分别记账。查看运行的 `lead-learning/` 和事件 `lead_lessons`、`lead_lesson_proposed`、`lead_learning_deferred`。工具不可用、放弃或选择无效均不采用。工作区的 `lead-lessons/` 保存候选和来源摘要，新建议仅供后续新任务判断，当前任务和已冻结的配方不热更新。这是上下文学习，模型权重保持不变。

### 让主编按题回忆阅读经验

需要复现特定的阅读逻辑检索试验时，可用 `source_goal_coaching(recipe, trial, excerpt, reading_logic=True)` 生成候选带教版本，再作为新批次的 `goal_coaching`。以 `logic_sources` 指向的回合只进入本版本的检索池，其余回合作为常驻带教。后续复盘继承检索池，追加的普通带教不会自动进入池中。

分级 `/goal +cite` 的主编在打开稿件前以本题的独立判断查询。使用本机 FastEmbed 与上游 ReasoningBank 的相似度检索，最多带回两条原句。主编仍可查本题原文、验算和保留已有推导。检索相似度不能用作录用分数。模型未就绪时检查 `logic_memory.status` 与本机向量模型缓存。对比时用同一批未学习过的原稿检查误收、误改与实际调用量，再决定是否采用这版经验。

### 按原文撰写阅读推导

新配方使用 V10 写作指令。V7 工具的两个字段保持不变。`reading_workshop` 以实际引用定位程序构建三组工具对话示范，默认作者在私有会话中演练草稿与定稿。示范不产生模型调用或训练消息。首轮笔记保留在作者调用中。`evidence_receipt=1` 让工具回传所选原句、短引文和能在选段外定位的原问题，标明下一次提交要交付独立成篇的推导和答复。缺少该开关的 V7 任务仍回传展开引文的完整草稿。新配方开启 `serial_drafts` 时，首轮若并列调用多次同一工具，只处理第一份草稿，后续调用各自收到拒收回执。可查 `turns[].premature_calls`。收到证据后必须另起一轮提交完整稿。若模型只写出普通助手正文，保留该轮原貌并用系统消息提示补交，不编造工具结果。普通回复和参数错误共用一次补交机会。连续两轮未完成草稿时停止。原文片段在 `turns[].excerpts` 中有独立起止位置。

新任务开启 `evidence_context=1`，工具按原文次序返回选句及相邻句，重叠处只给一次。短选段在 `draft_lookup_chars` 范围内时，未标引文的首轮笔记可先调阅读者原文，回执记为 `lookup=visible_passage`。明确标错的引文不走此路径。多处命中时回传原标记和能区分位置的候选片段，由作者选定。定稿仍须在推导正文中以 `<q>原话</q>` 标明唯一能回指原文的位置。引文可定位不代表推断成立。

阅读作者只在下一次同类起草时接收已修改且交付样本的核对方向。部分旧版草稿回执中 `draft_links` 给出各编号插入处附近的草稿文字。作者可据此调整引用与论证。已解决但没有实际修改的疑点不会激活专项引导。

`compose_reading.py` 只处理 `/goal +cite` 的 SFT 阅读首稿。作者一般提交两次工具调用，分别起草和扩写。两次共用一次参数纠错机会，工具回执和提交保持配对。无法定位、未提交或响应中断时保留审计，未完成的草稿不能交付。领导评审、返修和指导员另计调用。返修通过 `OptimizeNativeSft` 接续原作者的实际提交及当前稿。验证见 `tests/test_workflow_production_lead.py`。

### 文档与知识问答的局部编辑

需要比较主编是否被首稿带偏时，可选 `/goal +blind-edit 制作能解释实验依据的问答`。主编先看问题和获准使用的证据，写下独立判断，再在同一对话中打开原稿、本地检查和近期操作反馈。开稿计入原有六次上限。这个模式用于对照，可能增加用时，独立判断也可能出错。保留原评审和入库检查。

本模式下，局部修改找不到原句、命中多处或互相覆盖时，当前稿保持不变。主编可按回执序号用 `retry_source_edits` 只重交冲突部分，也可重新提交整组。回看全文和查证不清空暂存。应用、撤销或改交新组后，不能再用旧组。命中交付检查时会附上当前稿中的位置，便于直接核对。验证见 `tests/test_source_draft_editing.py`。

在文档资料任务中选择原生 SFT，在需求开头写 `/goal +edit 制作能解释实验依据的问答`。编辑使用评审节点的模型配置，需要支持工具调用。新建任务会冻结编辑提示词，每份首稿最多增加六次调用。只写 `/goal` 沿用原流程。复制任务会保留开关。

`LeadProduction.edit_source_draft` 调用 `EditSourceDraft`。一份稿件使用一段持续的编辑对话。阅读题只看用户看到的选段。知识题另附原任务范围内的教师证据，必要时可在同一份已认证材料内查证。当前题的外部纠错不进入编辑对话。单独对存档做对照可从工作流 API 调用 `EditSourceDraft`，显式传入 `version=2` 使用新版。旧任务及未指定版本的直接调用仍走首版协议。

新版主编可直接用 `submit` 提交一组修改送审，也可先用 `edit` 查看修改处和上下文，按需 `view` 回看全文或 `undo` 撤回最近一次成功改动。`accept` 原样送审，`hold` 暂存。上述操作共用首稿的调用次数。后续作者返稿不重复启动主编。使用 `+python` 或局部返修时，作者会话保留原始响应，另附当前工作稿。

一次模型回复可以并列发起多项 `lookup_source`，每个调用 ID 单独接收回执，相同查询在本稿内复用结果。并列请求中如果夹有修改或送审，主编先收到查证结果，再单独提交决定。工具操作数和模型请求数因此可能不同。引文定位失败时，回执列出未匹配或重复的片段序号，附可定位的邻文。程序不会用近似匹配改稿。

新任务冻结 `source_editor.local_observations=1`，仍使用第二版工具协议。主编收到真实会话轮次、引文归属提示和本机交付检查结果。编辑后复查当前两栏，闭卷归属检查只读。提交后仍命中交付问题且有剩余轮次时，在同一工具回执内返回问题，保留已应用修改和撤销点。检查结果只在本稿复用，正文变更即重新计算。首个操作的 `initial_check` 记录观察摘要、问题码和引文重合数。未命中不代表事实正确，主编决定送审也不代表已经入库。

在上述新任务中，`edit` 已落稿且本地未命中问题后，如果主编明确用空变更的 `submit` 确认同一版本，收据记为 `accept` 并标注 `submitted_current`。回看和查询不改变版本。首稿、撤销、无效编辑或仍有未解决项时，空变更不能替代有效补丁。后续审核照常执行。

新任务冻结 `source_editor.ordered_feedback=1`。当 SFT 已能提前评审时，`LeadProduction.author_groups` 保持批量规划，在同一批内让同类题的上一稿先完成主审。相邻的阅读题与知识题仍可一起写作。等待整组作者结束后再切换评审节点，避免并发请求使用错误的模型配置。旧任务及后续仍要修剪推理等无法提前评审的任务保留原来的并行调度。

推导和答案的局部改动一起生效。找不到唯一原文时整组退回，保留当前稿继续编辑。文字说明不代表已提交。启用后，旧知识编辑器在这个环节只复查，避免再发一次作者请求。`native_generation.source_edit` 保存原始回答、编辑记录和对话摘要。提交接受后仍要经过原有校验与评审，暂缓、无效提交或耗尽次数的稿件保留待处理。编辑记录不作为用户消息或训练目标。

`production_lead.source_goal_coaching` 从一次复盘选出可迁移的经验，保留同路线的带教历史。主编可见同类任务最近四份编辑的操作和评审结果摘要，不接收这些题的原文、答案或查证内容。没有独立末答核验的放行会标注为 `unknown`，不会据此认定改进有效。跨任务试用与作者提示的边界见[论文阅读和知识问答](../../../../docs/architecture/agent-scheduling.md#在论文阅读和知识问答之间分配任务)。

`production_lead.propose_lead_coaching` 按已核验的轮次重建领导对话，按需生成可供下一任务试用的经验。调用示例见[领导经验](../../../../docs/architecture/agent-scheduling.md#从已提交的任务提炼下一批的领导经验)。

`production_lead.py` 协调普通任务和批量任务的指导员候选、原评审及下一组作者。参见[跨节点生产调度](../README.md#跨节点生产调度)与 `tests/test_workflow_production_lead.py`。

### 送审前由教师写 Python 验算

安装 `requirements-tutor.txt` 并给生成节点选择支持工具调用的原生对话模型。在自动工作流需求中输入 `/goal +python 核对每份解答的推导和结论`。可将后半句换成自己的任务。批处理也能在创建任务前设 `DATAFORGE_GOAL_PYTHON=1`，使新建的 `/goal` 任务都启用验算。开关和提示词随配方保存，续跑沿用原配方。普通目标默认不会增加教师调用。

`check_teacher_draft.py` 复用 SFT 原作者或多轮末轮作者的身份和消息前缀。教师自选可检验的主张，在同一回复中可提交多个独立单元。每个单元使用已有的 Monty 隔离笔记本。新任务使用第 2 版协议，验算期间工具声明保持一致，输出和报错按调用编号送回原对话。教师可继续验算，也可以调用 `submit_teacher_edits` 同时修改推导和正文。无需修改时提交空列表。若连续四次仍未提交，再给教师一次读取最后回执并提交的机会，此时只提供提交工具。第 1 版冻结任务沿用原来的验算协议。

替换位置按原稿逐字定位，多处改动一起生效。定位失败时将原因发回教师。新稿须通过原节点检查，随后领导首次看到的就是修订稿，原稿保存在 `reviewed_first_draft.before_python`。未提交、缺少会话或改动未通过检查时保留原稿送审，查阅回执可区分这些情况。验算对话不会附加到训练消息里。

领导从首次评审收据的 `production_lead.teacher_python` 查阅稿件摘要、代码、输出和错误。返修沿原评审对话核对，独立末答检查不接收这些内容。`executed` 仅表示本轮代码执行成功，`partial` 表示部分成功。代码可能漏掉条件或转写错误，须结合原稿判断。复用消息前缀无法保证引擎命中缓存，实际以服务端回执为准。

`tutor_production.py` 在教师交付前复用数值题训练投影，在完成一题后计算下一题可用的批内经验。实际调度和回退仍由 `RunTeacherElection` 执行，验证见 `tests/test_tutor_dialogue.py` 的 `live_production` 用例。

`tutor_supervision.py` 在批次层按需调阅证据、复算或委派，汇总待核线索。验证见 `tests/test_tutor_dialogue.py` 中的批次调查与隔离用例。

`reviewer_session.py` 在 `RunTeacherElection` 内管理单份编号稿。主审可以直接裁决，也可以复算、让独立读者核对指定段及前文，再沿原会话继续。核查共用调用上限。未启用会话的任务沿用原协议。验证见 `tests/test_tutor_dialogue.py`。

`tutor_learning.coach_reviewer` 在同一对话里追踪多组争议，压缩成可供下一批试用的评审笔记。`teacher_election` 将独立首错阅读限定到指定任务。见[校准和对照](../../../../docs/architecture/reviewer-calibration.md)。

`tutor_evidence.py` 由单题负责人按需调用，区分稿件缺陷、评语算错与无依据裁决，补核和前缀检查共享一次额度。`tutor_learning.py` 将逐稿独立验收交给既有经验提案流程。[使用与验证](../README.md#证据核查与返修验收)。

`RunTeacherElection` 在[作者自我质疑](../README.md#作者自我质疑与单题负责人)模式下沿用原作者和审查席位。首稿质疑后，由负责人按证据决定是否追问或退修。新稿保留此前分歧，旧稿上的反例不会自动成为新稿的问题。验证见 `tests/test_tutor_dialogue.py`。

`teacher_election.py` 在数学配置启用时将各候选的复算冲突交给同一次审查。选定稿件的客观冲突阻止放行，按原预算返修。缺题时停在 `incomplete_source`。自适应单稿复审仅在作者保留原稿时传递待核意见，稿件和意见均重复则以 `unresolved_dispute` 停在本题，保留两次收据。回放与返修验证见 `tests/test_tutor_dialogue.py`。

`OptimizeNativeSft` 复用原回答节点和已冻结的资料。单轮沿用题目、资料范围和任务约定，多轮通过 `revise_turn` 只替换指定的助手轮。评审、停止条件及最终交付判断归审核域。入口见 `lib/bootstrap/node_generation.py`，回归见 `tests/test_guided_review.py` 和 `tests/test_native_sft_review_evolution_application.py`。

`paper_recognition.py` 隔离视觉初读和两稿核对，只交付经明确核验的候选。`answer_contrast.py` 检查知识或资料问答的原始回答、问题和证据边界。回归见 `tests/test_paper_recognition.py`。

`RunRepositoryQueue` 分开调度同题探索与新经验的跨题对照。`evolve_repository.py` 分别处理同题多份轨迹和不同问题的失败批次。候选经验不会替当前任务交卷。验证见 `tests/test_repository_worker.py`。

`repository_learning.py` 将已核实的尝试与明确结果交给隔离的 ReasoningBank，按版本和条目选择作者练习。仅新任务使用选中内容。验证见 `tests/test_cli_repository.py`。

`RepairRepository` 消费一个问题，按需搜索、编辑并运行公开检查。`evaluate_repository` 单独执行基线和交卷后的验收，隐藏用例不进入作者会话。回归见 `tests/test_cli_repository.py`。

`ProduceCliDelivery` 只处理一份交付，分开初稿、修订、公开回归修正与训练投影。看不到验收依据的任务不能凭模型意见发布。验证见 `tests/test_cli_production.py`。

`condense_agent_request` 从已核对的轨迹中选择用户发言，向改写端口只传入这些原话，返回带来源摘要、无执行权限的候选请求。与 `RunCliPractice` 的新会话分离。

`RunCliPractice` 接收受限沙箱和模型决策端口。每轮一项操作，记录实际观察，将交付、模型复测和独立验收分开。`exercise_backend` 只验证平台。见 [CLI 代码练习](../../../../docs/architecture/cli-sandbox.md)。

`MeasureCliMaintenance` 将已交付模块传给独立会话，分别记录接手改动、旧行为回归和负载输出。 `cli_revision.py` 绑定父稿、核对修订与跨题示范资格，保留人工采用决定。回归见 `tests/test_cli_sandbox.py`。

`LearnVisualRevisions` 记录一对真实稿件的对照，按观察编号提炼候选经验，允许作者按条目试用。无法判断的版本只存档。

`distill_verified_edits` 从完整的单次会话提出文件快照练习。宿主核验针对该版本的独立行为证据后，才可再次调用生成独立的 `sample`。只导出该字段，避免将旧失败命令或审查批注写入示范。原轨迹保持不变。用法和证据约定见[轨迹优化](../../../../docs/architecture/agent-trajectory-evolution-2026-11-03.md)。

`OptimizeRecordedAgent.execute` 可接收与末轮绑定的 `visual_advice`。画面缺陷进入待处理状态。新版作者只按结构化工具参数应用修改，独立旁白和原始回答分开归档。流程建议不能替代真实执行。

`EditKnowledgeReasoning` 处理已启用局部编辑的原生知识问答。仅在当前轮存在可定位的来源旁白时，原回答者才会收到一次编辑请求。资料阅读、用户可见原文和无需修改的内容不产生此次调用。新任务默认启用，可用 `knowledge_edit=False` 关闭。`knowledge_attribution_version=2` 按完整措辞提醒定位，重复短语用只读邻文区分。工具提交后程序核对每处改动，禁止更改定位范围之外的文字。旧配方继续使用原协议。

在 `native_generation.knowledge_edit` 查看原始推理和补丁。后续内容返修若产生新稿，先前收据位于 `prior_knowledge_edit`。多轮查看每一轮的 `turn_reviews`。局部编辑成功不代表内容通过评审。回归见 `tests/test_knowledge_reasoning_editor.py`。

``tutor_learning.py`` 将验收意见绑定到已回放的终稿，按条目选择下一批要试用的候选。``teacher_election.py`` 只把所选经验送给教师，首稿和返稿各看适用的示范。``generate_native_cot.py`` 的示范只用于新首稿请求，审查、后续提问和训练投影仍读取真实对话。

`tutor_learning.propose_tutor_contrast` 将同一题、同一配置的不同交付绑定到离线验收表。确认至少一次成功、一次失败及逐稿依据后才发起 [MaTTS 对照](../README.md#用-matts-对照同题教师稿)。下一批仍需显式选择同配置条目。

本地披露式任务默认使用 4.10。对于带独立认证算式计划的数值题，`GenerateGuidedAnswer` 先让学生直接作答。题目要求展示解法或首答数值错误时，`solve_guided_calculations.py` 逐个发布当前所求量，学生可以提交算式或请求更多指导。程序按题源复算，逐步记录学生自己列式、采用已披露算式、需要完整示范这三种情况。`guided_verified_delivery.py` 将已核实的步骤交回同一学生读出最终数值，并根据原题要求交付正文。步骤、作者、实际请求及末答在 `case.json` 的 `calculation_tutoring` 和同目录收据中。

其他披露题沿用已有的学生续写与解释审核。可以在 `case.json` 的 `attempts[].formal_answer` 查看正式回答及其核验，在同轮求解和交付收据中核对实际作者。恢复任务时使用原清单里的协议。

显式选择 `--protocol-version 4.10.2` 时，学生收到经独立认证的完整解后，如果完整稿有多处末答声明，导致无法唯一交付，且没有已核实的新进展，配置的强模型可以收到与该学生完全相同的消息，续写一次。学生收据和声明的原文位置记录在 `attempts[].handoff_evidence`，此时学生稿的金标对照仍为未知。接手稿经推导审核、末答对照及正式交付校验后才可能被接受。

显式选择 `--protocol-version 4.10.4` 时，披露教师用题面条件推导中间结果，并给学生留下下一步可完成的任务。独立审查员私下返回发布决定、依据引文、理由和配对判断。程序把通过审查的同一段教师文字交给学生，扣留稿与审查理由保存在 `attempts[].disclosure_work`。下一次实际学生请求和答复用于核实是否送达及有无后续进展。

该版本的强模型正式交付沿用接手时的公开材料，只把强模型本轮通过审核的推导写入其原生回答前缀。训练导出将这类样本单列为 `full_disclosure_strong_continuation`，题目附带当时的公开提示、已认证学生进展与完整解，推导片段标明强模型收据。学生历次完整输出及逐轮审查仍保存在案例中。

显式选择 `--protocol-version 4.10.3` 时，学生收到有独立收据、且程序能复核的局部操作后，可以只提交这一步的值或说明卡点。题目和已发布的提示保持可见。学生可以写下推导，程序按末行提交的字符串数组核验局部值，在 `attempts[].local_step` 记录结果、卡点及来源。已核值携同原题依据进入下一轮。局部轮的整题金标对照保持未知。没有后续可发布目标时，学生再用普通回合提交整题，经过推导、金标和正式交付校验。

4.10.5 在同一签发操作上单独建立局部请求。系统说明本轮职责，并注明局部任务；user 消息明确来自辅导程序，把原用户题面和原题指令放进带来源的资料字段。原生 JSON Schema 接受 `report` 或 `blocked`。结论值、推导与卡点分开归档，程序只核对 `values` 与其原文位置。参考值保留在校验器内。后续回答原题继续使用原交付合同。

显式选择 `4.10.6` 时，改位操作分字段提交位置、原位值和当前位值，试算工时操作分字段提交总工时、新上限和比较符号。原生提交 schema 和收据复核共用操作定义。集合型操作继续使用开放数组。程序按原题复算结论，单独保留学生的推导原文和核验状态。

显式选择 `4.10.7` 时，授课教师发布一次披露后，行为预测器在学生执行前收到原题、历次公开提示、本轮局部要求及学生已确认的进展。预测器私下提交动作和可观察结果，可以从当前公开资料中选择执行引导。程序将经核对的引用和引导单独给学生，记录同轮原始响应，并把预测和实测的对照交给后续披露教师。没有可用引导时学生沿用原请求。该观察单独记在 `attempts[].behavior_prediction`，每次完整答案交付仍按原合同核验。

披露教学 4.8 先按已有流程逐条发布经核查的微步。持续教学期间，即使学生暂时没有新发现，也会尝试尚可用的可信微步。在常规指导耗尽且已经发布过提示的题上，可以把经独立认证的完整解和参考答案交给原学生。此后仍有可核实的新进展时继续由原学生作答。拿到完整解后仍给出可判定的错误结论、没有新的可靠进展，才可由选定的更强模型在相同消息上续写一次。推导和正式答案照常校验。案例的 `continuation_provenance` 记录答案披露时点、实际模型和收据，可以分开统计独立解题与已看解答的教学产物。

4.8.2 的学生可以在新会话里接着使用自己做对的步骤。教师看到学生的已证发现、依据和仍待解决的困难，可以从一个有依据的陈述给出下一步提示。学生分别收到自己的成果、仍待验证的方法和教师已发布的指导。带算式标注的题目也支持从实际学生稿复算中间等式，与题源运算逐一对应。案例保留双方原文位置，便于检查算式、题意及归属。完整解的披露仍走独立认证流程。恢复旧批次时使用冻结的协议。

新建任务可用 `--protocol-version 4.8.3` 试用专用续写提示。已有可靠成果的学生直接从剩余推断继续作答。对带有标注算式的英文题，当学生稿和参考算式旁都能定位到数量与单位时，发给学生的等式会保留该单位，例如 `10 − 6 = 4 rooms`。单位缺少对应证据时只传算式。教师拟稿时，生成接口按所选决定约束字段。实际公开提示仍须通过原有的证据核查，学生的解释和末答分别核对。

披露教学 4.6 在学生确实关闭思考、HTTP 请求完成、达到输出上限且仍未提交答案时，从原题和已知答案接回教师拟稿、独立核查、学生重新作答。教师可查阅私有参考解及带字符偏移的学生原稿片段，续答学生只接收已核实发现和实际发布的提示。全部原文保存在回执和案例记录。重复整行占比达到明确阈值的截断轨迹即使后来答对也进入 `unverified.jsonl`，供训练前复核；一般截断只将已证实的部分加入后续合格推导。是否继续使用既有轮数与进展判据。

新建 v8 任务对“完整 STOP 但只有新增推理、没有答案”允许一次独立的 Beta 答案前缀收尾；直接复用已保存推理，最多两个生成阶段。截断或无推理不触发收尾，失败不循环，旧任务缺少开关时不追加调用。

`ContinueNativePrefix` 是原生返工 v8：复用原作者会话、完整原推理和已绑定评审，把评审作为 system 提醒，一次 Beta 前缀请求完成续写。原片段与新片段逐字保存，组合正文标明来源；无工具读取或独立评审。完成仍为 `not_assessed`，失败保留已计费响应，检查点恢复不重购。v1–v7 冻结任务不迁移。验证：`test_native_prefix_feedback.py`、`test_native_prefix_generation.py`。

`OptimizeRecordedAgent` 默认每条轨迹只处理最后一个助手轮，使用一次现有作者请求；不自动逐轮、不独立评审、不执行工具或自动学习。显式 message_index 可定位另一轮，发送该轮之前的完整原记录；原生编辑器思考仅作请求证据，不作为源 CoT。Agent-only 的 preserve/exclude 在本地执行，fill_missing 延后到选定轮；混合目标保留共享导入处理并单独说明。流程建议与实际记录分开保存，格式/一致性可交付不代表质量通过。

原生生成在指导员已有调用选择上下文后，按轮加载冻结的通用与选中风格；`generate_native_turn` 保留完整历史，`GenerateNativeCot` 将实际系统上下文与原生推理一起保存。公开提醒、样本表面核验和多轮完成检查只认可精确的程序来源，不把任意 system 消息放宽为有效上下文。

新建普通多轮任务采用自动建议评审时，冻结 `multiturn_advisory_review_version=1`。`GenerateMultiturnDialogue` 保留发言、响应、来源、引文、角色及完整多轮的本地校验，每轮只生成一次；逐轮内容、风格、契约和整段一致性模型检查统一延后到最终一次建议评审。记录明确写 `deferred` / `model_called=false`，不生成通过评分，已通过逐轮评审数为零。原生节点即使配置独立 `review_policy` 也只记录延后，不另购评审。缺少该标记的冻结任务及 `repair_inputs` 返工任务保留既有流程。

同一标记下，指导员按已完成的助手正文回答计数，system 经验／风格消息、工具调用及工具回执不计为额外轮次；请求键、`completed_turns` 与续轮校验使用同一个实际计数。最终仍要求至少两个完整轮次，自然停止一轮不能标成多轮成功。终态记录的本地诊断重排不构成新增公开自动恢复接口；诊断前保留原目录快照，原配方、资料、首轮指导和原生响应检查点均须保留。

`CreatePlannedSftReanswer` 选择已封存的原生 SFT 父版本，建立更新作者经验的子任务；公开入口是 `WorkflowRunApplication.reanswer_sft(parent_run_id, candidate_ids=..., agent_experience=..., task_instructions=...)`。可选 `task_instructions` 按选中候选 ID 提供本次临时要求，单独冻结并进入作者的首条 system；不写入长期经验，不冒充实际用户发言，也不自动从评审赞语或调用错误生成。`RegeneratePlannedSft` 复用原问题、真实历史、合同与已认证资料选区，通过既有原生端口新生成推理和答案；不调用指导员、不向作者回灌旧稿或旧推理。创建只排队，启动沿用原工作流入口；每条仅建议评审一次，不能复用旧稿评语冒充新稿评审。缺少临时指令版本的冻结任务保持原请求。

`ReasoningBank` 提供已认证版本索引、按任务召回与新配方冻结；算法执行和向量缓存由基础设施调用 Google 原函数。`EvolveExperience` 收集完整观察、事务认领批次，并将上游提炼版本绑定原批次；提案、按策略交付及质量通过各自记录。原版入口由 `bootstrap/google_reasoning_bank.py` 装配。

`EvolveExperience.complete_official_observation_batch` 保留版本 ID 调用，并接受已持久化、摘要认证的 `no_update` 官方学习结果。专用端口按单条观察与 scope 原子完成批次；不将无更新当成新规则，也不再释放已完成观察。普通自定义提炼的 batch_id 认证仍走原端口。

`GeneratePreferencePair` 仅把源候选明确携带的 v3 控制文字配置保留在复制的助手消息上，
供成对标记导出使用；消息自身的配置优先，未知来源的负例不套用正例规则。正文仍是原始
推理与答案，不执行文字转换，也不把新增来源配置放进生成负例的模型请求。

原生 CoT、SFT 与多轮回答保留可信请求的 `generation_control`，并以 `generation_controls={version:1,assistant_turns:[...]}` 标出真实助手消息索引。多轮各轮独立绑定 `reasoning_call`；阅读场景与用户模拟调用不作为回答标签。原生返工使用实际最终回答收据，未知历史不补标。既有原生 CoT/SFT 投影保持该映射，旧请求没有收据时不新增字段。验证见 `test_provider_reasoning_sft.py`、`test_pipeline_use_cases.py`、`test_model_response_details.py`。

`RegenerateWithReviewGuidance` 承接新任务 v7：复用已有评审理由，将 system 注意事项追加到真实 user 后，原作者只重新生成一次。不追加当前失败助手轮，不伪造工具或推理。完整旧稿归档；新推理、答案与可见提醒一起保留。SFT／多轮包装把提醒传入质量检查和训练记录，再次返工按真实 user 位置恢复。完成仍是 `not_assessed`，没有独立评审调用。

`ContinueNativeFeedback.execute_from_feedback` 是 v5/v6 的显式已交付反馈续写入口（试验，非默认）。先认证原 session、原稿、findings 与完整父回执，再保留父 `continuation_session` 全部消息、真实工具调用及回执，追加该冻结版本的 system 指导并仅调用一次 `final=True`。原会话、模型与参数绑定继续由适配器核对；父回执完整保存，新原生响应不裁剪。不重购读取反馈或独立评审，检查点可恢复；完成仍是 `not_assessed`。调用者必须提供已认证持久父记录，普通页面不会自动挑选任意旧回执走此分支。

`ContinueNativeDialogue → GenerateMultiturnDialogue → generate_native_turn` 原样传递已保存评审理由和人工备注，再由 `ContinueNativeFeedback` 作为真实工具观察返回。旧任务冻结 `native_feedback_guidance_version=4`，由领域合同标明审查员、受审助手、应用返工与真实用户来源，并附原文通道定位；第一人称反思由原作者自己续写。v4 明确新答案替换受审助手轮，内部修改事件不进入用户对话，也不设默认篇幅目标。没有新增评审或“转换成第一人称”的模型调用。v1/v2/v3 文本、请求身份与检查点保持不变，再次返工按收据自己的引导版本认证。

工具返工完成后，`ContinueNativeFeedback` 保存最后一次真实请求的 `continuation_session`；`GenerateNativeCot` 把该会话、实际最终 assistant 与响应明细连同完整工具收据留在 `native_generation`。展示用推理可合并本次两个原生片段，后续请求必须使用收据认证的真实最后 assistant，不能把展示合并文本冒充单次响应。配方 v2 只影响带旧稿或显式工具反馈的当前候选，普通后续生成保持原路径。显式工具返工先停止待审，`ContinueNativeDialogue.assessments` 为 `not_assessed`，不自动购买逐轮或整段评审。

新原生任务冻结 `native_author_session_version=1` 后，模型请求设施仅在全部历史 assistant 原生字段完整时保存作者会话。没有该版本的历史任务不补写作者字段；旧回合只能依据经认证的原始请求／响应记录显式恢复，不能从展示合并推理反推原始会话。

原生返工 `native_revision_context_version=2` 使用保存的作者会话及已有反馈，通过真实工具回执继续推理并重答；`GenerateNativeCot` 保留局部检查，结果明确待审核，不新增独立评审。新原生响应在原检查点保存作者会话，已认证首答返工可自动选择 v2；缺少作者会话的历史配方保持旧行为。旧记录需以完整原始请求和响应认证恢复后才能显式工具续写，不能猜补。

`ContinueNativeFeedback` 对已认证作者会话执行一次工具反馈续写。原响应没有反馈工具调用时，先让原模型真实调用 `read_review_feedback`，再用该调用 ID 回传已有逐字定位的意见，最后继续原生思考并重答；最多两个请求，已有匹配工具调用只需一个。端口负责原作者绑定、请求准入与检查点，恢复不重购已完成回合。原稿、反馈、新原生片段和新答案各自保存，不购买独立评审，不把完成状态视作训练资格。未知工具、缺失原生通道或不完整结束保留回执后停止。已认证的历史补全收据继续传递，不能声称补全前后 wire 前缀相同。验证：`tests/test_native_feedback_continuation.py`。

`native_revision_context_version=1` 仅投影原生返工请求中的 `previous_candidate`：发送旧 `role/content` 答案及原样缺陷反馈，不再把旧私有 `reasoning_content` 重播进 system 的修订上下文。完整旧稿仍保存在 `native_generation.previous_candidate`，新推理由同一次原生请求重新生成并完整保存；旁路收据绑定原稿／请求摘要、包含与排除字段。请求摘要自然改变，不能复用先前污染请求；没有版本标记的冻结任务保持原请求。真实 2026-10-31 英文失败记录证实旧推理携带的错误篇幅数值曾进入 system，但此投影不声称已单独证明错误的唯一成因。验证见 `test_native_instruction_scope.py` 的实际消息投影对照。

`GenerateNativeCot` 可由已认证的返工用例显式传入 `native_previous_candidate`，只作为私有待修订旧稿；不插入真实对话历史，与末尾 assistant 旧稿同时存在时拒绝歧义。`native_revision_feedback` 继续承接实际缺陷反馈。显式冻结 `native_instruction_scope_version=1` 后保存逐处引用归属、阻断或未决证据，原生推理和答案原样保留；旧版本无新增字段或判断。该用例不自行购买循环修复或独立评审。

回答上下文范围由 `dialogue_context_scope_version=1` 冻结。`native_generation.py` 对私有合成场景仅提供实际对话，资料收据写为 `learner_dialogue_only`、零资料字符和 `private_scene=not_provided`；原始来源与完整推理仍保存。首轮也不把场景的 `guidance` 当已陈述用户条件。文档知识及人工提供资料继续通过已有认证端口。

`GenerateMultiturnDialogue` 的整段评审为精确匹配冻结公开经验的首条 system 附上来源回执，避免把明确导出的训练输入误认成私有泄露。仅带该回执的新范围协议请求以完整评审上下文与候选摘要区分检查点，旧判定保留；没有回执的旧任务、未知或改写 system 沿用原键。回执不删除消息、不替代评分，也不自动放行。

显式 `native_generation_version=1` 且 SFT 开启 `native_joint` 的新任务以 SFT 为完整响应。普通批次和生产轮次不再调度独立 CoT 生成；若仍请求 `cot` 导出，`TrimReasoning.finalize` 先处理一次完整 SFT，再由端口逐条投影同一结果。历史 CoT→SFT 路线不变。验证：`test_workflow_execution_application.py`、`test_workflow_reasoning_route.py`。

`native_generation.py` 在 SFT／多轮的实际回答边界复用 `GenerateNativeCot`，由同一次原生请求保存推理与答案。`GenerateDirectedSft` 消费指导员的问题和已认证资料范围；`GenerateMultiturnDialogue` 按真实回合保留历史原生推理并使用现有回合、契约和完整对话评审。资料收据只证明 `context_provided`，不冒充模型逐字引文或事实通过。渠道、范围或审核失败仍保留完整候选。新路线需冻结 `native_generation_version=1`；无标记的旧任务及显式 CoT 后处理保持原请求路径。

导入推理策略 v3 在两阶段正文补写中冻结当前响应的时点类型：`tool_action` 只解释为什么采取工具行动，`answer` 才要求最终断言的证据。原始历史不含未来结果；该类型由程序从当前响应决定，不由提炼模型猜测。v1/v2 的提示词与请求键保持原样。

SFT、多轮和 CoT 继续携带可选的输入推理处理收据。保留消息的路径保留逐轮来源；显式风格改写只携带输入收据，不将合成解释重新标记为原始思考。生成和审核状态保持独立，合成完成不代表质量通过。验证：`test_imported_reasoning_provenance.py`。

`PrepareConversationReasoning` 在输入节点按冻结选项处理完整会话。v2 每个缺失轮次先提炼答案提示，再以独立请求补写；后一步白名单只包含原始历史前缀、提示和范围，不传当前答案、提炼模型的原生推理、未来工具定义或先前合成解释。提示是待核验条件，不能当事实；两阶段分别按输入摘要保存检查点，恢复不重购已完成提炼。v1 仍直接读取当前答案。答案、工具调用及已有推理不改写，异常或不足响应保留诊断并隔离整个会话，网络错误与取消交给请求运行时；缺省、保留和排除均不购买模型调用。`execute_many` 保持流式处理；由 `bootstrap/conversation_reasoning.py` 装配。验证见 `tests/test_conversation_reasoning_policy.py`、`tests/test_conversation_reasoning_runtime.py`。

`EvolveExperience` 管理初始／个人经验版本及模型提案。通过端口完成一次提炼，先认证父版本、再购买提案并绑定原句；保存为新的候选版本，不自动覆盖旧经验或应用到任务。继续进化携带最近父版本及其对应候选，保留用户实际修改、规则、指令和未验证状态；历史最多两版、16,000 字符，超出时注明省略的完整版本 ID，不截半条规则或重放原始试错。用户编辑只证明偏好，不自动成为质量成功证据。人工编辑、恢复和继续进化都通过父版本保留谱系；未验证状态不因保存改变。验证见 `test_experience_evolution.py`。

生产反馈通过同一用例的 `record_observation` 收集，明确保存 `success`、`failure`、
`unknown`、`advisory_release` 及其证据等级。放行和模型自评不等于事实正确。
`claim_observation_batch` 按最多八份完整记录认领一批；`propose_observation_batch` 仅在显式
请求时调用既有提炼端口，保存候选后把批次标为 `proposed`，不自动采用、不对每条样本买提炼。
同批同参数重复提交返回已保存版本；失败保留 `needs_attention`、原材料和请求身份。
`release_observation_batch` 可退回未完成批次，`observation_progress` 显示待整理进度。
完整原始候选由 `get_observation` 读取；超出提炼窗口的完整 episode 标为 `needs_capacity`，
不截断推理或偷偷消费记录。验证见 `test_experience_observations.py`。

`ImportConversations.evolution_sources(import_id, selected_ids=None, max_records=8, max_chars=60000)` 读取已认证暂存中的完整规范化轨迹。失败工具调用、中间尝试和已有推理全部保留，只用于经验候选提炼；不运行 SFT / Agent 训练资格过滤，也不授予训练通过。按完整记录的紧凑 JSON 数组字符数（包含方括号和逗号）和条数选择，超限记录整体跳过并报告，未知 ID 或没有记录能完整装入时拒绝；最多返回 100 条跳过明细并标明是否截断。`confirm` 原有训练选择和缓存写入合同保持不变。验证：`test_conversation_import.py` 的完整失败轨迹、超限、未知 ID 和暂存改动回归。

`ImportConversations.authenticate_sources(references, target=...)` 只读恢复路径到原导入收据的关联，核对原收据及当前来源是否仍是同序、原样、可用于该目标的完整记录子集；成功结果使用有界内存缓存，来源或任一收据文件的指纹及目标改变即重新认证，认证期间变化则拒绝，不新建会话数据或授予样本质量通过。

可选 `after_id` 从已认证、唯一的会话 ID 后继续选取下一组，返回 `next_after_id` 与资料序号；未知游标明确拒绝。累计字符预算不足时不再越过该记录填入后面的较小记录，防止从最后纳入 ID 继续时遗漏中间轨迹。游标不改变原始记录或训练资格。

`GenerateMultiturnDialogue` 的显式 `reading_session` 路线先生成一段私有情景故事，再让用户模拟器和回答者交替发言。用户模拟器使用翻转的真实对话角色，读取故事与已发生对话，不读取整篇论文或助手原生思考；故事规划者已读取来源材料；回答者只收到最终会导出的系统规则、资料和真实对话。一次回复同时取得原生思考和答案，不先生成 SFT 再改写 CoT。精确结束信号只控制停止、不写入训练消息。调用身份绑定实际上下文，恢复复用已完成响应；未独立评审标记 `not_assessed`。

普通批次与生产轮次都将此模式直接接在清洗后的候选上，避免先让旧指导员生成问题再丢弃。并行选择的普通 SFT 仍走原指导员。文档范围、导入会话和旧配方不自动改写。验证：`test_reading_session.py`、`test_workflow_execution_application.py`。

`GenerateNativeCot` 实现 `native_joint`：一次节点作者请求直接取得供应商原生思考和同次答案。旧稿是待修订候选，允许两个正文同步纠正；原稿与完整原生通道保留。来源范围先投影，再通过现有端口读取认证资料包。新任务冻结 `native_environment_version=1`，程序将简短角色／资料边界状态绑定到作者请求和内部收据；旧任务无标记时不追加，不改训练投影，也不增加调用。只复用既有正文、范围和语言核查，不伪造显式推理的 JSON trace；没有独立评审的记录明确标记 `not_assessed`。断点复用已完成调用，不自动重写。验证：`test_native_joint_cot.py`。

保真改写可显式配置 `review_policy={"mode":"sampled","sample_percent":20}`，也可用 `strict` 保留逐条核验。仅与生成中推敲协议 7 组合；结构、正文、任务范围、语言和明确数值参考检查在抽检决定之前执行。历史拒绝原稿先隔离，未抽中候选完整保留但不附加虚构 judge。抽中项一次内容评审，关注实质缺陷，非明确要求的文风偏好作为建议；不自动循环补采样。后续独立审核仍按原配置运行。训练字段不变，覆盖收据只保存在内部记录。

`GenerateCot` 的可选 `faithful_restyle` 模式消费完整原稿，经已有严格推理提交协议改写，固定答案由程序装配，随后进行一次原稿/改稿内容核验。缺失推理在请求前拒绝；失败保留原稿和候选，不自动重复整篇改写。沿用既有端口、检查点和训练投影，来源格式适配通过 datasets 合同完成。回归见 `test_cot_style_transfer.py`。

`RepairAuthoredSubmission.edit` 对已有 CoT 严格提交执行一次显式局部修改。通过原提交检查点加载准确消息、原生思考、工具声明和生成模型身份；只追加实际工具反馈，不切换评审模型、不重写系统前缀。模型提交唯一匹配的文本替换及更新后的论证记录，程序原子应用并继续执行完整结构与推理校验。错误补丁保存在请求检查点，不通过重发整稿掩盖失败。返回值始终为待质量核验候选，不能自动发布或冒充独立评审；内容审核、角色与资料范围检查仍由原发布流程承担。

调用入口为 `node_generation.authored_submission_repairer(runtime).edit(edit_key, original_request_key, findings=[{"quote": "原文", "issue": "需要核实的问题"}], instruction="可编辑的补充要求")`，运行阶段应与原 CoT 提交一致。原键指向真实请求，不从重建提示词推测历史。未保存原请求身份的旧记录需要保留为旧方式，不能宣称同作者或缓存复用；已有会话工具集发生变化时收据明确标注。新任务预注册编辑工具，不自动触发修改或增加模型调用。验证：`test_authored_local_edit.py`、严格提交与 DDD 回归。

CoT 的 `draft_then_finalize` 是可选的两段作者流程：一次 `cot_rationale` 形成未认证草稿，一次 `cot_generate` 同时定稿完整推理、答案和审计。草稿作为私有编辑上下文，不伪造 learner 历史或原生推理；两次请求分别保存检查点，失败不自动重买整稿。`cot_finalization` 保存原稿与定稿身份，不标记质量通过，训练投影仍只使用定稿。来源工具与显式选择的独立审核保留原设置；原生前缀及旧任务不迁移。验证见 `test_cot_finalization.py` 和答案方式持久化回归。

2026-10-26 的 V4.1-Flash 单条论文实跑完成两次请求，但定稿继承了总体比例外推到子流程的错误，并新增过强断言。因此该方式仅标为试验，不升级默认路线；工程回归通过不能作为可用率或语义纠错证据。

`GenerateWithSources`、`run_reasoning_session` 和旧版本调查用例保留各自的业务循环。不要仅为统一循环形式增加框架；原检查点键、角色历史、原生思考与审核阈值保持不变。

`RepairAuthoredSubmission` 是显式的一次同会话修复：绑定原工具调用及实际文本中的发现，保留完整原生思考、工具参数与工具外正文，回传未接受的原因后重新提交。复用持久端口，按输入哈希续跑，不主动循环。新稿仍经过同一严格组装，不删正文或认证语义正确。验证见 `tests/test_authored_submission_repair.py`。

配方 39 的 `authored_task_contract_version=3` 让作者与来源工具使用相同的用户选段范围。原生前缀中的可观察越界在答案调用前隔离，完整正文保留；最终语言错配也隔离，不触发重新生成整条样本或独立付费评审。旧配方不接入新规则。请求边界与正文检查由 `authored_task_contract.py` 提供，原有结构、内容、角色和原生续写校验仍执行。

配方 36 的 CoT 作者通过严格工具提交，应用层不再将完整 Schema 拼成提示词要求手写 JSON。后续 `prepare_authored_response`、推理与正文校验和原生前缀校验全部保留。可选 `GenerateWithSources(strict_submission=True)` 允许同一生成会话查资料后提交，末轮只提供提交工具，不增加评审回合；旧会话保持原协议。

`GenerateCot` 对配方 35 的末尾要点配置不再提前拼接共享规则，交由请求适配器按阶段放在实际对话后；生成次数、完整正文、结构校验、失败保留与原生前缀合同均不改变。单元端口及真实磁盘工作流验证规则不会重复或丢失，旧配方仍走原位置。

协议 7 可显式配置 `node_generation.cot.source_lookup={version:1,max_rounds:2,max_hits:3}`。`GenerateWithSources` 在作者会话内按需查原文，再继续原任务；每回合完整保留原生推理与工具历史，支持一回合批量查询，不调用独立评审。重复查询复用结果，无进展停止；最多配置轮数加一次完成回合。现有校验仍由 `GenerateCot` 执行，工具记录不进入训练投影。默认及已冻结任务不自动启用；节点原提示词与自定义风格继续有效。验证见 `tests/test_generation_source_lookup.py`。

CoT 协议 7 在生成中完成草稿推敲：联合生成只请求一次，原生前缀模式请求一次推理和一次答案，不自动追加清单、前缀、风格、契约评分。现有结构、正文泄漏和原生前缀收据校验保留；失败保留完整草稿并停止，不重写整条推理。显式的审核节点仍可执行，不能把生成中推敲当独立审核通过。旧冻结协议不变。验证：`tests/test_integrated_reflection.py`。

新建证据策略 2 任务使用配方 32，继续冻结 `authored_trace_transport_version=1`，另在自检配置冻结 `batch_submission_version=1`。`ReviewSemanticReasoning` 使用批量提交缓冲区；`reasoning_session` 首轮要求一次覆盖全部适用项，工具反馈只列后续缺项与错误项。作者、独立评审和争议裁决仍各自保留会话与完整校验，未完成不能放行。配方 31 及以前没有新调度标记的任务保持原行为，收据身份包含显式配置和工作区绑定。

`GenerateCot` 在模型边界应用程序持有的 Schema 和无损表示转换；不可恢复的字段错误保留完整响应并以 `cot_response_protocol_invalid` 终止，不消耗整稿内容返工次数。内容缺陷继续原有返工和独立评审，格式有效不能作为质量通过。没有该标记的既有任务、检查点与导出字段保持原行为。旁路 `response_transport` 只用于诊断，不进入训练正文。

`GenerateCot` 在逐项检查、事实评分和任务契约全部通过后，才应用可选的表达建议策略；仅风格偏差不再强制重写整稿。原风格分与意见保留在 `presentation_advisories`，不改成虚假高分；严格任务及历史配方行为不变。原生前缀的综合质量检查不被该设置豁免。

`ReviewSemanticReasoning`（版本 6）执行两份历史隔离的全文核查，有实质争议时再做一次限定范围的复核。原评语、完整正文和证据全部保留；没有证据不能靠多数投票放行。只有确认的缺陷传入返工，证据不足停止为待复核，不替作者补条件。单次会话最多六回合，首次格式问题允许一次纠正，重复错误仍终止。

清单版本 5 在每个工具回执中提供当前阶段、适用条款、稿件身份、来源范围、已提交项和剩余工作。Agent 自由选择工具顺序；参数错误、内容缺陷与证据不足分开。相同无进展操作经过一次反馈仍重复时终止为未完成；已提供片段的重复读取不能增加进展。`GenerateCot` 对相同完整输入使用稳定核查键，改变正文/任务/规则后必须重新验证；失败稿保留推理和答案。所有旧版本的请求键继续保持原样。

版本 4 通过 `reasoning_session.py` 支持批量证据提交、局部纠错和跨回合故障检测。重复失败不能因改写参数文案而无限继续。故障与正文缺陷分开，未知项不触发无依据返工。作者与独立评审仍各自完成全部核查，旧版本保持可恢复。验证：`tests/test_reasoning_agent_recovery.py`。

清单版本 3 由 `InvestigateReasoning` 执行工具会话。Agent 可自主选择来源查询、局部读取、计算与证据提交顺序，不要求重新输出整张审核表。工具结果使用真实 `tool` 角色，当前正文与前提保持完整；作者和独立评审的会话分离。每次模型回执经适配器检查点恢复，已完成工具操作可确定性重放；无进展、资源上限或缺项只能返回未完成，不能放行。正文变化改变会话身份，尚不宣称能安全复用跨稿件的语义判断。版本 1/2 与旧任务继续原协议。验证：`tests/test_reasoning_investigation.py`。

版本 1/2 的 `CheckReasoning` 在作者自检后让评审独立检查同一正文与冻结规则，不向评审提供作者的通过结论。缺项、无效引文或实质缺口进入 `GenerateCot` 原有有界返工；前缀不通过时不购买答案请求。短稿增加两次检查请求；长稿按主张分批，原生前缀路径在前缀与最终正文分别检查。旁路收据保留完整证据，不进入训练正文，也不替代正确性评审。版本 3 的请求数由实际工具会话决定；未完成调查不直接触发正文重写。

清单版本 2 使用主张级模板，检查键同时绑定正文、规则和任务上下文。作者与独立评审接收相同语句定位和原始证据，分别做覆盖核验和确定性计算；作者发现缺口时停止后续付费评审。缺证据、未知或复算错误仍进入已有有界返工，不新增无限重试。

超过六个定位点时，检查请求每批最多六个定位点，全部保留完整正文与来源。首批检查所有全局规则，其余批只检查指定主张；最后合并并重新验证完整覆盖。失败批保留原始响应，未完成覆盖不能放行。批次键包含索引及定位清单哈希，旧整稿检查点不冒充新批次结果。此拆分限制评审工作量，不截短训练推理或放宽任何校验。

提前停止时单独记录失败批次与原始原因。后续批次未执行导致的整体覆盖不全不能覆盖已发现的实质否定或未知结论；整体校验收据仍保留覆盖缺项，判定仍为不通过。

评审自身的字段、数值字符串、逐字引文或覆盖合同错误可请求同角色修复一次，原稿和第一次评审完整保留；独立评审看不到作者的评审及修复。明确的 `unmet` / `unsupported` / `uncertain` 不进入格式重试，直接按原返工逻辑处理，不能重复抽样直到获得正面意见。修复后的评审仍接受全部原校验，不将模糊匹配或自动改写算作原文引用。

格式修复反馈列出所有必须返回的规则/定位 ID、缺项及各项的严格校验错误，避免只修好第一个错误又漏掉剩余主张。`assessment_format_repair_v2` 的键绑定完整反馈；旧修复记录保留但不能冒充不同输入的新检查点。正文保持原样，修复次数仍最多一次。

| 文件 | 责任 |
| --- | --- |
| `runs.py` / `ports.py` | 面向页面和 CLI 的创建、恢复、运行查询接口 |
| `conversation_import.py` | 校验转换收据、预览、显式选择及确认保存会话；通过端口调用外部转换器与资料缓存 |
| `execute_run.py` | 在独占会话内核验快照，选择普通批次、生产或修正分支，处理完成、取消与失败 |
| `generate_batch.py` | 普通批次阶段依赖：清洗输入、指导、SFT、多轮、偏好、CoT、最终交付 |
| `execution_ports.py` | 执行用例需要的会话和阶段端口，以及可重复遍历的记录批次合同 |
| `generate_sft.py` / `generate_directed_sft.py` | 文档和导入对话的 SFT，以及指导员指定问题的回答生成；保留原证据约束和尝试键 |
| `generate_cot.py` | 原生推理保留、风格化生成、原生前缀回答和失败收据恢复 |
| `generate_preference.py` | 新版本优先复用经审核域合同认证的同题失败稿，无合适原稿才生成短推理对照；原始问题和正例保持原样，独立质量判定归审核域 |
| `trim_reasoning.py` / `generation_ports.py` | 推理修剪、交付投影及节点算法消费的来源/请求/存储端口 |
| `request_node_model.py` / `model_request_ports.py` | 请求校验、角色选择、检查点重用、完整响应与流式结束状态 |
| `generate_dialogue.py` / `dialogue_ports.py` | 多轮资料准备、原样导入评审、分角色逐轮生成和完整对话评审 |
| `execute_production.py` / `production_ports.py` | 恢复已提交轮次、选择下一窗口、最终核验与有界补充 |
| `generate_production_batch.py` | 单个生产窗口内的 CPT、指导、SFT、偏好、CoT 依赖顺序 |

这里不能导入文件锁、模型 SDK、Streamlit 或具体运行时。`RecordBatch` 可能包含百万条磁盘记录，传递批次不等于 `list(records)`。`PreparedBatch` 区分来源记录与生成候选，避免把它们都叫作 data。

改变流程顺序在用例中完成，改变节点内部算法在对应实现中完成。`tests/test_workflow_execution_application.py` 使用纯内存端口验证流程，不需要真实模型或存储目录。

`GenerateMultiturnDialogue` 保留旧请求键和停止原因，导入对话只评审。`ExecuteProductionRounds` 只在收据持久化成功后推进轮次；源文件索引和样本迭代不进入调度层。`tests/test_pipeline_use_cases.py` 用不可遍历的百万记录替身及内存评审端口验证这些边界。该规模测试验证内存与调用合同，不代表真实百万样本压测。

节点算法通过 `CheckpointedGenerationAdapter` 或 `StreamingReasoningAdapter` 接入真实来源与检查点；`RequestNodeModel` 通过 `CheckpointedModelRequest` 取得冻结提示词和模型调用。用例不接触 SDK 或流式日志文件。`tests/test_generation_node_use_cases.py`、`tests/test_node_request_application.py` 使用内存端口验证原生推理字节、问题身份、失败收据及调用检查点，不发起模型 API 请求。

新任务以 `native_prefix_review_style_version=1` 将同一冻结风格、互译与深度要求交给推理前缀核验，核验不通过时不进入原生答案请求。没有该标记的历史任务保持原请求及检查点语义。具体教学示范由可编辑的版本化提示词提供，不在应用层硬塞第二份固定推理流程。

证据策略 1 将完整正/负评审绑定正文、任务历史、全部资料、规则、模型配置与提示词保存；改变任一输入重新评审，工具中断不缓存为最终结论。原生前缀与最终稿保持两份独立核查；前缀收据只有在正文及上下文完全相同时才作为已完成工作提供，最终答案的内容、一致性、语言和来源仍必须检查。没有减少质量阈值或移除历史评审。

同一策略分别缓存已完整提交的作者自检和独立评审，包括负面结论。另一个角色或裁决发生工具/连接中断时，不重抽已完成角色的判断。复用键含阶段、角色、规则、完整上下文、正文和冻结模型/提示词；损坏收据报错，不静默重新投票。`test_review_evidence_policy.py` 覆盖中断后复用及负面发现仍进入裁决。

证据策略 2 继续通过 `ReviewSemanticReasoning` 组织独立评审与有界争议处理。完整历史缺陷使用 `reasoning_history_requires_repair`，不能通过重复重写最后回答抵消。`GenerateCot` 保留失败推理前缀并提供当前适用规则，不规定思考步骤；既有策略和收据不改写。

历史返工原因保存在 reasoning_checklist.issue（原生路径为前缀核查收据）。外层兼容隔离原因仍可能是 reasoning_agent_incomplete；呈现时应优先读取完整内层审核结论，区分已确认历史缺陷与未完成工具核查，不能把前者当作重新抽样最后答案的理由。

证据策略 2 的原生前缀若在结构协议或训练表面检查被拒绝，也保留该次真实推理正文及 feedback 中的原始推导记录，包括格式不合格的记录。仍立即停止后续答案请求并隔离；这些诊断不意味着通过，不更改旧策略收据或合格导出。内存端口回归覆盖最后修订稿保留、旧策略兼容和禁止额外答案调用。
# 保真改写的开源方案取舍

`RepairAuthoredSubmission.recover_edit` 显式恢复未应用的错误补丁：读取原作者与原始工具返回，将失败结果作为同一调用的真实 tool 回执追加，再请求一次完整替换补丁。原基稿未发生变化；不模糊匹配、不跳过坏编辑、不自动放行。可选定位文本必须逐字存在于基稿。恢复响应持久化并复用，继续交回完整业务质量检查；不自动循环调用。回归见 `test_style_transfer_edits.py`。

新建严格工具任务冻结 `cot_style_transfer_version=2`。`GenerateCot` 在保真改写中先消费可选的明确数值参考核验，再请求局部替换；开放题不伪造参考答案。原答案、未改推理、真实历史保持原文，语义评审仍保留。评审与作者使用相同任务资料范围。`GenerateWithSources` 的检索路线使用同一编辑协议，`RepairAuthoredSubmission` 可以继续该作者会话。历史配方未设置版本时继续原路径。验证入口：`test_style_transfer_edits.py`、`test_math_reference_verification.py` 和已有 CoT/工具请求回归。

## 原生多轮首答返工与续跑

`ContinueNativeDialogue` 仅接收显式返工分支已经认证的父记录。当前支持完整保留原始问题、失败原生推理和答案的开放需求首轮，尚无已接受助手回合；不支持文档资料包、工具轨迹或任意中途检查点。它复用原资料、指导员契约、首问及公共上下文，把旧回答作为私有编辑候选交给原作者一次，再由 `GenerateMultiturnDialogue` 完成原逐轮、风格、契约和整段校验。失败不再自动重写首答，全文留待处理。调用与恢复沿用现有请求检查点，不另建调度器。验证：`tests/test_native_dialogue_continuation.py`。

新冻结 `native_dialogue_progress_version=1` 将原生响应的生成进度与训练资格分开：领域规则认可的局部推理元叙述问题可进入原有全部语义检查，旧缺陷仍阻止整条训练导出。显式选择 `reuse_initial_native_response=true` 的诊断子任务直接复用已认证首答，每个新回合最多生成一次；逐轮、风格、契约及整段评审照常记录原始分数。语义拒绝作为入库阻断保留，不自动重写已发生对话，也不把拒绝当通过。完整性、角色、工具、资料范围和无效协议仍停止。该模式最终始终隔离；失败收据区分 `generated_prefix` 与 `accepted_prefix`，完整原生推理和父版本保留。未选择诊断模式的普通任务仍按原语义失败逻辑停止，历史配方不改变。

冻结版本 2 的显式诊断继续以完整可读、来源清楚的实际响应推进，不再因某一种训练表面标签提前停止；全部检查、分数、未决引用和原生推理仍保留，最终始终隔离。普通路线和旧版不热改。它不扩展任意父任务恢复、不自行复制检查点；上游已认证的相同请求仍由既有请求缓存负责复用。

`OptimizeNativeSft` 为冻结 `native_sft_review_evolution_version=1` 的普通指导式原生 SFT 执行一次同题重答。它认证首稿作者绑定，复用原问题、契约和已认证资料，将同次评审的候选通用经验与临时修正要求分别放入原生作者 SYSTEM 指令。原首稿和完整推理另行存档，不投喂为新的用户发言。实际作者请求与失败结果均有检查点；二稿保留全部本地校验，语义状态为 `not_assessed`，不再次购买评审，也不计入质量通过或饱和证据。旧配方及显式 `repair_inputs` 继续原合同。验证：`tests/test_native_sft_review_evolution_application.py`。

`guided_experience.py` 将带金标的续写尝试投影到既有 Google ReasoningBank，依照实际时间顺序保留学生当时收到的公开信息。冻结的检索结果供后续答题方采用。

4.5.1 支持教师正式交付的专属经验。下面的命令从某一轮的 `case.json` 和同目录的 `NNN-teacher_final_answer.json` 生成绑定表，保留教师实际提出、随后可能被拦下的完整正文。在表内填写 `outcome`（`success` 或 `failure`）、正文原句 `quote` 与具体判断理由 `reason`。成功标签表示已经核查完整答案。保留模板中的题号、轮号、请求身份与正文摘要。

```sh
python -m lib.guided_experience --prepare-final-assessment --case RUN/cases/CASE/case.json --attempt 1 --output assessment.json
python -m lib.guided_experience --role final_answer_teacher --case RUN/cases/CASE/case.json --attempt 1 --assessment assessment.json --backend BACKEND --model MODEL --library LIB --output candidate.json
python -m lib.guided_experience --adopt-final-edition EDITION_ID --library LIB --output experience.json
```

第二步沿用 Google ReasoningBank 的提炼与调用收据。读完候选版本，再用它的 ID 执行第三步；采用只读取个人库中的不可变版本，无须模型或嵌入。将 `experience.json` 作为 `lib.guided_answers --experience` 的参数，选定的经验只进入教师交付正式答案的 system 消息。数值型题目可将表内 `kind` 设为 `wrong_final_value` 来重放“明确数值不同”的负例判定。键值相等时仍须另行检查解法。其他可信校验器可通过 `learn_guided_experience(..., replay_verifier=...)` 注入；检查器须对当前题和实际正文重新求值，并返回对应的题号、正文 SHA-256、检查器名称和版本摘要。

`GenerateGuidedAnswer` 在 4.2.1 中通过 `repair_guided_student_evidence.py` 区分学生的推导错误和审查员的证据引用错误。审查引用自身、尚未出现的步骤或无效编号时，只向审查员提交一次修正请求。原始判决、引用错误、修正响应与对应学生轮次均保存。审查员无法证实这些发现时，任务进入 `awaiting_guidance`，可在原学生稿上继续工作。只有通过推导审查并核对金标的稿件才能进入正式答复阶段。

使用 `--protocol-version 4.10.1 --until-correct` 验证规则逻辑题时，教师未能发布下一条提示且本题有独立签发的完整规则证明，`GenerateGuidedAnswer` 会按原依赖顺序，每次只显示一个有依据的步骤。每次都先让弱学生作答并复查。后续若要交给更强模型，仍须先有弱学生看过完整依据后未解决的可比较回执。出库沿用末答、格式及整段学生推导检查，证明实际出示过的题归有辅导的修正练习。

## 披露教师的学生反馈

`guided_teacher_feedback.py` 将已发布提示和学生紧随其后的实际表现配对。原题可重算的末答、依据原题独立复算的新中间计算、单个评审标记的方法和无法判断的回答分别计数。正确末答只能证明这个数值；教师支持完整解答的判断另行保留。应用按新增证据批量调用项目已集成的 Google ReasoningBank。候选标记为待验证；采用文件仅供另一个新批次冻结，正在生成的批次继续使用原版。此处更新教师提示经验，模型权重保持原样。
