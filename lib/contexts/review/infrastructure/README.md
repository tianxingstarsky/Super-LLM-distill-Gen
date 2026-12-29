# 审核持久化

### 集中评审的会话与恢复

文档主流程在项目内运行。新建文本 SFT 任务可选用 [Codex CLI 本地评审](../../../../docs/codex-local-runtime.md)。外部 Agent 通过控制接口监督任务，和内部会话运行时分别配置。排查时按一次评审的请求摘要查找同一份稿件，先确认故障发生在提交、回放还是改稿。

| 职责 | 代码入口 | 需要保留的证据 |
| --- | --- | --- |
| 装载同一稿件的历史 | `workflows/infrastructure/round_recovery.py` | 原任务、稿件摘要、原请求和已经配对的工具往来 |
| 请求与工具交互 | `review_tool_exchange.py`、`application/reading_investigation.py` | 实际请求、工具 ID、正式回执、异常响应及恢复提示 |
| 本地 Codex 会话 | `codex_review.py`、`codex_monitor.py`、`lib/infrastructure/codex_app_server.py` | 独立线程、工具回执、提交状态、调用用量和检查点 |
| 重放已交字段 | `document_replay.py` | 初次投票及其后每组反馈与补交，按工具名、请求和内容逐组核对 |
| 判断还有哪些缺项 | `review_evolution_request.py` | 保留已提交值，补交后继续做原有的证据与评分校验 |
| 分派返修 | `application/review_guided_answer.py`、`document_lookup.py` | 当前轮次可见原文、勘误编号、核准的来源位置 |
| 修改与交付 | `workflows/application/preview_document_edit.py`、`domain/document_revision.py` | 原作者消息、前后差异、预览确认及交付状态 |

查证工具的返回值不能代替评审结论，作者确认也不能代替新一轮评审。恢复时先从已有回执还原已经完成的步骤。原始回执与重新计算的判定分开保存。

普通文本的内置双通道评审在新配方中冻结 `guided_review.evidence_check`。主审核对数字或引文实际支持的结论。返稿与上一版按轮次、推理、正文分别对齐，`revision_focus` 提供本稿新增或改写的编号范围和删文位置。正文删段只引用完整短段，每稿合计最多 600 字。首稿已经局部修复时，逐轮核对修复前后的摘要。多轮用 `end_message_index` 定位，包括从 SFT 沿用的首轮。旧评分、评语和修订建议不进入复审。独立交付检查只看正式答复及其对话和依据，不接收改动对照。离线回归见 `tests/test_guided_revision_focus.py`。

新配方若有 `guided_review.evidence_check.author_passages.version=1`，普通知识应用题的两次评审可查作者当轮实收的补充原文。程序按本轮问题、答复、来源及选段还原 `answer_lookup` 回执，核对各片段和合并文本的摘要。有完整作者会话时还要核对实际发送的知识块。相同片段只发送一次，`author_passages[].turns` 限定可作依据的轮次。任一轮限定可见选段时，整段评审均不附加这些原文。评审不重新检索，也不向训练消息添加资料。离线回归见 `tests/test_review_answer_passages.py`。

主审和交付检查复用各自的提交结构。已支持工具的回合继续使用原生工具。纯 JSON 评审遇到支持 `json_schema` 的本机 Strata 时直接传递此次候选的字段定义与引用范围，避免把同一结构重复放进提示词。服务端的格式能力不代替审核域的完整性与证据校验。

逐稿主审和独立交付检查走纯 JSON 时，程序先在本地处理说明文字中漏转义的成对引号和顶层 `additionalProperties: false` 回显。可见回复为空、JSON 无法解码或字段结构不合规时，最多按原合同补交一次。每次请求的 `structured_response_attempts` 固定为 1。已提交的有效判断不得更改，引用失效、明确拒绝和流中断不触发格式补交。原文及补交记录见 `response_details.review_format_recovery`。恢复后仍需通过原有评分、证据和交付校验。离线回归见 `tests/test_review_json.py`。

纯文本 JSON 接口有时将单轮回答的 `checks` 数组展开为一个对象。仅在交付检查确认只有一轮时，`request_json_review` 将该对象装回列表，在审查观察记录中保留原始提交。逐轮引用、结论和证据仍由 `inspect_delivery` 校验，多轮遗漏仍会进入待处理。

