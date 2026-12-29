# 工作流规则

`document_preview.py` 对照原句、关联推导和实际替换后的上下文生成预览，并在交付前重放确认过的补丁。`document_patch.py` 从原稿重建编号、定位替换并回验授权范围。原句唯一时沿用 V1 预览。原句重复时，V2 按原稿中的编号和偏移回放。重复目标必须在评审指定的编号内唯一命中，保留文字的每一处都受保护。预览与实际应用共用同一套校验，验证见 `tests/test_teacher_document_preview.py`。

### 知识问答的检索范围

`answer_context.py` 从当前用户请求取检索词，追问包含指代时最多追溯两条用户消息。系统规则、助手结论和拟答不参与查询。`passage_ranking.py` 优先定位逐字引文，结合词法排名与向量排名选取原文窗口，扣除已提供的选中行并保留各段原始位置。向量余弦通常至少为 0.42。版本 2 在词法与常规向量都未命中时允许补充一段余弦至少为 0.35 的原文。相似度仅用于定位，事实依据仍需核查。

### 用户模拟器的情景词库

在「对话指导员 → 首问使用情景词库」设置概率，展开「编辑情景词库」可逐行修改或恢复默认。新建《周易》分支默认开启，概率 70%。普通任务默认关闭。写心境、时机或矛盾点就够了，例如「各有顾虑、怎么开口」。别把参考答案、隐含事实或整句问法写进词库。

指导员选定范围并提供来访者自己知道的处境。独立用户模拟器生成无线索知识问答的首问时，才有机会看到一条可忽略的词。它只在模拟器的系统消息里，回答和评审依照实际发言。追问沿用公开对话，不另换场景。资料阅读、人工提问和轨迹导入不抽词。

`scene_lexicon.py` 按来源、分支种子和访问次序选词。同一焦点重复访问时轮换，重试按原配置重现。任务保存词库快照，事件 `question_dispatched` 的 `scene_index` 是快照中从零开始的下标。缺少下标表示没注入，命中也不保证发言逐字带有这些词。词库与下标均不进入训练消息。

### 对话指导员与原文背诵

在「数据生成 → 对话指导员」打开「穿插原文背诵题」。默认关闭。普通问答继续使用指导员选择的行段和对话历史，同一处可以提出多个问题。只有至少一条普通问答实际交付后，才可附加单轮背诵。它不抵扣普通问答的目标数，不参与偏好配对。已封存的重答任务、图像输入和要求每条保留推理的批次不追加背诵。

`recitation.py` 用原始输入核对行段。多处引用取第一段能定位的连续原文，去掉段外空白，保留字形、标点与段内换行。清洗使行号变化时只接受唯一的原文匹配。按来源和原文摘要识别重复，避免切片重叠、追加批次或同段多问重复出题。

`goal_conversation.py` 保留同一目标下已结束稿件的原始角色、检查依据和工具往来。跨稿件重放隐藏 `learn` 中未采用的提案。新版独立阅读主编跨题只回放历史 `admit` 中的 `checks` 依据，等级以及可能重复等级的决定评语留在原题，失败提交同样处理。同题回看与原始收据仍保留真实参数。已确认的跨任务经验通过下次运行的 `goal_coaching` 载入，训练记录不包含主编对话。

新阅读任务的 `answer_block_omission` 允许作者有理由地撤掉越出要求的整段附注。原稿中选区必须唯一、连续、全部属于正式答案，撤掉后仍有正文。收据重放同样核对理由、各选区与前后内容，不能借此删除推导或整份回答。旧任务沿用冻结的编辑能力。验证见 `tests/test_passage_revision.py`。

`reading_calibration.compare_reading_reviews` 用首次受审的完整消息摘要配对同稿评审。独立标注须覆盖每份首稿，工具错误不算发现了内容错误。`exported` 记录本组状态为 `eligible` 且评审已接受的首稿编号，实际打包情况需核对产物清单。

传入 `final_labels` 可另行比较两组交付稿。先核验生产收据，再按末次受审 `payload` 的规范 JSON SHA-256 提供独立核对推导和答复后的 `PASS` 或 `REVISE_TEACHER`。例如 `compare_reading_reviews(control, trial, labels, reading_inputs=seen, final_labels={final_digest: "PASS"})`。传空字典只复用与已标首稿完全一致的标签。程序将末次受审稿及检查点与 SFT 行核对，拒绝换题和正文错配。

`final.control` 与 `final.trial` 按首稿摘要列出已接受的末稿摘要和标签。两组末稿从有错到通过记入 `final.improvements`，反向记入 `final.regressions`。任一组未交付或缺标签记入 `final.undecided`。有未决、退化、未证实改善或与声明的带教输入重合时保留基线。省略 `final_labels` 时仅比较首稿决定。验证见 `tests/test_workflow_production_lead.py`。

`reading_composition` 在起草和局部替换时共用冻结的原文定位规则。`goal_conversation.reading_contrasts` 从已保留的评审往来重建读者输入和各稿，按内容去重，排除评语和轮次标签。

`goal_conversation` 用实际工具 ID 回传选区退回原因，标明是作者有异议还是编辑器拒绝写入。新版阅读任务的 `repaired` 只统计至少有一次正文变更的样本，仍可能未放行。

新任务冻结 `inline_quotes=1`。`reading_composition.py` 在未编号的可见原文内定位 `<q>原话</q>`。每条引文须唯一且连续，`quote_version=2` 起允许同段的多个完整句子。发生歧义时，`ReadingQuoteConflict` 最多提供四种可逐字定位的扩选方式，由作者选择。没有圈选引文的工作笔记可触发取证，不能直接交付。验证见 `tests/test_passage_revision.py`。

可选的作者局部定稿由 `reading_draft.py` 按草稿中的编号合并，不拆开引文。合并后交回 `render_passages` 定位。从 `quote_version=3` 起，作者已引用表格行，再引用其中的整数时，较长数字中的子串不算另一个完整数值。要求原文中这个整数只有一处完整匹配、占据整个单元格，且有已核实的引文覆盖。两处相同的整数仍然退回作者。验证另见 `tests/test_workflow_production_lead.py`。

从 `quote_version=4` 起，若作者把原文中的单个换行写成了空格，逐字匹配失败后，仅在唯一定位时还原原文换行及偏移。新建自适应阅读任务使用 `quote_version=5`，还可识别英文单词在 PDF 行末的断词。引文 `corpus` 可定位到 `cor-\npus`，`pre-training` 可定位到 `pre-\ntraining`。回填时一律保留原文中的连字符、换行和偏移。行内连字符、遗漏的单词或标点不能用断词解释。

部分引文跨行时，程序临时拼合相邻片段，复用句子切分器核对是否同句，保留原有行号和句子编号。遇到段落间隔、制表符、连续空格对齐的表格或真实句界，不按同句软换行处理。完整句的引用规则不变。验证见 `tests/test_passage_revision.py`。

`GoalConversation.messages` 只在跨题阅读历史中隔离候选经验和评审内部推理，同题复核继续使用原始记录。`passage_revision` 遇到关联返修原样交回或重复相邻保护句时，把可唯一定位的冲突一次交还领导，修改要么全部生效，要么保留原稿。

`passage_revision.apply_passage` 仅在新阅读任务明确启用时转交成功修改附带的原作者意见。`goal_conversation` 把该意见和实际应用的改动分开，原样保留在对应工具回执中。作者的普通旁白不参与核查。

旧版配方冻结 `literal_brackets=1`，允许引文中出现一层配对的方括号，例如 `[S2|the [MASK] token]`。嵌套来源指令、未闭合标签和找不到的片段仍需重选。起草、定稿和选区返修采用同一规则。验证见 `tests/test_passage_revision.py`。

阅读工具 V7 的 `[S2|逐字片段]` 只在第二句内查找。精确查找失败后可以对照直弯引号、去掉片段两端的省略号再定位，始终回填原文切片。重叠匹配、跨句拼接与内部省略不能靠近似匹配通过。只替换标记，保留短引文之后的正文。无法定位时 `ReadingPhraseError` 携带所选句和原始标记，定稿和返修共用定位逻辑。旧版整句标记照常使用。

`production_goal.py` 把阅读题的证据行和读者可见范围分开。`lines` 是主证据，`support` 补充同一文件的其他证据行，`window` 可扩大主单元的可见范围。`reading_composition.py` 只在实际交付的选段内查找原文。V1 解析起止锚点，V2 按序号区分重复句。偏移从零开始，右端不含。引文只展开一次，文档中的编号不会触发递归替换。新任务冻结 `segmenter` 并保存引文目录摘要。pySBD 分句后逐行拼回，若内容有差异，对该行使用原分句函数。没有 `segmenter` 的旧任务始终使用原分句函数。验证见 `tests/test_workflow_production_lead.py` 和 `tests/test_passage_revision.py`。

`teacher_readback.py` 为可选的独立判断模式定义开稿与冲突重交。开稿依据只供编辑对照。重交按原序号恢复对应字段，缺号、重复和越界都不应用，合并后依旧校验全部改动。重叠区间两端都标为冲突。定位信息仅供核实，不能自动改稿。见 `tests/test_source_draft_editing.py`。

`native_text_checks.py` 复用原生推导与答复的交付检查。`learner_view` 在作者会话末尾与用户可见对话完全相符时才能统计额外示范。它只标出稿件里已经引用、与私有指令重合且不在对话或证据中的文字。重合仅供核实归属，不自动判错。行为验证见 `tests/test_source_draft_editing.py`。

`teacher_readback.py` 定义主编工具协议。原文定位失败时，`_quote_conflicts` 仅提供核对位置，重交后仍须逐字唯一匹配。`channel_edits.py` 将推导和答复作为一组局部修改校验，按更新后的偏移合并相邻改动，生成回读窗口。`production_lead.py` 分开记录编辑决定、独立末答核验和交付状态，供同一路线的后续任务使用。覆盖见 `tests/test_source_draft_editing.py` 和 `tests/test_workflow_production_lead.py`。

`passage_revision.py` 负责从当前回答选择局部编辑范围。阅读任务的主选区和关联原句使用 `replace_channels` 与 `knowledge_reasoning_editor.py` 的原子替换校验。任一选区有歧义、重叠或覆盖整栏时不交付部分修改。作者提交的替换只是一份新候选。实际工具调用和会话恢复见 `OptimizeNativeSft` 与 `CheckpointedDialogueAdapter`。验证见 `tests/test_passage_revision.py`。