`advisory_review` 将新建的分级阅读 SFT 交给 `reading_editor.request_reading_decision`。复用模型队列、工具调用与检查点。工具不可用时保留未决状态，可查 `reading_editor_tools_required`。核查实发的 `tool_calls[].function.name` 和对应回执，菜单第一项不代表所选动作。

旧版分级阅读任务若同时启用 `require_menu=1` 和工具必选，实际请求会让模型从提交和取证工具中任选。检查请求的 `tool_choice` 和配对的工具消息，不能把 `submit_guided_review` 算成检索。单处建议在 `correction[].replacement` 保存。原对话提交漏写理由时，单份修订可复用其明确提供的 guidance。在未开放回退的回合只忽略空的 restore 数组。若 `checks` 被重复序列化，先解一层 JSON 数组再按完整合同校验。原始提交仍在 `original_submission`，不推断评分和动作。

阅读领导的查证入口在 `advisory_review.review_once`。当前题源的摘要和冻结策略进入观察标识，全文按需读取。保持用户节选、作者和交付核查各自的证据范围。检索和 Python 结果独立保存检查点，`review_evolution_request` 通过原有模型调度带回配对回执，再按原决定合同处理提交。查证开放时从多工具中自由选择，只剩提交时沿用任务配置的工具选择方式。

`advisory_review` 把阅读任务冻结的 `reading_check_carry` 传给评审对话。核对补交时检查同一次回执中的依据，不能把上次和本次各自不完整的判断拼成放行。

启用 `reading_focus=1` 的编号阅读工具只兼容 `watch[].impact_note` 的空字符串占位。核查对象、意见和影响仍按原协议检查。非空备注、空白字符、空值与未知字段仍交由严格校验，原始参数见 `original_submission` 和配对的助手工具调用。

单轮阅读把同一核查中并列的多个明确 U 编号展开为多行，保留原来的推导、断言和联合核查说明。`reading_premise_groups` 记录原核查下标（从零起）与编号组合，不能把展开行数当作独立核查次数。编号重复、有歧义、越界或其他引用未定位时保留原下标，按原协议处理。提交失败时在原对话中通过 `fields_to_correct` 指明字段冲突。

使用编号选区的评审保留多轮工具历史。同一个核查对象同时出现 `subject` 和 `references` 时，两者必须指向同一句。顶层重复的 `correctness`、`grounding`、`instruction` 或 `safety` 仅在和 `scores` 中的整数完全一致时合并。冲突、缺项和类型错误仍走原有协议校验，不能以回显值补出判断。

默认阅读工具评审可用 `@U1.2` 选择依据、`@R1.2` 或 `@A1.2` 选择修订和保留的原句。评审观察记录解析前的 `original_submission` 以及 `reading_selection`，业务字段保存定位后的原话。原始工具对话不替换成展开后的文本。没有此功能的历史任务、非工具评审及用户自定义评审继续使用原有协议。

有未改动的关联句时，新版阅读工具用单独的 `watch[].subject` 收取判断对象，再投影为内部的单元素 `references`。只有模型明确提交单句时才执行投影。旁证仍在 `checks`。原始工具参数保存到 `original_submission`，旧任务和纯 JSON 评审沿用原协议。作者的选区外观察属于同题复审输入，随上一版回执进入请求摘要。

阅读编辑协议 `reading_editor_version=2` 只用于默认引文评审。聊天工具请求在选段唯一覆盖一组完整 U 句时改用编号定位，存档和内部核实仍使用原选段。返稿附带 `revision_brief`。若使用逐项核查合成总评，检查点引用审核观察，原始工具内容留在 `original_submission` 和原对话。用户自定义评审和旧配方沿用原字段补交逻辑。

阅读评审 V7 在启用示范时加入编辑练习。打开 `peer_review` 的配方在原评审会话中附带 `reading_peers`，指出修订后仍需核实的关联句。此前决定、工具结果和新稿分别保存。

阅读评审 V5 通过 `reading_check_targets` 让原会话的补证反馈指向待核实的真实原句。相同标志选用对应的工具说明，澄清主结论正确时仍要处理的错误理由。独立末答检查、其他目标和旧任务保留原协议。

`experience_observations.py` 将独立末答核验绑定到本次受审版本。Google ReasoningBank 读取经验时区分领导意见和末答核验。直接放行且缺少独立核验、暂缓或核验不可用时，由用户在待学习反馈中确认结果。若末答遭否决，提炼依据来自否决项。旧记录仅保存否决状态时不编造原因。验证见 `tests/test_experience_observations.py`。