`goal_conversation.py` 冻结带教轮次，从领导的逐题决定和异常事件重建任务对话。新目标用 `tool_history=1` 启用 `review_history_messages`，同题返修与跨题恢复共用原始的领导请求、工具调用和回执。独立盲检只向领导提供核验结果。容量不足时按整题移出上下文，原收据仍可回查。已冻结的旧目标沿用原有历史与摘要。参见[连续带教](../../../../docs/architecture/agent-scheduling.md#在同一个目标里连续带教)。

`production_goal.py` 解析可选目标，冻结任务配置，将指导员选中的条件绑定到原文行号。未来的对话规划只提供追问意图。目标动作和近期结果由 `production_lead.LeadProgress` 从各批收据重建。

`production_lead.py` 判断当前正文是否可以提前审核，整理公开算式差异和可试用的核查方向。覆盖统计与复用规则见[跨节点生产调度](../README.md#跨节点生产调度)。

新建 `/goal +cite` 任务冻结 `reading_composition.attention_version=2`。经局部修订、复审放行且交付内容有变化的阅读题，只向下一次阅读起草传递核对方向，用原评审响应的 SHA-256 追溯来源。知识题、多轮和 CoT 投影不消耗这条提醒。按顺序记录下一份阅读 SFT 时更新提醒，已起草但未进入评审的失败稿也会使旧提醒失效。并行起草沿用各自开始时的进度。恢复时从已提交记录重建，旧配方仍从最近四条评审中查找。验证见 `tests/test_workflow_production_lead.py`。

新建 `/goal` 的 `calculator=2` 在首稿与每次返稿调用 `draft_calculations.py`。输入为 `review_document` 的逐轮原文。单个可判定的比较式紧接“不成立”或“并不成立”时按整句判断；不据此反转连等式或未解析的比较。既有任务沿用 V1。用 `draft_calculations(turns, version=2)` 取得每项原文位置、R/A 编号、计算值和状态。普通算式和 TeX 共用教学计算器的有界有理数运算，`clock_calculations.py` 另核对时刻加减和表格中相邻两行的显式分钟变化。不会执行稿件中的代码。

`calculator_context` 把统计与差异发给本次完整稿的领导，独立末答核验和训练消息不带这些内容。相等、不等、舍入、近似、仅求值、歧义、未解析分开计数。算式中的反例和试算仍需回看上下文。符号推导、跨单位换算、没有写成算式的口头断言不能据此判定。旧任务继续使用原有正文预警。回归见 `tests/test_tutor_calculation.py` 和 `tests/test_workflow_production_lead.py`。

`tutor_calibration.review_feedback_scores` 单独统计评语自身的错误，区分已证实、影响返修、存在歧义和未核查。会话式评审按原句和调用序号定位发言角色。每题合并已确认的证据，供后续调教选择。

`tutor_calibration.paired_review_scores` 按题号和原标签比较两次首错判断，分列新增命中、损失命中和正确稿保留变化。未决不计命中。

`tutor_assessment.py` 负责核对末答、定位原句和读取首错位置。`tutor_calibration.py` 依据独立标签统计首错及返修方向。未标注的稿件没有正负奖励。[使用与验证](../README.md#证据核查与返修验收)。

`tutor_work_unit.TutorWorkUnit` 保存单题稿次、质疑依据、负责人追问和可用动作。每次决定绑定当前稿的调用序号。调用与落盘由外层负责。

`tutor_math_evidence.py` 复用有界计算器，对正式数学解答中的完整数值关系定位矛盾，保留原文偏移。变量、引述、混合数和反证需要结合上下文判断。`tutor_corrections.py` 负责首稿与返修稿共同的数值题训练准入，原生推理与正文保持同稿。验证见 `tests/test_tutor_calculation.py`、`tests/test_tutor_dialogue.py`。

`tutor_corrections.py` 核对文本教师返修稿的数值结论、显式等式、指令来源与循环。复用 `guided_training_targets.py` 的纠错输入和单助手训练目标，收到的反馈与错稿只作输入。比值题需按题目指定的次序核实分子和分母，具名量只采纳正文可唯一定位的符号定义。独立展示的算式若紧接明确否定且可在前稿定位，按纠错引用处理。`tutor_calculation.py` 另核对普通 Markdown 表格末行的数值列合计，按各项与总数显示精度计算舍入误差范围。验证见 `tests/test_tutor_calculation.py`、`tests/test_tutor_dialogue.py`、`tests/test_guided_solver_delivery.py`。

`tutor_reasoning_edits.py` 为纯文字数学课例预览可定位的开场引语。候选沿用 `knowledge_reasoning_editor.py` 的局部范围与摘要校验，单独标明程序操作来源。入口 `lib.bootstrap.tutor_dialogue.preview_tutor_reasoning_edit` 先回放原教师和审查收据，随后只读派生。回归见 `tests/test_tutor_dialogue.py` 和 `tests/test_knowledge_reasoning_editor.py`。

`paper_evidence.py` 对已认证的论文识别收据做自动筛选。`assess_text_agreement` 用独立的 PDF 字符流和含分词的版面文字核对视觉稿。只有同一篇论文中能找到唯一完整拼写且符合 PDF 断词标记时才合并跨行单词。`assess_transcription` 另核对清晰度、实测编码网格和校订状态。公式、上下标或字形无法核实的区域保留待复核。回归见 `tests/test_paper_evidence.py`。

`paper_table.py` 只判断单行单元格且无空缺的平表。双稿校订后，`assess_table_agreement` 用 PDF 字框的行基线与跨行列间空隙划格，核对 PDFium 字符顺序，再通过 `pylatexenc` 解析字面表格并逐格对照文字和粗体。未验证边框或划线。无法独立确定的字重、列位置、数学结构或命令均留待复核。回归见 `tests/test_paper_table.py`。

`native_answer_examples.py` 为启用示范的新配方冻结第 4 版知识与阅读练习，按原生或结构化回答协议选择。旧版快照原样恢复。追问者单独学习延续、改口和停止。偏好作者的示范由 `preference_examples.py` 按任务设计选取，评审员不读取作者练习。

`repository_evolution.py` 决定同题探索范围和完整补丁的交付优先级，按新题的配对结果判断是否采用经验。`repository_trajectory.py` 将修订、公开核查与撤回记录投影成无源码的对照证据。验证见 `tests/test_repository_evolution.py` 和 `tests/test_repository_trajectory.py`。

`RepositoryHistory` 在内存中保存编辑分支、按代码摘要区分的回归结果和保留断言，恢复指定版时重放该分支编辑并校验摘要。断言执行由应用层调用隔离环境。

`cli_repository.py` 管理仓库内存副本、源码编辑边界、补丁和多组验收证据。超时、跳过及测试数量异常不会被视为完整通过。

`agent_execution.py` 管理本地自主执行的调用上限，按角色和工具记录统计本次轨迹。它不读取 SFT 对话设置，也不把工具回执计作用户发言。查看[长程执行轨迹](../../../../docs/architecture/cli-sandbox.md#查看长程执行轨迹)。

`cli_delivery.py` 对照提交摘要、旧功能与扩展用例、固定负载、接口声明和静态检查，给出具体未通过项。它不访问运行环境，也不代替语义审查。

`cli_exercises.py` 定义独立的小型维护项目和可执行行为用例。公开检查、隐藏验收、经审阅的固定实现和候选补丁分别维护。新增题目时核对动作表与适用后端，参见 [CLI 代码练习](../../../../docs/architecture/cli-sandbox.md)。

`maintenance_project(task, source)` 在初版验收后为接手者创建独立项目。新增需求分别是分页快照、同名文件汇总、可配置的成功返回码。初版不包含这些需求。接手项目仅在 Linux 离线容器中运行，前后对照使用原调用方式，新增能力另有四项公开测试和两项隐藏测试。原功能仍需用原项目独立验收。

`maintenance_metrics.py` 描述代码行与顶层函数变化。`maintenance_workloads.py` 定义交付后使用的固定输入和预期结果。两者均不调用模型，也不对代码可维护性打总分。

`cli_trajectory.py` 从已归一的会话中提取终端调用和观察。对外入口是 `workflows.api.inspect_cli_trajectory`。调用 ID 决定配对，参数和用户轮次决定能否关联复查。退出状态、日志行号和交付情况分别记录。默认编辑器能把唯一一次局部编辑指向更早的操作轮，发包只包含该轮之前的证据与该轮原响应。回归见 `tests/test_agent_trajectory_optimization.py`。

`visual_revision.py` 核对稿件、视角、测量项目与口径是否可比。只有像素变化且有具体依据的对照才能用于提炼。

`agent_edit_replay.py` 的 `replay_agent_edits(unit)` 接受已记录的 OpenCode 对话。每个目标文件需要完整的带行号首读和末读。它在内存中按原顺序精确替换，核对沿途的局部读回，记录后续改动覆盖的早期编辑，再从首读重新应用精简后的独立改动。调用 ID 和消息位置可回查原稿。任一目标缺证、替换不唯一或读回冲突时，整组不提供补丁。

`matched` 仅表示按 LF 拼接的可见行一致，不证明原字节、末尾换行或功能正确。路径只是标识符。工具回执、外部命令和未覆盖的文件操作仍属历史证据，不执行其中的代码，也不把被覆盖的草稿直接判错。回归见 `tests/test_agent_edit_replay.py`。

`agent_trajectory_optimization.py` 按工具调用 ID 对齐真实历史。仅在路径、顺序和连续行都相符时标注 OpenCode 修改读回。此标注不证明工具成功。`agent_visual_guide.py` 校验当前交付、画面建议和使用轮次，SVG 文字节点只代表源文件内容。回归见 `tests/test_agent_trajectory_optimization.py`。

`qa_learning_goal_routing.py` 通过新配方的 `reading_excerpt_policy_version=1` 统一纯资料问答和混合路由的阅读分支。首轮指导员可以从已认证的原文选段。之后的回答、追问和审查只能依据实际用户消息中的节选和已发生的对话，不能从原文包、私有写作意图或旧引导补全条件。保留原始合同与材料用于认证，重答时复用原路由、节选和摘要。知识应用、人工固定输入及未带新版本的旧配方沿用原路径。回归见 `tests/test_native_answer_examples.py` 和 `tests/test_planned_sft_reanswer.py`。

`knowledge_edit_scope.py` 复用正文和指令来源检查，针对可定位的引用引导语限定局部补丁范围。对比替换前后保留下来的文字，拒绝改变事实、数值、条件和未命中段落的编辑。无法安全修改就留待复核，不据此判断事实正确。原作者续接允许多轮请求使用当时已有的纯正文历史，不补造历史推理。当前回复仍须具备完整推理和答案。

``native_answer_examples.py`` 选择新建原生任务的首稿示范和逐轮审计投影。``reasoning_bank.py`` 区分孤立的状态标签与实际反馈。仅有标签时不会赋予它已验事实的含义。

`guided_protocol_versions.py` 定义每个披露协议支持的行为。生成请求、核对历史收据和训练导出共用这些版本集合，恢复冻结任务时采用任务清单指定的协议。

4.10.3 的 `guided_local_steps.py` 从已发布的签发操作和题面原文构造局部校验。当前支持中英文二进制改位、相同或不同的两位真值表，以及指定试算项目的工时总和与更新上限的比较。项目工时取自题面三元组的工时列。规则只核对本轮提交的值，保留完整解释原文及核实值的位置，独立推导能力仍需另行判断。未知操作使用普通学生回合。回归在 `tests/test_guided_local_steps.py`。

`guided_calculation_plan.py` 拥有 4.10.0 的 `guided-calculation-plan/v1` 领域合同。输入边界根据外部冻结的可信收据绑定原题、来源解和全部带单位的步骤，复算原解算式，核对每个运算数的来源和完整依赖。只有前置步骤全部核验后，当前任务才可发布对应的局部运算。量和单位的语义由来源核验方负责。入口与可运行数据见[配置示例](../../../../configs/README.md#已核验算术步骤)。回归见 `tests/test_guided_calculation_plan.py`。

`guided_plan_authoring.py` 将来源方给出的角色、单位、引文和上游步骤转成带原文跨度的待核候选，复用相同的运算、依赖与键值核验。批量入口 `python -m lib.guided_plan_candidates` 按行输出候选及未能定位的记录。示例和独立签发过程见[批量准备说明](../../../../configs/README.md#从原文引文批量准备计划)。

`guided_quantity_scope.py` 在披露教学 4.9.1 中检查英文解答或教师提示里的显式容量等量断言。它回定位原稿中的容量、页数或像素数。缺少每页字节数时记录待核证据；题面明确给出换算关系或原稿在同句给出假设时，逐项复算。学生稿、公开提示及正式答复共用该规则。题面引文、被否定的说法和超出该语法的单位关系留给原有语义审查。

`guided_training_targets.py` 持有披露式教学 4.9.1 的单助手轮训练投影。独立解题与修正题按审核保留段回查原稿字符跨度，完整解示范复用已冻结的参考解验证收据。归档和导出适配器核对请求回执，完整轨迹继续用于复核。训练文件和各目标的定义见[本地训练验证](../../../../docs/local-training-validation.md)。

披露教学 4.8 通过 `verified_stage` 区分可定位的学生进展和已经发布的指导。审查标注末答错误时，前面的步骤只有已获确认、能根据原题完整陈述核对、或经程序另行验算，才作为已证事实传给后续角色。审查支持的具体方法另存原文、题面引文和位置。比较不同轮次时，核对新增事实或方法所依据的题面位置；同一依据上的改述留待判断。案例保留原始学生稿、私人评语和审查锚点，方便追查错误归属。

4.7.1 的教师题面引文优先匹配提交的原文。若外层双引号仅用于排版，`guided_disclosure_text.py` 取内层的唯一逐字位置，保留提交文本和原题字符范围供核查。否定词、运算符或数值发生变化时，仍须重新定位证据。

`native_prefix_feedback.py` 持有原生返工 v8 的纯合同：认证已有评审出处、原推理前缀及一次新增原生响应，重建消息、合并正文和收据。`native_feedback_guidance_version` 仅对全部活动原生作者均固定到官方 DeepSeek Chat 的新任务选择 v8，其他配置保持 v7。真实工具历史不删减，不伪造工具或用户发言；前缀来自原响应，新增片段来自本次响应，完成不认证语义质量。

`agent_trajectory_optimization.py` 持有免重放的已记录轨迹编辑合同 v1：校验角色、调用/观察配对和完整结束，接受合法空 system、工具调用助手的 null 正文及完整长观察；不调用工具，不使用旧 80k/训练文本过滤来判来源质量。严格提交只能编辑选定助手的 CoT 局部位置，已有推理复用原子局部替换；缺失只在显式 fill_missing 时补写。原调用、参数、观察、顺序、工具定义和最终答案由程序保留并重新绑定摘要；流程建议仅为 requires_verification，来源结果及语义质量保持 unknown/not_assessed。旧冻结重放路线不迁移。验证：`tests/test_agent_trajectory_optimization.py`。

`qa_learning_goal_routing.py` 为显式 `qa_director.learning_goal_mix` v1 按冻结运行种子与候选 ID 选择知识应用或资料阅读，默认阅读概率为 0.2，允许 0–1。它是逐题哈希采样，不是批次配额；实际资料不可用时显式退回知识应用，不伪造可见原文或追加检索。指导员请求前保存具体目标及收据，既有题型、逐字资料校验、角色和导出规则据此执行。消费者只接受匹配的宿主收据覆盖运行目标；无策略的历史任务不变。固定任务返工保留认证父策略与种子，不同父种子的混合返工须拆分；不重新抽取目标。验证：`tests/test_director_learning_goals.py` 及原生上下文、知识表达与评审回归。

`knowledge_reasoning_editor.py` 定义专用知识推理编辑合同：只接收一次严格工具提交，以原文中的唯一、不重叠字面位置原子组装派生文本。可保留原文或在报告内容问题时应用安全局部编辑；问题引文定位原推理或调用方给定的固定答案，但不编辑答案，不把格式有效或引用改写当作事实修复、质量通过。收据绑定原始、派生文本及可选固定答案的摘要，完整原生响应由调用方另行保留。没有必填论证图、长度目标或独立评审调用。验证：`tests/test_knowledge_reasoning_editor.py`。

编辑协议 v2 使用程序从完整原文计算的段落 ID 与位置，工具只提交选定 ID 的替换文本，不要求模型复制长段原文。重复内容有各自 ID；空行、换行分隔及未编辑段落由程序逐字保留，未知、跨原稿或重复 ID 拒绝，不进行模糊匹配。v1 字面替换合同继续保留，两版派生文本均不冒充原生响应或质量通过。

`apply_local_edits` 是显式选择的 v3 局部应用合同，复用一次 v1 严格提交和位置校验；单处整稿替换、拆成多处后覆盖全部原文文字或数字的替换均拒绝，空白和标点间隙不能冒充保留了原稿。分散在各句中的局部编辑仍可应用，不设字数、比例或编辑次数限制。v3 收据标记 `atomic_local_replacements`；覆盖检查不证明语义忠实，内容问题仍保留待修状态。既有 v1/v2 冻结回放不改用此入口，拒绝不触发重新生成、重试或评审。

段落工具和 `apply_segment_edits` 可配对指定 `compact_deleted_paragraphs=True`，显式使用 v4 删除规则。单段或连续多段删除后，剩余段落之间只保留一处原始分隔。保留原稿首尾空白、未受影响的段落边界和段落内换行。冻结的 v2 回放继续保留每个旧分隔。v4 收据绑定实际派生正文及固定答案，是否保留了完整推导由调用方核对。验证见 `tests/test_knowledge_reasoning_editor.py`。

`prepare_self_edit_messages` 保留完整原请求前缀，追加真实完成的助手响应（含全部原生推理）与一条应用 system 编辑要求，不伪造用户轮次或工具调用。历史助手缺少原生推理时拒绝续接，不填造空字段。其收据只绑定消息和通道摘要，不认证模型账号、缓存命中或内容质量；真实作者认证仍由运行适配器承担。

`native_cot.native_context_contract` 只在新冻结的上下文协议 1 下投影生成用途：复用知识表达的既有适用条件，从配方目标与当前问答类型取有限枚举；真实选段范围优先，未知保持未知。它不分类用户措辞、不包含教师正文，也不产生评审决定。行为规则由原生节点的可编辑提示词持有。

`reasoning_bank.py` 的同次评审累积版本合同认证原通用经验的原文与摘要；精确采用时保留这份基线，新增 Memory Items 仍单独进入既有检索。无累积标记的历史版本沿用原投影规则，不回写旧任务或旧版本。

`native_sft_optimization.py` 将首稿投影为原问题、原合同和认证资料范围，供一次后续原生回答使用；首稿答案和私有推理仅留在审计归档，不成为该请求的种子。跨域调用使用 `contracts.py` 的纯投影合同，执行与模型绑定仍由应用及基础设施负责。

`dialogue_style_context.py` 定义通用及五类粗粒度交流上下文、冻结目录、短卡片与精确消息认证。按当前交流选择，可组合且不继承永久用户标签；不分类知识领域。规则为纯数据投影，不读模型、文件或向量库。实际使用及兼容边界见 [上下文说明](../../../../docs/dialogue-style-contexts.md)。

`planned_sft_reanswer.py` 定义固定任务重答的纯规则：只移除父版确切注入的公开经验，保留用户原话与实际历史；绑定问题、任务合同、资料范围及新旧经验摘要。它不读父文件、不加载模型、不把新生成或策略交付当成独立质量证明。

新建重答子任务可按已选候选 ID 冻结操作者的逐条临时指令，通过既有作者 system 通道执行；它们不改用户发言、资料范围、原任务合同或长期经验。创建边界一次校验归属与正文，未指定候选不继承别条指令；旧任务和空配置保持原合同。重答收据另存指令原文、来源及摘要，任务身份校验仍独立成立。验证：`tests/test_planned_sft_task_instructions.py`、`tests/test_planned_sft_reanswer.py`。

`node_control_text.py` 固定 SFT、多轮、CoT 的规则归属，校验节点配置并把已冻结配置附到
相应节点记录；通过 datasets 的纯合同复用字面规则，不复制匹配器、不改写推理。
原生 SFT 的 CoT 投影继承 SFT 作者配置。验证：`tests/test_node_control_text.py`。

`generation_control.py` 将已知回答请求收据投影为 `generation_controls.version=1` 的逐助手索引映射。只记录有真实来源的轮次，历史缺失项不继承末轮档位；消息正文、原生推理和既有内容摘要不因此改写。

工具续写会把多次请求的原生思考合并到同一训练目标；仅当全部来源收据的 canonical 档位一致时才标记该目标。不同档位或来源缺失标为 `generation_control_scope` 的 `mixed` / `partial`，各调用收据和完整思考仍留在原始回执中。v7 单次原生重答使用本次实际档位。

`review_guidance.py` 持有 v7 公开注意事项合同：在实际 user 后追加 system 提醒，原作者重新生成完整原生响应。原稿和已有反馈归档；提醒进入训练上下文。原请求、提醒、响应及导出上下文通过收据一致性认证。`restore_review_guidance_session` 仅从完整认证的旧工具返工收据恢复待答原始会话；当前候选仍绑定父响应，完整父收据归档，缺可信原始上下文就拒绝，不靠裁掉工具历史凑请求。公开提醒的自然转述不算私有规则泄露，但不扩大资料范围或证明审查意见正确。验证见 `test_review_guidance_protocol.py`、`test_review_guidance_generation.py`、`test_public_review_guidance_surface.py`。

反馈指导 v5/v6 是显式试验版本，保存完整请求、原生推理与父回执；v6 将约束集中到业务依赖、资料范围与实际证据。真实两条复跑改善了节选范围，但内部旁白和旧篇幅设定仍会出现，推理消耗上升，不能标为已解决或默认启用。这两次试验未升级为默认；v1–v6 文本原样保留，新任务改用公开注意事项 v7。

`native_feedback_provenance.py` 提供纯函数 `authenticate_native_feedback_receipt`，统一验证完整响应、真实工具配对、观察正文、请求历史、父摘要和嵌套复用谱系。它返回原会话与实际续接会话，不猜补通道；不访问磁盘或认证持久存储来源，也不作质量判断。来源文件/检查点及当前模型身份仍由调用者与适配器确认。多轮的 `_recorded_feedback_author` 复用它并检查展示记录与实际响应一致。

`reused_delivered_feedback` 收据保留完整父回执及其摘要；本次 `reasoning_segments` 仅包含本次真实上游输出，父回执中的读工具思考、旧末答和全部原生通道另存完整，不能把它们删去或冒充本次生成。普通返工、复用返工与再次认证共享这一合同。验证：三个 native feedback/adapter/dialogue 测试文件。

历史 `native_feedback_guidance_version=4`。它继承 v3 的来源和引文定位，增加 `delivery`：产物替换受审助手轮，评语仍是审查员观察，应用修改不算用户新发言；正式答案不叙述私有编辑事件。引导按任务充分展开，取消默认篇幅目标，保留用户明确格式、必要纠错解释及提示词/API 作品。旧 v1–v3 指令和观察逐字不变，版本仍纳入请求身份；不增加模型回合或质量豁免。

`native_feedback_guidance_version=3` 将应用发起返工、审查员意见、受审助手和实际最后 user 发言分别标明。程序给每条引文附上原始 `reasoning_content`／`content` 的精确位置与邻近原文；该定位只证明引文存在，不证明审查结论正确。旧 v1/v2 观察与指令不变，原始消息和推理不改写。验证：`test_native_feedback_continuation.py`、`test_native_dialogue_continuation.py`。

历史 `native_feedback_guidance_version=2` 保留第一人称反思建议的工具来源及原文；引导按具体问题自然转折，不强制固定开头。`native_dialogue_continuation_input` 在 v2/v3/v4 收集父候选已绑定的 `judge.reason` 或 `review_repair.verdict.reason`，与人工修正意见分开保留来源；旧评语不自动改写，未绑定或过期评语不进入反馈。该来源绑定不证明评语为真，不改变训练资格。

再次返工时，`native_dialogue_continuation.py` 从完整工具反馈收据核对候选展示、全部新原生片段、真实末回合、准确作者会话及父会话摘要。核对后才选择真实最后 assistant；原稿与展示合并推理仍完整保存。旧收据缺少准确续接会话时明确停止，不能由展示消息猜补。此认证不增加质量判定或扩展诊断续跑范围。

`native_feedback.py` 约定 `read_review_feedback` 的只读反馈工具及原生回合边界。意见必须逐字绑定原推理或原答案，已确认、证据不足和误判的分类均作为待核对观察，不附带替代答案或质量通过。原作者历史缺失原生字段时不猜补；反馈正文保持工具角色，工具调用 ID 来自真实作者回合。此模块只处理纯合同，不读取记录或调用模型；作者和父版本认证由适配器／既有返工入口负责。验证：`tests/test_native_feedback_continuation.py`。

`open_dialogue_routing.py` 只在明确冻结 `open_dialogue_routing_version=1` 与 `open_dialogue_question_mode=auto` 时，将没有附加资料、工具或人工参考答案的合成开放场景交给指导员直接生成用户发言。`separated` 强制保留独立发问，缺少版本标记完全沿用旧开关；文档等来源保留既有分离策略。回执说明实际路由，不表示问题或回答质量通过。验证见 `test_open_dialogue_routing.py`。

`native_dialogue_continuation.py` 区分首轮原生失败与不支持的中途状态，核对原首问、资料和指导员契约，产生复用摘要。只检查已有记录，不读取父任务、不调用模型；父版本认证仍由 review 显式返工入口负责。通过 `contracts.py` 发布路由判断，应用层保留完整旧稿。

同文件的 `native_dialogue_progress_blocker` 仅识别可保留作诊断历史的完整开放场景原生响应：现有定位证据只能包含推理中的 `unsupported_runtime_setting`，答案交付、消息角色、原文摘要和资料范围均须完整。未知引用、缺失／截断、工具或其它问题仍停止。返回值始终带 `training_eligible=false`；它不消除旧问题或判定答案正确。`DialogueProgress.release_blockers` 暂存各轮已知拒绝，不能与实际生成进度混同。验证见 `test_native_dialogue_continuation.py`。

`native_dialogue_progress_version=2` 仅对显式诊断续跑使用完整响应判定：两通道、实际角色序列、消息与正文摘要、零私有来源收据和交付检查必须成立。既有训练表面、指令引用或模型评审的质量问题不改变进度，但全部保留为入库阻断；不按某个表达或关键词重新解释原判定。未知错误、缺失／截断、工具、角色或资料范围异常仍停止。普通生成和冻结 v1 继续原有狭窄判定。

`dialogue_constraints.py` 在冻结 `dialogue_constraint_provenance_version=1` 的续轮请求中提供实际 user 消息索引。指导员同次选择 `user_constraint_refs`，程序将对应完整用户原话投影为 `active_constraints`，保存位置、内容摘要与历史摘要。助手来源、未知/重复索引和模型自行填写约束均拒绝；计划中的下一句尚未发生，不能提前成为来源。完整原话保留引用、否定与条件，但来源收据不证明用户认可引语或整份状态的语义正确。旧版本继续原合同；不增加模型调用。验证见 `tests/test_dialogue_constraint_sources.py`。

`native_cot.py` 的 `native_instruction_scope_version=1` 对原生输出中的执行引用逐次记录作用对象：明确构造或传送的外部提示词为 `task_artifact`；公开规则引文需能定位实际 system 来源，数值篇幅要求需有真实用户／system 指令。明确自称遵守内部规则、私有执行字段与无依据数值元叙述仍阻断；来源未决单列 `native_instruction_reference_unresolved`，不冒充已确认泄露。只判断局部可观察引用，不认证整条语义质量，不因出现 API 或技术词豁免整段。无标记的冻结任务完全沿用旧校验；完整原生推理及逐字符证据均保留。验证：`test_native_instruction_scope.py`。

新任务冻结 `native_instruction_scope_version=2`。用户原话中有业务系统的数量记录时，逐处核对 `System says` 后的数量和对象，记录 `task_observation` 及用户原文位置。判定只说明该句有可见来源，正确性仍由后续评审判断。系统命令、孤立数字和其他角色的猜测不能凭数字相同获得豁免。版本 1 及无标记的冻结记录保持原判。

`dialogue_context.py` 在显式冻结 `dialogue_context_scope_version=1` 的任务中投影回答者上下文。仅 `kind=brief`、`synthetic=True` 且非人工资料的私有场景不进入回答知识；实际用户消息、公开资料片段和用户配置规则保留。创作简报、场景条件与指导员草稿仍供指导和审计使用，不替用户确认个人资源。文档、人工作品资料、导入对话及无版本标记的旧任务不变。投影是纯规则，由原生回答用例及普通回答请求适配器共用，不请求额外模型。

`native_generation.py` 判定冻结的原生 SFT／多轮路线，并将已有 SFT 推理原文投影为 CoT 格式。投影不请求模型、不新增评审结论，保留消息、状态与来源记录；缺失最终推理或答案仍隔离。该规则通过 `contracts.py` 供批次和评审域复用。

新建原生 SFT 同时选择 CoT 格式时，若还显式提交了独立 `cot` 配置，`validate_new_native_generation_route` 在任务落盘前拒绝冲突，不能静默丢弃旧 CoT 要求。未提交独立配置的 SFT+CoT 仍仅投影，旧冻结配方不受此创建校验影响。

同文件 `normalize_new_reading_generation` 只在新建任务边界，将旧资料阅读草稿转成标准指导员 `document_reading` + 原生多轮；保留风格、配置规则和阅读类型权重，闭卷权重归零。既有冻结任务不调用此归一化。原有 `reading_scene/user/answer` 自定义提示词存档于新配方但不执行；迁移收据列出这些不生效的旧 ID。

`dialogue_creation.py` 只决定新建任务的指导员要求：新设计 SFT、多轮及依赖问答的偏好/CoT 需要指导员，完整记录对话、CPT-only 与返工例外。`prepare_new_dialogue_director` 保留已配置规则，为必需但未开启的步骤补上默认分离问答配置；不参与已有配方的执行和恢复。固定来源的分类由基础设施提供，领域规则不读文件。验证见 `test_workflow_clean_sources.py` 的创建与来源分类用例。

`imported_reasoning.py` 投影输入推理处理收据，并通过 `contracts.py` 发布纯规则 `retire_imported_reasoning`。逐助手消息区分原有、缺失和合成解释；修剪或修订实际改变训练正文时，完整原收据保留为 `input_only`，已有新输出来源不被覆盖。仅评分、正文未变及无导入收据的历史记录保持原合同。CoT 提取按最后助手消息确定来源，不把前面轮次的合成标记套到原有最终推理。收据不进入训练字段。验证：`test_imported_reasoning_provenance.py`。

`conversation_reasoning.py` 定义导入会话的可选策略：保留、仅补缺失、排除缺失。v1 直接按答案补写，v2 经提示提炼后隔离当前答案。逐助手回合统计覆盖，以原消息摘要和可见前缀范围记录来源；无效提示、不足标记及长答案／工具载荷的整段照搬被拒绝。字面复制检查不证明没有语义暗示，提示与合成解释均非质量通过。配置缺省维持旧任务行为，原始来源和训练字段不变。验证见 `tests/test_conversation_reasoning_policy.py`。

经验提案允许没有新规则（`rules=[]`），以合并后的风格概述保留当前意图；没有新证据不强迫模型凑经验。该合同不会把候选升级为通过，已有规则仍逐条认证原句。验证见 `test_experience_evolution.py`。

`public_experience.py` 提供“简洁全面 · 初始 v1”和已冻结经验的投影。新任务显式保存 `native_experience_version=1`；原生 CoT 的经验成为实际 learner system 消息并随 question 导出，阅读对话将推理经验与规则、资料一同导出，场景和用户经验只进入各自私有角色。没有标记的旧任务不追加经验。

同文件 `without_injected_public_experience` 只为用户发言者投影公开轮次：首条 system 必须与该运行冻结的原生经验消息完整匹配，才从投影中移除。它复用既有经验包装，不按标签猜测、不删除未知 system；训练历史、回答上下文与原生推理原样保留。通过 `contracts.py` 供指导员适配器调用，随后继续严格检查角色顺序。验证见 `test_separated_dialogue_generation.py`。

`public_experience_provenance` 复用相同的完整匹配，且只在 `dialogue_context_scope_version=1` 时提供公开经验来源回执。回执绑定首条消息的位置与摘要，说明其是随训练对话导出的冻结 system 输入，不授予内容正确性或安全性通过。改写、额外字段、错位和未知 system 都不认证；整段评审仍读取完整消息并作独立判断。

`experience_evolution.py` 定义有适用条件与反例的少量经验提案，绑定完整来源轨迹中的逐字引文，不按错误标记自动判断样本正负。公开概述和条件规则可形成下一版紧凑经验；原始试错、来源收据与基版正文留在谱系中，不直接注入后续提示词。引文匹配只证明来源存在，提案仍是 `model_proposed_not_verified`。

生产观察同时记录结果与证据等级：成功、失败、未知及建议式放行分别保存，不因入库就
推定正确；模型意见与程序／人工确认也分别标明。没有原生推理的记录不补造推理字段。
观察本身不是新经验版本，只有显式批次提案通过原引用合同后才产生待验证版本。

阅读会话的用户模拟协议 2 只传私有故事和真实对话，避免全文论文使求助者退化为答题专家；规划者和回答者仍读取各自授权的材料。旧任务缺省协议 1 保持原请求。工作流图同时直连清洗资料到阅读多轮节点，不再显示未执行的旧指导员支路。

`reading_session.py` 定义共享阅读材料、私有故事、用户角色翻转、结束信号和上下文收据。通过实际导出 system 消息与资料 SHA 确认“任务规则和资料确实可见”，不靠一个阅读标签豁免隐藏上下文。此目标允许思考讨论公开任务规则或所给资料；缺失上下文、私有制作字段、事实错误和未核验状态仍分别处理。故事是合成情景，不能当成来源事实；短句诊断不是正确率证明。

机制参考：[IBM 文档多轮对话](https://arxiv.org/abs/2409.11500) 的连续上下文与追问／澄清／纠正，[tau2 用户模拟器](https://github.com/sierra-research/tau2-bench/blob/main/src/tau2/user/user_simulator.py) 的独立场景、角色翻转与结束信号，以及 [ADK](https://adk.dev/evaluate/user-sim/) 的人物行为与目标分离。复用其机制，保留本项目检查点、调度和模型端口，未引入整套框架依赖。

`native_cot.py` 为显式冻结 `native_environment_version=1` 的原生 CoT 推导定长字段状态：当前用户回合、资料范围、未核实历史、待修订旧稿及无工具权限；不复制原话或资料，不指定思考顺序。状态只进入请求与旁路收据，旧任务缺省不追加。它同时定位原生通道中可直接观察到的执行提示复述，保留原文字符范围及证据，不删改推理；新状态标记若进入推理或答案也隔离。真实用户讨论同名术语时不按该词封禁；未命中不代表逻辑或风格合格。验证见 `test_native_joint_cot.py`。

`cot_style_transfer.py` 定义保真风格改写的原稿输入与对照收据；原答案由程序保留，缺失推理不补造，领域函数不做语义放行或 I/O。由 `GenerateCot` 调用，结果导出仍使用既有训练投影。验证见 `test_cot_style_transfer.py`。

`authored_edits.py` 定义同作者局部修改的严格工具协议。补丁绑定原候选哈希，逐项使用唯一的精确文本替换，不做模糊定位；修改在副本上原子完成，完整推理及未修改正文保留。已有 `jsonschema` 和 `prepare_authored_response` 负责合同与推理检查；该模块不执行代码、I/O、模型调用或语义放行。没有为字符串替换引入额外 Agent 框架。

`cot_finalization.py` 仅绑定草稿、定稿和内容身份，不判定语义正确，不读取存储或调用模型。可编辑的定稿要求在 `workflow.cot_generate@1.12.0`，应用用例控制两次请求。原稿旁路保存，已有训练导出字段不变。

`reasoning_styles.py` 提供可选的“审慎探索”v1 要求与人工编写短示范，借助 `contracts.py` 接入现有风格选择。它描述用户意图、角色、证据与判断变化，不声称复制任何模型私有思考，不增加模型调用或放行规则。正文按既有创建路径冻结到 `node_generation_prompts`；旧预设、混合轮换、冻结任务和导出字段保持不变。验证沿用风格冻结与节点生成回归。

默认生成中推敲的 `draft` / `revision` 采用随证据推进的探索叙述：局部猜想、具体核对与结论取舍相连，断言强度随支持程度变化；不虚构故事、强演反转或用犹豫词掩盖无依据推断。没有新增固定思考步骤、评分调用或放行条件。规则仍在节点中可编辑，已冻结任务与用户自定义内容逐字保留。验证沿用 `test_integrated_reflection.py` 和 `test_reflection_guidance_placement.py`，真实生成效果需另查原始输出。

`authored_task_contract.py` 从真实用户请求编译当前调用的资料范围和答案语言。明确只读选段时，临时投影仅包含可见选段；原资料、消息、缓存不改写。它复用既有训练正文检查，并定位严重语言错配和可核对的选段外原文引用；不能用没有这些问题冒充语义正确。通过请求适配器和生成用例接入，不调用模型，不规定推理步骤。验证见 `tests/test_authored_task_contract.py`。

`authored_submission.py` 定义严格工具的字段合同与确定性记录组装。上游不支持的长度/数组数量关键词仅从传输 Schema 移除，本地完整 Schema 与内容核查保持不变。重复字段、缺项、多次提交和未归属正文拒绝，不修补推理或认证质量。该模块无 I/O；SDK 与检查点仍在基础设施。

配方 35 的 `reflection_guidance_placement_version=1` 由 `integrated_reflection.py` 选择当前阶段的冻结要点，供请求末尾使用。新默认要点区分历史助手断言、用户约束、必要条件与可选设置，允许可核对的真实资料名引用；推理用我／用户／工具锚定身份，不提前向用户交付完整答案。它不执行字符串替换，不按人称或长度认证逻辑正确性。验证见 `tests/test_reflection_guidance_placement.py`。

默认 `task` / `revision` / `delivery` 进一步区分用户确认事实、希望采用的结论、比较设计、实际观测与归因范围；标题、比较名称和末尾总结不能恢复正文已纠正的历史断言。该区分按任务适用，不规定思考步骤，也不一概禁止有证据的因果推断。只更新新选用的默认规则，原始历史、冻结配方、自定义规则与导出字段不迁移；实际语义效果以保存的完整生成结果核对。

`continuation_basis` 是默认的 final 专用要点，在联合生成与原生答案续写中携带具体证据、单位及可选协议边界；推理前缀不能代替这些约束或被视为独立事实证据。它沿用现有阶段选择与规则冻结，不新增模型调用，也不重放全部共享要点。用户仍可编辑、保存或恢复默认模板。

`comparison_scope` 仅在比较／实验任务中适用：共享起点不证明后续配置匹配，未训练基线不具有本轮训练数据或预算，比较设计不能替代观测或归因证据。正文和 `reasoning_trace` 使用相同证据边界；这是一条可编辑生成要求，不是用关键词自动认证因果正确性的程序。

`authored_stage_contract.py` 定义配方 34 的推理撰写／答案续写交付边界：字段类型、用户引述、回答者判断和用户操作的归属。它只生成纯文本系统合同，不规定思考顺序、不处理存储或网络。验证入口是 `tests/test_authored_stage_contract.py`。

新建协议 7 的默认要点以真实 user 请求及仍有效的多轮约束为锚点，区分用户要求、待核验前提、历史助手和引文。最终交付要求使用 final 阶段规则；原生前缀续写只补充 final 专用要求，不重复全部规则。用户保存的自定义规则与冻结任务不自动追加或改写。验证见 `tests/test_integrated_reflection.py`。

默认 `perspective` / `user_words` 要点使正式推理保持回答者视角：引用影响判断的真实用户短句，说明其对理解、取舍和拟答的影响，区分用户引语、助手判断、资料作者及扮演角色。明确作用于 `reasoning` 正文；用户将执行的操作不能写成回答者自己的行动。它们参与联合生成或原生前缀写作，不另开评审，也不按代词次数放行；没有文字时不得编造引语。表达顺序和句式保持开放，最终答案继续遵守用户要求。

`generation_sources.py` 定义可选的生成中来源检索合同。仅将已认证来源的显式正文作为证据，保留精确字符范围、可用页码和行号；不将历史助手、元数据或检索排名当作事实。收据不输出质量通过判定。验证见 `tests/test_generation_source_lookup.py`。

`integrated_reflection.py` 定义协议 7 的生成中推敲。规则仅作为生成指令，按阶段选择、逐字保留自定义要求，不构造评分或“已通过”声明。收据绑定规则和输出正文，并明确 `independent_review=false`。它与协议 1–6 的独立评审语义分开；不能送入 `CheckReasoning` 冒充核验。验证：`tests/test_integrated_reflection.py`。

`review_submission_batch.py` 组合证据工作区，首轮批量提交，后续只补缺失或无效条目。有效检查、风险项、发现和裁决分别保存，逐项错误不丢弃兄弟条目。负面判断不能在修字段时变成通过；已提交条目冲突、无法定位身份的条目保留未决。合并后仍调用原有完整校验，局部有效不代表评审完成或样本可用。`validate_review_entries` / `validate_resolution_entries` 仅用于临时收集，不能用于放行。原始模型回执检查点可重放恢复，不在 Domain 增加 I/O。验证：`tests/test_review_submission_batch.py`。

`authored_trace_transport.py` 使用 JSON Schema 校验推理响应边界。显式 `basis` 文本列表可逐字按换行转换为既有文本字段；所有原值、路径和摘要记录在旁路收据，原始检查点不变。缺失、空项、混合类型不推测补齐；列表内空洞、循环支持和重复依据仍拒绝。此步骤只确认结构，语义状态始终为 `not_assessed`，所有质量核查保持原标准。验证：`tests/test_authored_trace_transport.py`。

`presentation_admission.py` 只决定表达评分是否阻断。协议 6 可显式选择 `style_admission=advisory`，低风格评分完整保留为建议；未配置与旧版本仍严格。它不决定事实正确性，不豁免检查清单、任务契约或证据不足。训练投影不包含建议元数据，旧导出字段不变。

版本 6 的 `semantic_review.py` 将全文段落覆盖、逐项规则证据和实质缺陷分开。文字说明瑕疵可留为提示；事实、单位、结论范围与编造前提仍阻断。来源引文可以与正文共同支持规则核验，但每个适用规则仍必须有正文证据。Decimal 工具仅计算有逐字依据的操作数，不决定跨句语义。协议 6 的策略版本 3 区分双语释义与明确归属的直接引语；引号本身不构成逐字引用声明。明确数值矛盾仍由确定性检查阻断，检索到新的精确片段算定位进展，缓存读取不重复计进展。旧版本 1–5 不迁移。验证见 `tests/test_semantic_reasoning_review.py`。

`reasoning_references.py` 提供逐字上下文定位、竞争数量清单和有引文约束的分子/分母比较。计算收据仅证明选定操作数下的算术，不证明跨句指代；未知保留未知。版本 5 的运行绑定包含 `evidence-recovery-5`，使更新后的工具反馈不误用旧核查检查点。计算参数错误返回 tool_input_error，有效计算单独标记 conditional_calculation；引用诊断只定位原文，不改写或模糊接纳引文。正文锚点 ID 可无损展开为真实引文及上下文；未知 ID、冲突表示和缺失反例核查仍拒绝，批次逐项处理。十进制参数由 Schema 和领域双重校验；“约一半”不伪造成正文中的 0.5，仅可对有引文的部分/整体数量复算。验证见 `tests/test_reasoning_references.py`。

版本 5 的 `reasoning_environment.py` 根据阶段编译适用条款，保留冻结原规则；仅逐字匹配的内置 scope 规则具有预定义子条款，用户文本不靠猜测拆解。自定义规则可显式声明 `phases`。`reasoning_workspace.py` 管理不可覆盖的核查记录，`reasoning_environment_tools.py` 使用条款 ID 和统一来源引用，字段别名修复不得改变任何值。`reasoning_assertions.py` 为显式比例比较增加有限确定性检查；跨句指代和全文否定缺证据时保留未决，不宣称通用语义证明。验证见 `tests/test_reasoning_environment.py`。

版本 4 的 `reasoning_tool_contracts.py` 使用完整 JSON Schema，`reasoning_evidence.py` 追加主张语态、规则观察与不可豁免的缺口记录。批量提交逐项保留，纠错不改证据或投票；历史版本 3 保持旧协议。验证：`tests/test_reasoning_agent_recovery.py`；设计见 `docs/architecture/reasoning-agent-recovery-2026-10-25.md`。

`reasoning_investigation.py` 是版本 3 Agent 的纯证据工作区：按需查询来源、原文范围读取、Decimal 复算和单项证据提交。核验继续复用 `reasoning_checklist.py` / `reasoning_claims.py`；改变的是工作选择与提交粒度，不是通过标准。有效提交不可覆盖，实质负面判断不可重抽，查不到来源不等于证明错误。完整覆盖前不能成功结束。此目录不执行模型请求或文件操作。

`reasoning_checklist.py` 定义版本 1 的可编辑 CoT 自检清单。逐项覆盖、适用性许可和正文引文由纯函数校验；引文存在不代表论证正确。规则与正文分别计算摘要，修改正文后不能重用原自检。历史未配置清单的任务不增加字段或请求。

新默认清单为版本 2；版本 1 继续按原合同恢复。`reasoning_claims.py` 定位正文中含数值或强结论的语句，要求逐句覆盖，并用 Decimal 复算差值、倍率、占比百分数和相对增幅。`percent_of` 为部分除以总量乘 100，与 `relative_change` 的增幅分开。原文单位引文不得被替换；条件、语义单位分类和证据是否蕴含结论仍需独立模型审查，计算收据不能冒充通用逻辑证明。未知主张不自动通过。`assessment_contract_issue` 只识别可修复的评审合同错误，不将实质负面判断送去重抽。验证见 `tests/test_reasoning_claims.py`。

`creation.py` 校验创建约束；`graph.py` 描述记录依赖；`targets.py` 定义训练目标及训练记录合同；`production.py` 定义批量目标和饱和停止策略；`scale.py` 定义规模配置。

`execution.py` 包含 `BatchGenerationPlan`、`TargetOutcome`、`BatchOutcome` 和 `WorkflowCancelled`。它区分“运行结束”和“仍需关注”，不读取运行目录，不构造模型客户端。

`dialogue.py` 定义一次对话的临时进度、来源合同、公开推理控制和指导错误。`DialogueProgress` 不产生新的持久化格式。`production_rounds.py` 负责从已提交收据重建状态、窗口大小、来源覆盖及饱和停止；它只接受普通值，不保存文件或事务连接。

不要根据异常类名字符串识别取消，使用显式异常类型。不要把画布的连线当作并行执行调度。领域决定依赖，具体并发由运行时执行。

依赖只向内，或使用其他业务域的 `contracts.py`。规则变更须覆盖相应领域测试和历史配方回归。

`preference_design.py` 校验负例类型与推理长度对照。新任务通过 `new_preference_design` 默认选择 `associative_drift_short`，优先复用已认证的同题真实失败稿。没有合适原稿才生成从原问题逐渐错误联想、偏离任务的短推理负例；保留相反结论和历史完全无关话题选项。真实失败稿保留完整推理，不套合成负例的长度限制，质量和分差检查仍必须通过。

控制台在偏好节点提交显式配置；程序接口未传 `preference_design` 时保留旧采样合同。传 `{}` 启用版本 3 的新默认配置。`validate_preference_design` 对旧配方的缺省行为不变，历史版本 1/2 不迁移。`preference_design_prompt_version=1` 将负例类型核验与优选问答契约分开。版本、检查点和训练导出字段保留；回归见 `test_preference_revision_v3.py`。

`training_identity.py` 以实际学习者可见消息标识任务。SFT、CoT 和偏好视图可共用同一输入；保留系统约束、用户、工具内容及多轮前文，仅排除私有推理元数据。它沿用旧 canonical JSON 哈希，不改历史索引身份。通过 `contracts.py` 提供给审核域，旧运行时路径仅兼容转发。

`director_audit.py` 形成交付报告的指导员计数。来源全部不可用、指导员未执行时，覆盖数和批次为零；已有审计缺字段时明确报错，不推算或补造计数。由工作流合同导出，回归见 `tests/test_director_delivery_audit.py`。

`conversation_import.py` 定义规范会话和导入收据校验、有限预览及训练适用性。保留真实角色、工具配对和已有推理；没有推理时不生成替代字段。真实性与训练适用性分开判断，不放宽既有训练输入规则，不解析 DSH 原生日志或读写文件。

`generation.py` 保存风格选择、学习者可见提问、问答元数据和空答案信号。`model_request.py` 的 `NodeModelRequest` 表示临时请求意图，并校验图片与原生回答尝试参数、角色和已捕获响应。它不取代原有检查点格式，不新建持久字段；纯规则不读取来源文件或模型配置。

`review_source_inventory.py` 校验资料页范围及文本哈希。没有导入清单时覆盖状态保持 unknown，选区不冒充全文；页覆盖不保证图片、公式或表格解析准确。`evidence_scoped_review.py` 为显式 `evidence_policy=1` 提供来源范围、训练表述和答案语言的独立核查义务；`review_surface_contract.py` 仅拦截有明确反例的后台资料旁白与严重语言错配，不宣称通用语义正确。原版清单 6 及更早任务不变。

`semantic_review_feedback.py` 将工具合同错误定位到具体检查项和引用字段。论文引用不能代替被审核正文的证据；反馈不补写引用、不更改判断、不放宽逐字校验。新证据策略的工具 Schema 明确两类引用的用途；旧策略 Schema 不变。反馈版本参与会话绑定，完整评审收据仍按原稿、来源、规则和模型身份复用。验证见 `test_review_evidence_policy.py`。

`source_span_navigation.py` 只做 PDF 换行与行尾连字符的检索定位，不改写来源，也不作语义相似匹配。新证据工作区把读取/搜索得到的原文范围登记为引用 ID；ID 展开仍保留原始换行和字符，未知 ID 或错误逐字引文继续拒绝。缺陷的 body/basis 错误定位到原字段，负面判断不因工具纠错被替换。验证见 `test_review_evidence_policy.py`，包含否定词、数值、行内连字符和跨工作区引用反例。

工具参数诊断复用 `jsonschema`，裁决 Schema 直接枚举冻结的完整 finding ID（含评审角色前缀），不给短 ID 自动补前缀。精确错误路径帮助恢复格式，领域的证据、缺陷与裁决校验仍独立执行。

证据策略 2 使用 `review_obligations.py` 生成当前候选实际触发的数量、历史、资料范围及互译检查对象，`obligation_review.py` 校验原文引用、覆盖与数量复算。历史助手内容成为被审核训练目标，不再仅作为背景。Decimal 只证明所引操作数下的结果，不能证明比较行/跨句绑定或语义真值；该部分仍需独立评审。风格要求未满足不按建议豁免，旧策略 1 不变。验证见 `tests/test_review_obligations.py`。

策略 2 的数量字段只接受十进制字符串，单位、模型名和说明放在 reason/evidence 中。数量合同和计算器的恢复反馈定位到具体风险索引与操作数字段，不替换数据、不将工具错误认定为候选事实错误。相对增幅可由非百分比量表计算；ROUGE 分数点不能因原文笼统写 `%` 就成为百分点。数值/单位合同不替代比较行与事实语义评审。
# 保真编辑合同

`cot_review_policy.py` 定义显式内容抽检比例、基于输入内容的稳定选择和已知拒绝的预检。未抽中表示 `not_assessed`，不生成通过分数。仅保真改写与生成中推敲可配置；没有字段的历史任务维持逐条核验。抽检是成本/覆盖率取舍，不证明事实正确，也不保证小批次实际比例。验证见 `test_cot_review_policy.py`。

`cot_style_transfer.py` 定义可选、冻结版本的局部编辑阶段合同，复用 `authored_edits.py` 的摘要绑定、唯一匹配、原子替换和完整输出校验。工具协议由配方决定，上传内容不能开启它。协议有效不代表语义正确；不得通过替换接口放宽质量条件。
## 学生推导的证据引用

`guided_student_evidence.py` 检查审查员为学生推导填写的证据。4.2.1 审查请求为每个片段提供之前片段的序号范围，归档时把合法引用转换回该稿稳定的 `segment_id`。题面和已检查的算式也可作为独立依据。程序核对来源与先后顺序，审查员负责推导的语义判断。行为回归位于 `tests/test_guided_answers.py`。

4.8.2 的 `guided_student_calculations.py` 从学生原稿找回可独立复算的中间算式，并与来源的 `<<算式=结果>>` 双向定位。后续披露仅使用学生实际完成的算式；原稿位置和私有来源位置用于核查。相邻的文字解释仍需单独审查。

4.3 也可保留错误之后仍能从原题独立推出的解题方法。`checked_student_approaches` 定位完整学生片段和唯一题面引文，记录两个字符范围以及语义判断的来源。学生下一轮只接收自己已核准的方法原文。

`guided_teacher_delivery.py` 处理教师的正式交付。结论和按原题要求呈现的解法属于公开答案。片段编号、依据不足的原因以及作者身份留在回执中。规则由 `application/compose_guided_final_answer.py` 调用。

4.7 正式交付前会对照本次提供给教师的全部片段编号，检查公开解释和结论。用户题面已经出现的编号可以引用。教师引入私有编号时，校验返回 `teacher_final_contains_private_evidence_id`，原始响应保存在收据中。已冻结的 4.4–4.6 沿用原规则。相关回归见 `tests/test_guided_teacher_delivery.py`。

试验协议 4.10.1 支持经过独立签发的前向规则证明与开放世界的缺失前提说明。`certified_rule_prefixes` 读取题目和完整证明，核对规则文本及已知前提，保留程序选出的原文位置、前置步骤及整解收据。最后一条规则可先给出适用前提，结论留给学生推出。未识别的证明格式沿用原有辅导路径。