新目标由 `advisory_review.py` 绑定当前稿、对话摘要和返修记录，`review_evolution_request.py` 只发送一份历史。领导上一次真实请求和后续往来分别保存在 `response_details.leader_request` 与 `leader_turns`，不把历史工具参数写进助手正文。补交引文、确认、原位核实都使用已有请求检查点。验收见 `tests/test_guided_review.py` 与 `tests/test_workflow_production_lead.py`。

新目标的局部返稿会在同一领导会话加载保留成果的技能和示范。若放行提交含额外说明，`confirm_passage_submission` 只对已经完整提交的决定做一次布尔确认，仍需满足原有评分和证据条件。普通首评、旧任务和独立末答检查不走此确认。

新目标任务若返修引文无法逐字定位，可与原有证据补交合并为一次请求。领导从同一助手轮的原生推导或正式答案选择片段编号，程序按原稿取回内容。空编号、跨轮编号或找不到的片段不能通过。决定、评分、用户原话和有效引文保持原样。

`review_evolution_request.py` 对已冻结确认协议的目标任务，允许领导通过 `confirm_review_repair` 确认带旁白的单个合规返修请求。确认只接收布尔值，原请求、旁白和确认收据均保留。交付放行沿用原校验。见 `tests/test_guided_review.py`。

目标任务的主审指令来自 `lib/prompts/workflow_goal_review.py`。`advisory_review.py` 将既有多轮示范转换成当前工具合同。原始消息仍保存在请求收据中，单一有效工具附带的完成提示不再自动阻断提交，矛盾或无法识别的旁白仍隔离。独立末答复查继续隔离原推理、评分和调度历史。

`review_evolution_request.py` 对同稿分歧沿用原评审请求。严格工具路径追加原助手工具调用和匹配的工具回执，JSON 路径追加结构化首评和系统追问。补交沿用原字段约束，拒绝覆盖已有值。检查点绑定首评与新消息。使用方法见[同稿评审分歧](../../workflows/README.md#同稿评审分歧)。

偏好比较通过 `advisory_review.py` 复用已冻结的审核模型和单次观察检查点。`preference_review_transport_version=1` 在支持工具的 Chat 接口上使用 `review_evolution_request.py` 的 `submit_preference_review` 一次提交两份评分和关系证据，其他接口使用同一业务合同的 JSON。只有推理、缺项或重复提交都不能充当有效评分。无效结果保留原始收据，不切换通道补购。评审工具示范仅在已冻结时使用。

原生 SFT 使用 `submit_review_evolution`。启用整段审查示范后，支持严格工具的模型使用 `submit_dialogue_review` 一次提交整段判断、五项分数和理由，其他模型使用同字段的扁平 JSON。整段审查不提交 SFT 的临时指令或长期经验。缺项或不可用的回执记录为未验证，不能贡献已评审的经验。

第三版起审查练习显式配对示范工具请求与“未执行”回执，不触发工具。请求尾部放实际候选的完整交付正文。示范、任务依据和受审者回答相互独立，响应仍须严格按单次工具协议提交。改动练习时只更新新配方，回放根据原快照重建消息。

任务冻结了 `native_review_examples` 时，`review_evolution_request.py` 在同一请求内先放入专用审查练习，再单独传入首稿及实际证据。练习不进入候选或经验来源，不伪造历史工具回执。外层观察缓存绑定练习快照，内层模型请求绑定完整消息和工具。没有示范的任务保留原有缓存键。

新原生 SFT 的同次评审由 `review_evolution_request.py` 复用共享严格工具、模型并发和请求检查点。一次 `submit_review_evolution` 同时提交质量意见、任务临时指令和结构化经验；程序渲染 Memory Item，调用保存与本地索引不再执行模型提炼。无效或不可用响应持久化后停止，不购买格式重试。后续是否一次优化由应用用例决定，第二稿不复审，打包与恢复必须认证其独立收据。

工具传输使用 `review_evolution_flat_v1`：质量值与经验字段放在参数顶层，由程序组装既有 verdict、scores 和 memory_proposal 合同，再执行原业务校验。严格 Schema 只用上游支持的关键字；字符串非空等条件继续由入口验证。协议版本进入请求身份，不能把旧的无效嵌套响应当作新协议结果。真实格式失败保留原始 SDK 响应，不截括号、不丢字段、不抽取其中的放行值。

显式 `sft_reanswer_version=1` 子任务在 `AuthenticatedRepairAdapter.review` 内先执行已有 SFT 原生生成，再将新候选交给单次建议评审。所有父版本在生成前整体认证；旧评语与旧稿不进入新作者。新稿证据由已认证 `sft_reanswer` 收据提供，旧 `checkpoint_context` 的 review-only 语义不改变。

新默认为 `advisory_review.py::review_once`：完整候选和来源只审查一次，意见或不可用状态均先持久化，恢复后不再购买；没有逐句单元或大格式包。`experience_observations.py` 本地收集原文与意见，模型提炼由用户明确触发。下述 consolidated 设施用于旧协议/对比记录，不是当前默认。

建议评审是结构化请求，只传 `structured_response_attempts=1`；原生生成专用的 `native_request_attempts` 不能用于评分请求。实际首跑发现的参数冲突在发包前中断，恢复时复用指导员与 SFT 检查点，不重购生成。

`consolidated_scoring.py` 将冻结候选接到集中评审用例；`consolidated_adapter.py` 复用原请求调度、流式输出和付费检查点。动态格式由程序生成，模型只返回语义判断；有明确格式错误最多重试一次，不逐句重买评审。控制文字建议仍附在同次请求，需用户确认才能修改节点规则。

集中评审同次区分训练消息与教师资料，检查来源范围、实际用户要求和历史角色；不另买相同候选的学习者上下文评审。质量评分、全部单元覆盖、真实引文、显式前提与来源认证仍保留。单次模型意见不是独立交叉验证；未决、拒绝和原生成阻断分开记录。

`control_text_suggestions.py` 把可选建议附在既有评分请求中。上游返回封套里的 `review`
由程序原样拆出，继续交给原质量校验器；缺失或不合规建议不触发额外付费重试。
窗口质量审计的 `raw_response` 指封套中的原质量对象；完整上游封套保留在原请求检查点，
非空建议另附不可变来源收据。建议收据在任务目录下，轻量 SQLite 索引用于有界查询，
同一配置基版、节点、规则和原句跨任务重复出现时只保留首条认证来源；已采用或已忽略的
同一建议不重新打开。空、无效及已收录建议保留普通请求检查点，不复制第二份大回执。
收据和索引在读取单项时重新认证，存储异常不阻断已取得的质量判断。验收使用
`tests/test_control_text_review_suggestions.py` 与既有窗口、逐轮评审回归，不调用真实模型。

已接通聚合/逐轮评分、主路径事实挑战与裁定，以及 `judge_answer` 中带明确作者配置的
消息、对话或候选。盲参考生成不看受审候选；纯学习者上下文、风格检查、缺少作者配置的
旧节点局部评分及已投影掉配置的打包数据仍用原协议，不从当前页面或评审模型猜测配置。

自动评审与返工使用未标记的原候选。仅当候选带有 v3 输出配置时，通过 datasets
合同从模型请求的已知消息容器移除程序配置字段；完整推理、角色和工具内容不动。
训练文件中的成对标签是导出视图，不反向写入候选或审核输入。

`AuthenticatedRepairAdapter` 对显式原生首轮续跑同时核对父记录、父配置及父作者的模型绑定和端点快照；全部选中父版本确认之后才进入任何模型调用。`CheckpointedReviewAdapter` 通过组合根连接 workflows 的续跑用例，不拥有第二份多轮调度器。

`checkpoint_parent.py` 让已停止但尚未打包的任务进入新的只评审任务。
`lib.bootstrap.automatic_review.checkpoint_review_input` 读取原候选，认证父配方、原始来源、
资料包、阶段文件和现有检查点，并把摘要固定在新配方里；执行前重新认证。
只允许自动评审且 `max_rounds=0`，不改父任务、不补造发布清单、不重生成。
已有条件登记和 JEV 检查点仅是带来源的历史观察，不等于新评审或合格入库。
原生推理的既有阻断仍需独立处理，评分不能自动消除。验证见
`tests/test_checkpoint_review_parent.py`。

已封存的审查阶段另用 `reviewed_checkpoint_input` 的版本 2 来源合同，先验证发布清单，
再固定 `stage-results/review-<target>.jsonl` 及全部检查点。若来源来自未封存旧父任务，
递归认证冻结选择和资料，不把空的新任务 sources 当作原知识来源。版本 1 仍仅接收
失败／取消且尚未封存的任务，原判定与原记录都不改。

`experience_observations.py` 在 `review_advisory_policy_version=1` 下将一次评审与真实交付状态
送入既有个人经验库。通过 `bootstrap.experience_evolution.record_advisory_review_observation`
接入；没有模型调用，也不改变训练状态。完整原记录、推理及原审查存档保留，放行仅记为
`advisory_release`，不伪造质量成功。相同记录重复恢复不会反复新增观察。

`StreamingReviewCollectionsAdapter.align_native_cot` 将已评审的完整 SFT 流式投影为 CoT，并为实际格式正文重新绑定收据摘要及派生身份。它保留原生推理、历史回合、来源和拒绝状态，不把格式变换当成一次独立评审，也不复用旧候选正文的摘要。

`math_reference_adapter.py` 调用 Math-Verify 0.9.0 的等价验证，以及它的 `latex2sympy2_extended` 完整表达式解析器。禁止用面向自由文本的末答案提取器忽略冲突片段、去掉单位或猜修坏公式。工作进程有整体超时，兼容 Windows 和后台线程；不修改依赖源码。失败返回未解决，检查收据经既有任务检查点复用。验证见 `tests/test_math_reference_verification.py`。

`training_review_driver.py` 复用训练内容审核的持久化流程；SFT、CPT 和偏好适配器绑定各自规则。`agent_review_driver.py` 保存 Agent 决定和审计事件；`agent_driver.py` 将运行任务视角的端口转换到该存储接口。

两个 Agent 类职责不同：Adapter 适配调用合同，Driver 拥有存储行为。不要在两处复制审核规则。发布任务继续使用旧审核发布服务，保持来源校验与锁语义。

任何写入都要核对当前候选版本。不要信任浏览器缓存的“已通过”状态，也不要直接改生成文件以表现审核结果。

`rework_collection.py` 认证审核候选并流式读取退回批次；只读查询使用已有会话元数据和 SQLite 的只读连接，不创建空工作室、数据库或资料副本。该查询仅提供导航和已存数量，实际返工仍由原工作室验证父版本、保存请求身份与并发版本。

自动评审维护入口：

| 文件 | 责任 |
| --- | --- |
| `automatic_adapter.py` | 连接候选、集合和返工用例；认证父版本、流式分组、CoT/SFT 谱系对齐与发布 |
| `automatic_runtime.py` | 兼容运行时钩子、来源读取、逐轮/逐句评审与实际修正请求 |
| `review_protocol.py` | 历史模型返回 shape、格式错误诊断与重试协议文字 |
| `review_style.py` | 从当前冻结节点配置解析风格，不凭旧候选自报决定规则 |
| `preference_style.py` | 用与匿名评分相同的 SFT 投影解析偏好正例的风格、互译和推理深度，传给修正；不将正例要求错误套给负例 |
| `claim_window_adapter.py` | 每个评审窗口沿用 `ask`、冻结模型、共享并发与响应检查点；记住已超限窗口，恢复时直接细分 |
| `format_lineage.py` | 从封存产物和已有流式候选索引读取历史发布所有者，认证父版本；不靠历史摘要猜测样本所属格式或来源 |
| `preference_assessment.py` | 逐份调用既有完整 SFT 评审，模型看不到预置正负标签和另一份回答；独立核验偏差类型，格式重试仍验证原句及完整合同 |

`WorkflowReviewRepair` 的旧类名作为运行时接入接口保留；评分修复主循环由 `ReviewCandidate` 拥有。调用仍走原 `ask`，维持共享并发、取消、流式输出和检查点身份。禁止把用户资料、原始供应商错误或密钥带入格式错误反馈。

`advisory_review.py` 在新资料问答的单次评审请求中仅发送学习者可见节选。证据原件仍由适配器按已有来源认证，重答与检查点继续核对原件。若实际用户消息缺少合同约定的节选，停止该请求，避免从全文推测用户见过什么。

传输版本 1 的条件评审明确列出嵌套 verdict 合同；普通候选/偏好评分使用独立的六字段合同。格式重试反馈由成熟 `jsonschema` 生成预期字段、路径和类型，不把缺省分数或额外事实补入响应。失败原始检查点保留，第二次失败继续阻断，不通过放宽校验恢复。
