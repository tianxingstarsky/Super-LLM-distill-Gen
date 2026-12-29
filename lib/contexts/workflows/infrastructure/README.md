# 工作流运行适配

### 恢复因程序错误被隔离的对话

暂停批量任务后，可在原工作区调用 `lib.infrastructure.training_workflow.resume(output, run_id, root, retry_rounds=[...])`。列表使用生产轮次编号，从 1 开始。此入口用于每个生产窗口只处理一道题、目标为 SFT 和多轮对话的自适应任务。恢复队列保存在任务状态的 `round_recovery` 中。再次暂停后直接继续即可。队列结束后会按原目标继续生产。

`round_recovery.py` 复用已完成的作者请求、评审查证记录和通过的首答。评审提交仍需经过正常校验，未填的字段可以定点补交。原文不支持修改意见时，只对出现争议的稿子重新核实一次。如果首答恢复后新生成的多轮稿遇到争议，保留已经核验的首答以及新增的用户提问，复核这份多轮稿。尚未产生有效问题的选段可重新规划，已有问题的任务保留原合同。原任务配置的模型可能在补交、修改和续写时产生费用。

首答恢复后若新增多轮稿的评审格式异常，先核对该稿独立的请求和工具回执。已提交的决定会在原稿上重新解析一次，保留原问答和已有检索。缺少正式评审提交时继续隔离，不据此重评或放行。

原始文件保留。核验和去重成功后，轮次回执的 `files` 指向新版本，读取时使用 `ProductionCollections`。单轮答复已经并入多轮对话时，只交付完整对话。只有重新打包并核对成功才移出恢复队列。查看入库数用 `production.counts`，辨别修订稿是否经过独立复审用 `semantic_status`。未修复的记录保留原隔离状态，新尝试和原因分别存放于 `recovery` 与 `round_recovery.results`。

首答被多轮勘误指出错误时，`recovery_opening.py` 使用实际打包逻辑核对父子关系、原文摘要和撤留原因，再从检查点取回首答作为修订输入。整段完成后才允许交付。若某份记录的首答、历史工具回执或任务合同无法对应，队列会保留该条并处理下一份。在对应恢复目录查看 `conflict-*.json` 和 `production_recovery_deferred` 事件，修复后只需重新指定其轮次。未交付的尝试不占用去重名额或产量。检查点损坏、磁盘写入失败和发布后导出异常仍中止任务，防止把不完整结果标成成功。

文档返修时，`dialogue_adapter.py` 将本轮原推导与已授权的勘误交给 `document_search.related_reasoning`。本地多语言编码器按各条意见检索，优先保留每条最相关的句子，再按相似度补齐，最多 12 句。检查点只需保存选中的原句编号。没有本地编码器时，教师仍能在原对话中核对完整推导及自己选中的句子。相似度不参与评级。

### 提问与作答的资料范围

原生单轮和多轮知识问答通过 `answer_retrieval.py` 查找当前文档的相关原文。冻结附件独立检索，JSON 和 JSONL 合集只查当前记录。命中正文从已校验的附件或本轮资料包按字符区间读取，最多补充三段。缺少命中时保留选段。指定节选的阅读任务不扩展范围。

`document_index.py` 负责按清洗文本与编码器版本复用索引。`document_embeddings.py` 从本机 ReasoningBank 缓存离线读取多语言 MiniLM，按最多 120 个词元的重叠窗口计算归一化向量。`document_search.py` 用 SQLite FTS5、BM25 和向量余弦检索。普通任务没有可用编码器时仍能按词检索。启用 `require_document_embeddings` 的任务缺少兼容模型或索引时会明确失败。

版本 2 的 `native_generation.answer_retrieval` 记录每段原文、来源与左闭右开区间。查看 `retrieval.channels` 可区分逐字命中、词法和向量贡献。`vector_start`、`vector_end` 与 `cosine` 对应参与排序的短段，`contains_vector_span` 标明最终补充的窗口是否包含该短段。引文、字符重排或去除已选行都可能使两组范围不同。验证见 `tests/test_document_index.py`。

`recitation.py` 在最终打包前汇总可定位的选段，`recitation_question.py` 只对背诵提问关闭思考，沿用指导员的提问模型或其生成模型。程序从原文复制答案。可在 `sft.records.json` 的 `recitation` 中查来源单元、左闭右开字符区间与答案摘要，在质量报告 `targets.sft.recitation` 查看入库数。程序核对原文字面一致性，问题与范围是否语义一致仍需抽查。

`review_recovery.py` 为已封存的普通 SFT 批次建立评审续跑任务。原任务、已签发产物和原始回执都保留，重复点击会打开同一个续跑任务。读取旧检查点时按请求摘要匹配原回执，只重新计算格式异常的评审及其关联决定，复用有效首稿、已修正稿和经验回执。历史流只有正文完整且唯一时才用于恢复，推理预览不能代替评审。首轮通过后自适应对话才继续提问。输入、清洗、规划或首稿断点缺失时停止，避免重复请求。业务否决、待人工处理和按产量目标执行的批次不走此入口。

节点输出协议由 `NodeModelRequest.structured_contract` 和 `model_request_adapter.py` 的原生正文、工具及结构化分支共同决定。加新节点时，控制后续动作的返回值应提供对象或明确字段定义。仅承载一段正文的兼容模板可归入 `_TEXT_ENVELOPES`。不要用角色名或是否开启监看推断是否需要结构化，生成角色也可能承担规划。参见[模型请求协议](../../models/infrastructure/README.md)。

`visual_requests.py` 在当前工作单元内绑定原图，按角色核验视觉能力，请求结束后恢复上层绑定。默认混合任务为带图输入选择读图分支。首轮用户消息使用 `<image>` 占位，多轮追问复用首轮的图。训练时请使用包含 `images/` 的完整 ZIP。显式闭卷知识问答保留纯文字输入。

新建任务使用视觉解析并选择 SFT 或多轮时，配方冻结 `visual_sft_version=1`。`visual_sources.py` 在资料库转录完成或命中缓存时，为每个含图输入写入 `images` 相对路径。单张图片保留原始字节，JPEG 统一用 `.jpg` 后缀。PDF 每页和 DOCX 每个嵌图复用转录时的 PNG。纯文本块不附图。共享清洗保留图片引用，同一页的分块可共享转录依据，其他页不进入该图的资料窗口。

运行目录下的 `images/<sha256>.<后缀>` 按文件内容命名。`load_visual_sources` 通过 `lib.infrastructure.workflow_store.read_visual_source` 检查相对路径、文件链接、内容摘要和实际编码，再组装请求所需的 data URI。返工任务沿用父任务的视觉解析配置和端点快照，核验全部父候选后仅复制所选图片。旧任务保留原有输入和提示词。离线验证见 [test_visual_sources.py](../../../../tests/test_visual_sources.py)。

`run_activity.py` 复用 `run_discussion.py` 的任务归属校验与本地数据库，开始与结束各自提交，执行期间不占用写锁。读取时用进程和启动时间识别意外中断。只保留近期命令摘要，署名独立关联到讨论消息，不进入主审请求或训练数据。

`dialogue_delivery.py` 用临时 SQLite 索引记录自适应 SFT 多轮对话的最终入库结果。已入库的多轮替代对应首答。若续写未入库，程序按来源、首答 ID 和消息摘要找到对应首答，阻止该版本单独导出或作为修订偏好对的优选回答。首轮自然结束时没有续写记录，合格首答可正常入库。恢复打包时逐条重建索引，保留原有生成和评审检查点。

`context_tuning.py` 在新建任务时读取一份[多轮示范配置](../../../../docs/context-tuning.md)，复用各功能的提交协议做校验。组合根 `lib.bootstrap.context_tuning` 负责选择套件，领域层只接收练习内容。恢复时使用任务配方或教师清单中的快照，不重读当前套件。

`run_conversation.py` 按检查点和工具调用 ID 关联候选、模型推理、工具回执及评审。按页读取，旧任务只能显示留存的记录。
工作记录中复用的 SFT 首轮只记录一次。概览从多轮稿自身的消息序列读取首轮和追问，保留修订后的顺序和逐轮推理。同一批次写入的多份稿件按各自的评审与对话成组排列。
`run_discussion.py` 单独存放操作人和监督者的留言。每次评审只领取一次，重试沿用上次分配，独立读题时不引入意见。

`reading_admission_version=1` 的新建阅读配方冻结 `reading_editor_v3` 和多轮示例。选中的阅读经验通过本地 ReasoningBank 在独立读题后检索。创建任务前设置 `DATAFORGE_READING_LOGIC_RAG=0` 可停用这次检索，常驻带教、原文查阅和验算工具照常使用。主编先独立读题，开稿后使用分级工具，具体操作由模型选择。作者写作模式仍独立配置。

`production_lead.freeze_run_options` 按已冻结的入库分级选择阅读主编提示和可用工具。配置 `DATAFORGE_READING_TOOL_CHOICE=required` 时，支持多工具的分级阅读通过 `reasoning_agent_adapter` 单独记录必选工具菜单的请求键。允许直接提交判断，无须先查询。查证使用原文、检索或 Python 时保留配对工具回执。

`CheckpointedLeadReviews.committed_rows` 按生产轮次、目标和行顺序读取已核验的收据。`reading_practice_turn` 复用评审节点绑定、共享并发和严格工具请求检查点。批次复盘使用独立的请求键，结束后恢复原阶段。使用和验证见[领导试用](../application/README.md#用一处改动教领导判断阅读稿)。

`production_lead.freeze_run_options` 在创建阅读任务时冻结作者会话模式和引文版本。`google_reasoning_bank` 核对阅读交付时检查的候选摘要，只有答案被检查时不把整份推导记为正向经验。

阅读任务默认沿用原作者会话。显式选择 `DATAFORGE_READING_WRITER=independent` 时冻结独立定稿 V3 的提示词、工具说明及启用的示范。跨题历史、核查补交和关联返修的行为分别由 `case_history`、`reading_check_carry`、`linked_scope_return` 固定，恢复旧任务不补写新选项。

`reference_editor` 和写作示范一样在新建任务时冻结。支持工具的默认阅读评审可以选择原句或精确片段。领导复盘提案和试用中的带教内容不算独立验收证据。

新建 `/goal +cite` 任务并选择 `DATAFORGE_READING_WRITER=adaptive` 时，`reading_library.freeze_reading_library` 为 `reference_editor.investigation` 第 1 版绑定资料。可在创建前将 `DATAFORGE_READING_LIBRARY` 指向本地目录，按原始来源文件的 SHA-256 值放置 `<来源摘要>.txt`。请确认附件确实对应该来源，使用 UTF-8 或 GB18030 文本，每份最多 50 MiB。任务按附件内容摘要保留一份副本，配方仅记录摘要映射。恢复任务时不读取映射目录。

`reading_source_text` 只为当前候选查找原文。优先核对附件副本，未绑定附件时读取已冻结的同来源 TXT 或 Markdown。其他格式只取经过认证的资料包中的同源文本块，文档集合还需匹配同一条记录。缺少可用资料时仅返回题目节选，已绑定的快照或资料包损坏则报错。见 `tests/test_reading_library.py`。

新建 `/goal +cite` 任务时同时冻结写作示范、引文邻句、工作笔记取证范围和返修反馈方式。已有任务使用保存的策略。相关选项与排查见[阅读问答](../../../../docs/architecture/agent-features.md#用原文构建阅读问答)。

`production_lead.freeze_run_options` 为开启示范的默认阅读作者冻结配对的工具练习。阅读专用答复规则只替换新任务的内置默认值。知识题和用户自定义规则不变。验证见 `tests/test_workflow_production_lead.py`。

`production_lead.freeze_run_options` 为 `/goal +cite` 冻结阅读规划、作者与核查指令。`generation_adapter.py` 复用 SFT 请求投影、运行时、模型身份和检查点，草稿及成稿使用同一作者。作者工具调用完成后，保留真实消息前缀，供定点返修核对。验证见 `tests/test_workflow_production_lead.py`、`tests/test_passage_revision.py`。

创建引用阅读任务时，`DATAFORGE_READING_TOOL_CHOICE` 可选 `auto` 或 `required`。后者要求服务支持严格的单工具响应。作者和阅读领导提交沿用冻结值，检查点区分两种选择。

`production_lead.freeze_run_options` 在创建 `/goal +blind-edit` 任务时冻结 V4 指令、开稿、局部重交和交付问题定位。普通 `+edit` 沿用 V3，历史任务按原配置恢复。只允许阅读用户节选的任务不会获得教师资料查询。单轮和多轮原生问答从同一次选段核对结果取得证据，避免重复读取。验证见 `tests/test_workflow_production_lead.py` 与 `tests/test_multiturn_source_context.py`。

`generation_adapter.source_edit_lookup` 在知识问答中核对任务材料、行号和选段原文。通过后，`generation_source_search.supplemental_source_lookup` 只在该材料未提供的行中搜索。空查询返回邻文，关键词查询复用 SQLite FTS5。文档阅读及无法确认来源的任务不提供此工具。验证见 `tests/test_generation_source_lookup.py`。

`production_lead.py` 保存新任务的负责人策略和采样选项，在已有执行池中复用审核检查点。`production_adapter.py` 从已提交轮次的记录恢复进度。参见[跨节点生产调度](../README.md#跨节点生产调度)。

`tutor_dialogue_records.py` 保存显式采样参数、批内调度版本和前一题收据摘要，落盘后再更新生产进度。`tutor_lesson_store.py` 绑定导入底稿与真正获准的教师回执。

`tutor_supervision.py` 逐题重放认证记录，按需读取原文，关联参考表与导出摘要。总审回执保存在独立目录，不重跑历史工具。

`tutor_dialogue_records.py` 冻结 `review-session/1` 版本和总调用上限。复读和续审都使用原收据链。`tutor_calibration.py` 可将两组已核实的评语错误按题合并，绑定父笔记和核查表摘要，输出供下一批选择的候选。

`tutor_calibration.inspect_review_feedback` 回放同题两组收据，导出不带标签的评语。`score_review_feedback` 重新校对原题、评语与收据，只接受核查栏变化。

`tutor_calibration.py` 回放旧题、冻结调教对话和笔记版本，按题面指纹排除重复。`tutor_dialogue_records.py` 只给已选定的新批次绑定笔记。[使用方法](../../../../docs/architecture/reviewer-calibration.md)

`tutor_calibration.py` 分离盲测输入与标签，读取冻结清单、验证请求链并绑定逐稿验收。离线重读不覆盖原始裁决。[使用与验证](../README.md#证据核查与返修验收)。

`tutor_dialogue_records.py` 冻结单题负责人版本并回放逐次收据。`tutor_lesson_store.py` 按 `draft_call` 定位最终作者稿，禁止用额外单次审查替换负责人裁决。可用 `lib.tutor_compare` 对比两种只审不改的批次。

`tutor_lesson_store.prepare_tutor_math_target` 认证纯文本数值题的生成和审查收据，分别绑定独立首稿、同题返修和格式异常后的独立补审。入口、条件和例子见[数值题入库](../README.md#数值题入库)。

`tutor_lesson_store.prepare_tutor_correction` 回放已完成的原题与审查收据。额外的补修批次必须重新认证父批次。只读取本题作者实际收到的稿件和反馈，不调用模型或重放工具。用法见[返修稿入库](../README.md#复用单教师的返修稿)。

`paper_batch.py` 冻结整篇扫描的来源、版面和选框。按稿件收集拼写证据，按区域记录未识别、需复核和可入库的原因。恢复时核对原始页图和每条发布记录的来源。入口见 [scan](../../../../docs/academic-transcription.md)，回归见 `tests/test_paper_recognition.py`。

`paper_recognition.py` 检查发送前的清晰度，管理两份独立推理收据与原图摘要，重新打开时验证输入和输出。训练数据通过组合根投影。

`strata_vision.py` 读取当前本机 Qwen4 视觉进程的单图预算，重建缩图与补边，并用对应图像的 SVE1 头核对实际网格。整页图按目标矩形从 PDF 重渲染，说明见[论文识别](../../../../docs/academic-transcription.md)。

`cli_repository_queue.py` 在共用的 SQLite 投递队列上保存题目计划、各版本用量和采用决定。原始响应只保存在任务目录。启动器与恢复见[持续处理仓库任务](../../../../docs/architecture/cli-sandbox.md#持续处理仓库任务)。

`cli_repository_lessons` 通过只读重放核对同题尝试、公开工具收据与续接父稿。`GoogleReasoningBank.learn_contrast` 将同题记录交给上游 MaTTS 并保存候选或无更新收据。完整请求仍保留在任务目录。回归见 `tests/test_repository_trajectory.py` 和 `tests/test_google_reasoning_bank.py`。

`cli_repository_input` 载入可信题包，分离作者可见文件与验收文件。`cli_repository_box` 复用固定 Linux 镜像，在新容器执行公开回归、临时实验与交卷验收。运行方式见[真实仓库长任务](../../../../docs/architecture/cli-sandbox.md#真实仓库长任务)。

`cli_production_run` 监听投递和处理服务故障，`cli_production_store` 保存队列与发布文件，`cli_production_jobs` 按任务保存阶段收据。独立纯函数检查使用 `cli_python_probe`，只在离线容器装载提交代码。输入合同与恢复方法见[代码样本队列](../../../../docs/architecture/cli-sandbox.md#无人值守的代码样本队列)。

`CliPracticeSandbox` 负责每项操作的临时环境。只有 Linux 容器接收模型编写的文件内容。原生 macOS、Windows 只运行项目内置操作。验证命令见 [CLI 代码练习](../../../../docs/architecture/cli-sandbox.md)。

`cli_style.inspect_style` 通过标准输入调用可选的 Ruff，仅返回诊断。`cli_revision_store` 从批次收据读取父稿，写出修订副本与独立验收结果。候选源码只交给 Linux 容器执行，负载测量在 `CliPracticeSandbox.profile_change` 中完成。

`visual_revision.capture_visual_render` 在本地核对源文件和每帧摘要，绑定实测报告，并以解码后的像素判断画面是否变化。测量由宿主在可信渲染环境中完成。

`agent_render_advice.visual_study_dialogue` 为本地作者装配多轮图文示范和可选的源码文本。独立验收只接收从示范中提炼的观察方法、当前画面及绑定两份摘要的可选文字测量。`attach_render_views` 给指导员和编辑作者按相同顺序提供已核对的视图、时刻和局部。选用的示范随实际请求进入检查点。示范由宿主选择，不能从外部轨迹里读取磁盘路径。

`agent_optimization_adapter.py` 只在启用对应冻结版本时向编辑作者提供示范和调用索引。`agent_render_advice.py` 在宿主指定图片后复用本机教师调度和收据，按交付物、会话、图像、模型与请求区分缓存，不加载轨迹里的文件路径。

知识问答局部编辑通过 `CheckpointedGenerationAdapter` 和 `CheckpointedDialogueAdapter` 使用同一套原作者续接检查。严格工具请求由 `NativeFeedbackAdapter.turn` 绑定真实前缀、节点模型和账号，沿用共享并发、用量和检查点。编辑只允许一次提交，恢复相同请求复用原收据。模型身份变化、工具不可用或补丁不合规时，候选仍需复核。

``tutor_experience.py`` 复核单教师任务的收据与原生回复，分离外部原稿、实际作者动作、审查观察与工具证据。``tutor_dialogue_records.py`` 冻结本批的示范模式和选中的教师经验。Google ReasoningBank 1.2 宿主策略把示范连同模板纳入请求摘要，单独注明观察来源。仅有明确的通过或拒绝标签时返回无新增收据，不购买提炼。验证见 ``test_tutor_dialogue.py`` 和 ``test_google_reasoning_bank.py``。

`tutor_experience.tutor_attempts` 为 [MaTTS 同题教师稿](../README.md#用-matts-对照同题教师稿) 重新读取各批清单及收据。返修前的审查跟随对应尝试，几何草图的验收范围只限作图。题图以摘要绑定，回放不执行历史工具。

4.10.3 的教师反馈库将局部作答记录为 `program_framed_local_response`。采集器用冻结的输入和注册表认证具体操作，对照原始学生请求并复算实际回复。事件的 `author` 表示已发布提示由谁撰写或选择，`evidence.local_operation.task_author` 表示本轮局部任务由程序给出，`outcome` 区分已核局部值、局部值不符、卡点和未核状态。可从 `receipts.next_student` 和 `verified_submissions` 的原文位置复核提交。此类混合指导的观察保存在反馈库，单独的教师晋级指标只使用已有的合格证据。

导出披露记录时会核对真实学生请求、已发布的当轮提示以及历次提示的顺序。4.8.2 和 4.8.3 的新会话使用带小标题的自然语言，完整披露和较早版本仍按其原有 JSON 核对。可以用 `--export-only --case-id ID` 从已完成收据重建导出；命令分别报告选中题目和整份分片的完成情况。

`--case-id ID` 可重复指定，用于从同一冻结分片派发指定题目。全分片摘要仍显示所有待处理题，`selection_complete` 单独表示选定题是否都有终态。更换终稿协议时，可同时指定实际完成学生首答的来源和相同模型的逐调用来源。程序核对来源身份与实际请求正文后才会复用回执。

原生聊天请求在本地分词后发现“完整提示与预留输出超过单槽容量”时，可以恢复到更大槽。使用相同的完整输入、验证注册表、协议、经验、模型参数，指定新输出目录、`--recover-context-from OLD_RUN --case-id ID`，并将超限角色的 URL 指向容量更大的本地 llama.cpp。原端点也需要在线，两个监听进程须使用同一模型别名、相同单文件 GGUF 权重、模板、构建版本、采样与推测解码配置。保留原进程，复制原启动参数后调整端口、设备与槽容量。每个补跑目录冻结选中的题目。

程序核对父收据身份和原文，在两个服务上重做模板渲染与分词，确认相同 token 在旧槽超过容量、在新槽能够完整容纳。先前已完成的回复原样复用，只发出原先被本地容量检查挡下的请求及其后续新阶段。进程已重启、请求可能已经发出、模型身份无法核对、输出容量减少或者原生终稿组装前缺少请求收据时，都会保留原中断。此入口只处理可定位的聊天预检；独立补跑的入库记录仍需按原题 ID 与原批产物对账。

如果两个实例无法同时占用显存，请在原实例仍运行时封存已经中断的题目。可重复指定 `--case-id`。此命令读取原模型身份、原请求的完整 token 序列并核对原回执。证明保存在父任务以外的新文件中。请单独保存命令打印的文件 SHA-256。

```shell
python -m lib.guided_answers --recover-context-from OLD_RUN --case-id ID --seal-context-proof proof.json
```

扩容后，在原补跑命令上追加 `--context-proof proof.json --context-proof-sha256 SHA256`。每个新输出目录可从同一份证明选择不同的已封存题目。新端口及槽容量可在封存后决定；若沿用原地址，程序还会核对替换进程的启动时间。恢复时重新核对原文件摘要、模型身份和完整 token 序列，并在子任务清单中固定证明摘要。中断结果未知的在途调用仍须保留。已经按在线双端协议启动的子任务应继续使用其已冻结的配置。

更换教师后，在新输出目录使用 `--reuse-worked-first-from OLD_RUN`，可以接续同一分片中已有的独立解题首答。程序在旧分片空闲时冻结收据清单，逐题核对学生端点、请求正文和原始响应收据。旧分片尚未派发的题照常作答，已派发但结果不明的题记录中断。教师的指导和审核归属新运行。

教师排队而学生模型有空槽时，可在计划运行的完整输入和输出目录上执行 `python -m lib.guided_answers … --prefetch-worked-first`。带数量（如 `--prefetch-worked-first 2`）只预取输入顺序中前两道有答案键的 `worked_solution` 题。原始响应直接存入各题的 `001-student.json`，包括因输出上限截断的回复。随后用相同配置和路径去掉该选项，正常流程读取已存首答、审核完整解释，必要时逐步指导。整份分片共用一把运行锁；当前分片执行时可预取另一个空闲分片。预取返回的 `prefetch_complete` 只表示选中题目的首答阶段已结束，合格记录由正常流程生成。

4.8 的普通学生继续使用 `--student-model`。可用 `--continuation-model <较强的模型名>` 配置难题接管；独立 llama.cpp 服务另传 `--continuation-url <服务地址>`。教师负责披露、核查和正式交付；较强学生使用答题模式，复用原学生实际收到的消息。共用同一服务时，两种职责共享物理槽。检查 `case.json` 的 `attempts[].verified_stage` 看学生有何进展，`continuation_provenance.deliveries` 给出收件轮次、实际模型和对应请求文件。

新建本地任务时可加 `--protocol-version 4.8.1`。程序按实际题意选择教师的正式交付格式。要求展示推导时，`deliver` 须提交公开解释、结论及至少一个已核查步骤编号。只要求末答时，解释留空。依据不足时，`insufficient` 须说明缺口，公开字段和编号留空。步骤归属、公开解释的内容及结论仍由原有业务校验检查。

如果教师写出的末答与已经核准的结论冲突，`teacher_final_answer` 保存首稿，`teacher_final_correction` 保存同一教师的纠正请求与响应。`python -m lib.guided_experience --prepare-final-assessment` 默认选择该轮最后实际交付的版本。使用 `--original-delivery` 可指定首稿，分别学习失误和修正经验。

普通的 `gold` 只认证末答。若题库的独立校验器还验证了完整解法，可以计算 `guided_teaching_steps.complete_solution_digest(source)` 并把摘要加入原有 `--verified-step-receipts` 清单。摘要绑定题号、用户原题、任务指令、交付要求、完整推导与答案键。逐条验证过的提示有各自的收据；它们不能代替整份解法的认证。校验器应在证明成立后签发摘要。只有学生实际收到认证的完整解法与结论后，才评估能否接管。此后的合格记录标为 `independent_solution=false`，适合训练如何利用已知依据完成推导。

4.7 的可选参数 `--historical-first-from <旧运行目录>` 让显式只交结果的题目复用真实本机温度 0 首答。导入时认证原清单、题目标识、已完成的原始回执、模型及端点；用户话语、模板、语法和上下文容量均须匹配。旧首答的实际发包与费用单独记录，后续教师和学生请求使用新任务所选采样。相同输入文件可导入仅跑完独立首答的批次；抽取子集可用对应原案例的来源摘要或下述原输入文件验证。缺件会中止首答阶段，可补齐后从原目录续跑。输出中的 `historical_first_outcomes` 区分已答对的旧首答与经新学生续答才合格的题数，`historical_first_usage` 只包含历史用量。

从只运行了首答的旧批次抽取子集时，加上 `--historical-first-input <原完整输入.jsonl>`。程序校对原清单的文件 SHA-256，按题号索引入选行，核对原题、独立答案键、任务指令、格式、推导、来源及既有提示。新任务可另外提供独立认证的教学微步。原输入的行号、摘要及出处随收据保存，恢复已导入的题目时可使用冻结副本。

4.7 的本地 Qwen3.5 文本采样区分模型大小和思考开关。标准模型名自动识别；别名可用 `--student-sampling qwen3.5-0.8b --coach-sampling qwen3.5-9b` 指定，`server` 则沿用推理服务的采样。新任务把实际发送的温度、top-k、top-p、min-p、惩罚参数与采样器顺序记录在请求和冻结清单。服务自行选择的参数不会记为客户端实测。旧任务保留原采样，采样发生变化的请求不能复用原来的生成结果。

0.8B 学生的非思考文本档使用温度 1、top-p 1、top-k 20、min-p 0、presence penalty 2；思考文本使用 top-p 0.95、presence penalty 1.5。9B 教师思考文本也用后一组。llama.cpp 的 `repeat_penalty` 保持 1，presence penalty 在最近 64 个 token 上生效。遇到重复时，可先对照收据中的模式和采样，再看是否正常生成 EOS、最终答案是否正确。[0.8B 模型卡](https://huggingface.co/Qwen/Qwen3.5-0.8B) · [9B 模型卡](https://huggingface.co/Qwen/Qwen3.5-9B)

`guided_answer_records.py` 记录每一轮学生、教师拟稿、提示核查和最终答案的独立回执。`--first-pass-only` 可先收集首答，之后用 `--reuse-first-from` 校对模型、题目标识、请求正文和冻结清单，再复用实际首答。不同职责连接各自的本地服务，且共享全局并发额度。已发布给学生的提示、被扣下的草稿与学生最终学会的题数分别统计。

本地推理先按服务报告的 `/slots` 申请跨进程会话槽，再申请全局额度。多个任务或模型别名指向同一服务时共享槽位。单槽教师排队期间，独立学生服务仍可使用剩余全局额度。对话生成与正式答案前缀续写采用相同顺序。

`guided_llama.py` 从本地服务读取真实上下文和会话容量。4.4 起，披露式推导完成后，教师读取用户原话、已核查的学生推导和答案键，交付符合题意的过程与结论。4.4.1 要求声称唯一、最早或最优时给出排除其他可能的关键依据。旧快照按原协议继续，包括用学生模板在闭合思考标签后续写答案的任务。核验对象是实际交付给用户的文本。运行 `tests/test_guided_teacher_delivery.py` 和 `tests/test_guided_answers.py` 可检查交付、断点和导出。教师提示的独立审核进入 Google ReasoningBank 时记录为 `reviewed_teacher_disclosure`，其结果只用于教师经验。

4.1 的 `--verified-step-receipts` 接受操作者指定的独立校验器输出。清单使用 `guided-teaching-verification/v1` 及 `receipts` 摘要数组。使用前先核对校验器实际验证了哪些操作。任务保存规范化清单及其摘要，恢复和单独导出均核对冻结版本。教师选择操作的 ID 后，独立核查仍决定这一步是否适用于当前学生。学习记录保留被选中的实际操作文本。

带认证步骤清单的新 4.9.1 批次在 manifest 中冻结 `bare_answer_operation_version`。学生只交了经核验的错误末答时，教师可以从题面选择一项适用的认证操作，让学生自行完成。拟稿和独立配对审查分别判断操作的用途、依据及与已披露步骤的衔接。裸数本身只能证明末答错误。已有 4.9.1 清单缺少该字段时，恢复使用原来的角色提示。

新建 v8 任务对“完整 STOP 但只有新增推理、没有答案”允许一次独立的 Beta 答案前缀收尾；直接复用已保存推理，最多两个生成阶段。截断或无推理不触发收尾，失败不循环，旧任务缺少开关时不追加调用。

`NativeFeedbackAdapter.continue_prefix` 认证原节点、作者、配置和原消息前缀，通过 `CheckpointedReasoningAgent.prepared_prefix_turn` 复用共享准入、流式日志、使用量和检查点；请求使用 `ChatClient.chat` 的 Beta reasoning 模式，不调用 `tool_turn`。正常结束但无答案的付费响应也落入检查点，应用标记未完成，恢复不重新购买。完整实际 HTTP 正文须由诊断观察器保存，构造消息收据不能冒充最终 HTTP。验证：`test_native_prefix_adapter.py`。

`agent_optimization_adapter.py` 将冻结的 reasoning 基线及固定采用版本的 Google 本地召回接入真实 Agent 作者 SYSTEM，使用实际首/末用户目标和工具名称查询，不把完整工具结果塞入查询；完整因果历史仍逐字交给作者。召回、实际请求、完整原生响应与派生收据使用现有检查点；学习观察保留完整时序对话和紧凑编辑发现，重复提示词/工具 schema/作者原生思考只留审计档。未知结果不标成功，不额外提炼或热改采用版；完整轨迹超出学习容量时由既有 needs_capacity 收据报告。普通已记录 Agent 优化不进入旧工具重放器；手工重放发布中心仍限其原支持环境。

`review_memory_proposals.py` 将同一次评审已经返回的通用经验增量保存到既有经验版本库并建立本地索引，不再发起提炼请求。可采用的文本完整保留冻结通用基线并追加增量，以累积标记和基线摘要认证；索引仍只登记新 Memory Items。来源收据绑定首稿和实际评审，允许 `no_update` 且不制造空版本；候选未独立验证，不自动采用或热改任务。先保存版本与索引待办收据，再建立本地向量，重放不重复新增版本。

风格上下文由指导员在已有请求中选择，原生回答的系统消息保留实际选中正文。经验分类存于来源元数据，先按已采用版本与交流类型过滤，再调用 Google 原排序函数；旧无标签来源作为通用，不改旧向量身份。Google 宿主指导 1.1 在一次提炼中给完整 Memory Item 标类，不新增付费分类器。

`planned_sft_reanswer.py` 读取已封存父版本与来源回执，认证所有选中父版后才允许作者调用。父模型绑定、端点、SFT 模板和生成配置保留，可更新作者经验并显式补充本次临时指令；后者在创建边界按选中候选校验一次，独立冻结并进入作者 system，不改长期经验或评审自身的规则。缺失来源、实际注入正文摘要不符、未知 system 或工具路径明确拒绝。原选区按已认证原始 blocks 拼接，保留作者实际收到的换行，不能用评审展示用的 strip 后文本替代。`sft_reanswer` 收据绑定前后问题、合同、选区、新正文及可选临时指令来源；窄的重复授权只允许已认证选中祖先的新版本，其他同题及子任务内重复仍拒绝。

Google 原版入口见 `reasoning_bank_source.py`（固定源码与原函数摘要）、`reasoning_bank_induction.py`（原 main + 模型/轨迹 I/O）、`reasoning_bank.py`（原检索 + 本地嵌入）、`google_reasoning_bank.py`（个人版本、采用和停用的宿主适配）。不改上游仓库，不把云/SRE 示例回退当成功。安装和实测边界见 [接入说明](../../../../docs/architecture/google-reasoning-bank-integration.md)。

新宿主适配 v2 使用 `workflow.memory_generalization@1.0.0`，在原版提炼的同一次请求中提供父经验和可迁移的判断目标；原始上游提示仍可审计，实际请求同时保存宿主指导。外层学习版本缓存与内层提炼缓存都绑定策略 ID、版本和正文摘要。完整 Memory Item 恢复为一个检索单元，不能将标题、适用范围与内容分开索引。旧适配可显式选择 `memory_policy_version=None`，已保存经验和冻结任务不改写。

明确的 `<no-new-memory/>` 结果存为带摘要的 `no_update` 学习收据，不创建空规则或空经验版，也不改变当前采用版；同一观察重放复用实际请求。官方观察批次按观察摘要和业务范围完成，不能套用自定义提炼的 batch_id 要求，也不再次领取已经处理的无更新观察。

经验版列表排除宿主的 `reasoning-bank-active.json` 索引文件；其他经验文件仍核对身份与内容摘要，不以跳过损坏版本恢复页面。

自动经验只作用于生成角色。`review` 只提供反馈来源，禁止提炼为评审版本或激活评审记忆；冻结配方时忽略旧的 review 检索配置。原生 SFT/多轮反馈归 reasoning，普通答案反馈归 answer，CPT 归 cpt；不会把生成经验串入评审 system。

指导员批量出口 `_directed_worker_batch` 与普通 `stage_items` 一样，发布前绑定实际作者节点的
冻结控制文字配置。待复核、隔离与缓存返回同样保留归属，不能因未通过质量检查而丢失规则；
原检查点、推理正文和质量状态保持不变。真实原生 SFT 待复核记录回放见 `test_node_control_text.py`。

Canonical 生成收据随已有可信响应详情及检查点保存，并由普通 SFT、原生 CoT 和逐轮回答投影。历史 styled/分阶段作者路径若未启用可信详情封装，仍不额外猜造训练档位；其底层请求收据不等于整段样本标签。扩展此类路径须同时设计独立 metadata 捕获合同，不能为捕获元数据改变 visible-only 协议或将模型 JSON 视作可信响应封装。

原生回答的请求前检查使用 canonical 映射后的供应商模式；映射为关闭时拒绝原生双通道生成。实际响应的控制收据沿原检查点保存，不能从模型正文中的同名字段恢复。

公开 system 注意事项 v7 复用 `NativeFeedbackAdapter` 的原作者绑定、参数、用量和检查点。工具为空的最终原生响应使用既有模型请求入口，但线上不声明空工具或虚构调用。普通工具请求仍要求有效工具。验证：`test_review_guidance_protocol.py`、`test_model_tool_calls.py`。

`CheckpointedDialogueAdapter(model_stage="multiturn")` 为已认证续跑显式指定回答与评审的模型、模板节点。质量、风格、对话契约和人工设计复核均复用原评审实现，不能受外层 `review` 执行阶段影响，也不切换线程的全局阶段。未指定节点时保持普通多轮请求原样。`test_dialogue_adapter_review_routing.py` 对比两条路径的实际完整请求与模型加载，验证五种评审请求一致。

新配方的回答范围投影由 `model_request_adapter.py` 在普通 SFT／多轮请求进入来源记忆之前应用，与原生回答共享 `domain/dialogue_context.py`。`dialogue_adapter.py` 仅对已冻结新版本的来源元数据传递合成／人工标记；无标记旧配方保持原请求。实际消息、规则与完整响应不改写，私有场景不再从 `task`、`requirement` 或备用来源记忆混入回答。

SFT 与多轮的既有评审上下文携带同一份 `answer_context_scope`，声明回答者实际可见范围。原始来源、设计合同及完整响应仍供审计；逐轮与整段评审无需从嵌套收据猜测来源权限，不增加评审调用或改变判定阈值。

`dialogue_adapter.py` 将已认证资料文本交给公共原生回答端口；原生 SFT 与多轮继续复用现有模型请求、调度、检查点和用量设施，不新建 CoT 调度器。多轮正文保持原始推理，发送后续问题时仍按现有合同分离历史答案和推理。

`StreamingReasoningAdapter.publish_native_cot` 使用共享的 `MappedRows` 对完整 SFT 做可重复迭代的逐条格式投影，不创建第二次模型请求、不把百万条记录载入列表。来源、原生推理、先前回合与质量状态随既有字段保留；缺失推理仍隔离。仅显式启用原生集成的新配方采用此路线。

正文 CoT 补写只使用供应商返回的可见正文，原生推理保留为请求证据；不从空正文的原生通道取替代值。v3 额外传递程序确定的工具决策／文本回答时点，传输、流式日志、并发和检查点仍复用同一请求运行时。

`workflow.conversation_reasoning_hints` 与 `workflow.conversation_reasoning` 共用输入节点的冻结模型和调度，分别接收提示正文和解释正文，由程序装配 `reasoning_hints` / `reasoning_content`。v2 用两个独立消息上下文并记录独立检查点、原生通道和实际用量；补写请求不继承提炼请求。历史只到当前响应之前，不要求模型包装 JSON，也不以原生通道代替可见解释。v1 保持原有单请求路径。

`experience_evolution_model.py` 使用组合根注入的节点模型客户端，一次严格 `submit_experience_rules` 提案提交；上游完整响应、原生提炼思考和 usage 先持久化再做本地引用校验。缓存身份包含输入、模板、提交合同和模型配置，重复输入不重新购买已完成响应。它不调用独立评审，不自动应用候选；版本库保留父版、实际用户编辑与原始轨迹。

`ExperienceEvolutionRepository` 接收组合根提供的当前用户目录，以追加文件保存经验版本、原始轨迹、父版本及来源收据。完整落盘后原子发布，已有版本不可覆盖；读取核对正文摘要，路径只接受版本 ID。它不调用模型、不更新工作流缓存，也不把候选标记为评审通过。模型提案端口由组合根另行提供。

同一库的 `observations.sqlite` 保存生产反馈及原始候选。内容摘要避免恢复时重复收集；
SQLite 事务认领批次，避免并行进化拿到同一份待处理材料。完整候选和审查原文保存在
观察存档；提炼 episode 只去掉重复的协议存档，保留完整对话和实际意见，并引用原存档摘要。
一次评审后的 `advisory_release` 明确不属于独立质量验证。批次提案沿用原模型请求缓存、
用户版本库和父版本谱系；这里没有新建进化模型或第二套调用调度。

阅读情景路线的三类文本请求复用原生双通道传输、SDK、节点绑定与检查点；程序装配字段，不让模型包装 JSON。回答请求逐字使用应用层形成的 learner messages，不再注入私有来源或制作指令。固定的系统／资料前缀保持稳定，续聊只追加已发生的对话；缓存命中由上游实际 usage 证明，不承诺永久命中或无限上下文。验证：`test_reading_session.py`。

`native_cot_messages.py` 将原生生成的规则、允许范围内的知识及不具权威性的修订稿放入系统上下文，真实对话保持原角色。新配方的短执行状态置于稳定知识前缀之后，不进入 learner 消息或训练字段；缺少版本标记的任务保留原消息。`CheckpointedModelRequest` 通过既有 `ChatClient.chat` 流式接收同次 `reasoning_content` / `content`，程序装配字段；不调用 JSON 修复、严格提交工具、前缀续写或第二位作者。思考关闭时请求前拒绝；未返回推理则保留答案并隔离，不能拿答案冒充原生思考。验证：`test_native_joint_cot.py`。

保真改写版本 2 在直接请求和来源检索两条路径使用 `edit_authored_candidate`。原始工具参数、编辑基稿和作者会话一并落盘；恢复不重购已完成调用。SDK/端点/并发/流式传输仍复用现有运行时。仅程序组装正文，答案不进入可编辑字段。旧任务仍提交完整正文，不自动升级。

`authored_edit_adapter.py` 认证原作者请求，复用 `CheckpointedReasoningAgent` 的严格工具传输、并发限制、流式日志和检查点。模型、端点、账号、API 格式、推理配置或节点绑定改变时在编辑调用前拒绝切换；原请求只持久化整体身份摘要，不保存凭证明文。严格提交检查点新增可选 `author_session`，旧缓存不迁移，训练导出不受影响。消息前缀及工具声明是否一致、实际供应商 usage 分别记录；相同前缀是复用条件，不是命中承诺。编辑返回结构有效仍需原业务质量验证。

`native_feedback_adapter.py` 将原生作者会话续接到该会话的 SFT、多轮或 CoT 节点。它复用 `author_session` / `author_identity`，先认证原模型和逐字消息前缀，再交给既有工具请求边界校验真实工具调用与回执。只接受已开启思考的 Chat 工具客户端；单次传输沿用原输出上限、温度及共享调度，最多请求一次。应用层负责提供审查反馈、处理工具调用及判定结果，适配器不制造工具调用、不把反馈改写成历史原生推理。最终回合仍保留工具声明，以保留上游对历史推理的处理语义；只切换为 `tool_choice=none`，不关闭思考或强制调用指定工具。返回的 `author_continuation` 标明原消息前缀、节点和工具声明是否保持一致；新增工具会改变提示前缀，不能据此承诺缓存命中。验证：`tests/test_native_feedback_adapter.py`。

会话状态和工具调度继续由既有用例及认证检查点承接。未引入额外图执行器或第二个检查点库，原始扩展字典、工具失败和取消语义保留。

配方 39 在资料加载与消息投影前应用用户任务范围；只有明确限制到可见选段时才从该次请求排除教师全文、包引用和全文引用。资料原件和缓存不变。推理及原生答案两阶段均携带程序解析出的答案语言与范围，不能从双语推理猜测答案语言。核查与角色投影继续使用既有实现；验证见 `tests/test_authored_task_contract.py`。

配方 36 的 `authored_submission_version=1` 使用严格工具提交完整推理及证据结构，原生答案续写仍走原通道。完整工具响应先保存独立检查点，再由程序组装记录；本地字段失败恢复时不重新请求。普通节点与可选来源检索均接入同一合同，流式日志、使用量和原生思考保留。旧配方不迁移；只有新建且固定到官方 DeepSeek Chat 的生成中推敲任务自动启用。

配方 35 将显式配置的思考要点移动到真实对话和阶段合同之后的 system 消息，只放一份。原生答案续写仍仅接收 final 专用要点；资料前缀、真实历史和完整原生推理前缀不变。适配器读取冻结的用户规则，不擅自补默认规则。配方 34 及以前保持旧位置；验证见 `tests/test_reflection_guidance_placement.py`。

配方 34 的 `authored_stage_contract_version=1` 在完整真实对话之后追加当前撰写阶段的系统合同。`model_request_adapter.py` 保留资料前缀、实际用户原话、历史回答及原生推理前缀；旧配方不追加，新合同不进入训练导出。真实 SDK 与旧任务兼容验证见 `tests/test_authored_stage_contract.py`。

`generation_source_adapter.py` 复用原请求角色投影、冻结提示词、共享并发、流式记录和逐回合检查点，工具传输复用 `CheckpointedReasoningAgent.prepared_tool_turn`，不加入评审身份。`generation_source_search.py` 使用 SQLite FTS5/BM25 索引已认证资料范围，最多保留四份进程内索引；该缓存可重建，原资料和请求收据仍持久保存。关键词检索不等于语义向量检索；此版本不调用嵌入服务、不联网补资料、不认证生成质量。验证见 `tests/test_generation_source_lookup.py`。

配方 33 的生成中推敲通过 `structured_response_attempts=1` 关闭 JSON 失败后的整段重采样，原生答案续写同样只尝试一次。失败保留流式记录及已有推理；旧配方的重试和检查点不变。策略由生成用例决定，适配器只透传到模型端口。验证见 `tests/test_integrated_reflection.py`。

新配方 28 / 清单版本 6 固定 `workflow.cot_check_agent@1.4.0`，仍通过现有模型请求端口、共享并发限制、流式日志和检查点运行。旧配方 27 保持 1.3.0；已保存任务不自动升级。

配方 27 / 清单版本 5 固定 `workflow.cot_check_agent@1.3.0`，继续通过原模型端口、共享并发和可恢复原生工具会话执行。环境状态和工具顺序属于用例/领域层，适配器不增加第二套 Agent 循环。旧配方 26 的 1.2.0 提示词和检查点保留；两个配方均列入运行时支持版本。

版本 4 在 `CheckpointedReasoningAgent` 中显式开启完整 Chat 响应的坏参数反馈。原始参数、原生推理与恢复记录保留，错误参数不执行，后续回合仍经共享并发和检查点。旧版本合同不变，配方 26 冻结新核查模板。

`reasoning_agent_adapter.py` 将版本 3 核查会话接入 CoT 节点的冻结提示词、模型绑定、原生工具协议、全局模型并发/冷却控制及可恢复请求。准备好的工具回合可显式指定 `model_stage` 以继续原节点作者；默认 CoT 的旧检查点键不变，其他节点的键包含阶段与冻结绑定。它只做一次模型工具回合，不承接 Agent 决策循环。旁路流式记录与用量仍使用现有日志，全部工具回执保留在审核证据中；不向训练答案添加检查表。尚未以真实付费请求验证新调度的延迟或质量，不能把本地回放测试当作模型效果。

按需读取仍通过已有来源包加载与投影，认证缓存内容并遵守指导员选定的行范围。整份资料保留行号视图，选定范围保留对应原文；过期焦点文本和原始解析回执不混入核查来源。范围越界失败，不回退为整份资料。

`checklist_adapter.py` 将返工后的证据自检固定到 CoT 节点的模型与提示词。它不实现自检规则；调用仍复用原请求检查点与模型并发调度。

`driver.py` 的 `FilesystemWorkflowRunDriver` 处理对外运行端口。只读状态查询不会加载模型执行引擎。

`execution_runtime.py` 提供两个明确角色：

- `FilesystemRunSession`：运行锁、最新状态、快照核验、持久化结果、已过滤错误。
- `CheckpointedBatchRuntime`：输入记录、磁盘候选、单阶段执行、最终打包及完成事实。

生产失败保留明确的内部异常类型或业务错误码；只有已分类的模型请求错误才展示为服务故障。输入全部隔离的任务仍封存零产物报告，不补造指导员执行记录。回归见 `tests/test_director_delivery_audit.py`。

它们连接旧 `TrainingWorkflowRuntime`，不决定普通批次的阶段顺序。该顺序属于 application。存储文件格式、恢复检查点和部分交付策略必须兼容历史任务。

| 文件 | 责任 |
| --- | --- |
| `conversation_import.py` | 有界调用独立转换器、核对输入未变与输出收据、原子暂存和复用持久资料缓存 |
| `generation_adapter.py` | 已认证来源、节点请求、生成检查点和流式推理交付；不承接生成循环 |
| `model_request_adapter.py` | 冻结提示词、来源角色投影、模型绑定、流式日志、响应证据与检查点适配 |
| `dialogue_adapter.py` | 读取并验证来源记忆；复用已有请求调度、角色、流式输出和检查点 |
| `production_adapter.py` | 轮次会话、落盘、事务提交、部分结果与最终交付 |
| `production_storage.py` | SQLite 来源窗口、按收据选择的流式产物集合 |
| `production_batch.py` | 一个窗口的检查点节点执行与上游质量证据保存 |
| `production_runtime.py` | 旧运行时接入钩子、规划检查点、收据校验、去重索引和核验后对账 |

`production_runtime.py` 中的兼容方法把调度交给应用用例。不要向这里重新添加轮次主循环。`lib/infrastructure/workflow_production.py` 仅保留同一模块的导入别名。组合根向生产适配器注入数据集域的磁盘索引，适配器不直接导入邻域实现。

不要记录原始供应商异常，可能包含密钥或原文。不得因“已有检查点”跳过导出核验。验证包括工作流、取消、恢复、批量生成和凭据阻断测试。

`CheckpointedModelRequest` 的旧客户端和提示词钩子由 `bootstrap/workflow_requests.py` 注入，保留历史测试和调用方替换点。不要在适配器中重新加入 SFT/CoT 或请求重试循环。检查点键、端点身份、提示词版本、响应证据和原生推理字段都继续使用已有合同。

`ExternalConversationImporter` 不解释厂商事件格式。DSH 读取器位于 `plugins/dsh-dataforge`，核心只校验规范 JSONL 和版本化收据。临时输入与输出目录隔离，导入不执行记录中的工具或调用模型。`tests/test_conversation_import.py` 覆盖收据、篡改、重复导入、路径和文件名碰撞；`test_dsh_import_ingestion.py` 覆盖后续训练输入规则。

`read_source` 与 `source_signature` 为重启后的导入认证提供有界、拒绝链接的来源读取，以及来源和既有 `ready.json` / `report.json` / `normalized.jsonl` 的路径、文件身份、大小与修改时间指纹；任一文件变化使应用层成功缓存失效，恢复不调用转换器、不写入第二份会话。

配方 29 对应显式 `evidence_policy=1`，冻结核查模板 1.5.0。资料原件认证只读取当前运行 inputs 快照并比较冻结 SHA-256，不相信传入的已认证标记。核查的稳定资料前缀与动态任务分离，复用供应商前缀缓存；完整收据使用现有原子检查点。旧配方 28 仍固定 1.4.0。

证据策略 2 仍通过当前模型端口及文件检查点运行；配方 30 冻结模板 1.6.0。引用与数量规则位于 domain，不在 SDK 适配层猜测单位或修补模型结论。

## 分段指导作答的租约与恢复

`guided_llama.py` 在获取端点与全局租约后才发送生成请求。某个租约未能按时取得时，`guided_answer_records.py` 将该题列入 `awaiting_capacity`，单列 `admission_timeouts`。下次运行同一批次会使用原请求重新排队。请求、每次等候和最终响应保存在同一检查点。

旧收据必须匹配冻结任务、题目、角色和轮次，且所有历史尝试均明确记录了调度器的 `ModelQueueTimeout` 与 `model_request_queue_timeout` 代码，才能自动续排。HTTP 读取超时、缺失响应的在途请求和带有此类历史尝试的检查点，仍需确认后使用 `--retry-interrupted`。运行 `tests/test_guided_answers.py` 可验证占满租约后的恢复及读取超时的处理。

## 显式原生多轮续跑

`CheckpointedDialogueAdapter(model_stage="multiturn")` 在已认证返工分支中固定原作者节点，复用现有请求、并发、用量和检查点，绝不切换共享运行时的全局 stage。指导员继续使用原有 director 请求入口；每轮与整段校验仍由现有用例执行。支持范围、旧稿和复用摘要见 `ContinueNativeDialogue`；不把一般 terminal resume 当成重生成。

## 可核验的教师反馈

显式使用 `--protocol-version 4.10.7` 时，行为预测复用本地 `--coach-url`、`--coach-model` 和两者的并发租约。运行清单记录操作角色和端点的映射。每次预测占用紧随公开披露的学生轮次对应的 `NNN-behavior_prediction.json`，检查点保存完整请求、原始响应和用量。重启复用已完成的请求，首答和独立的签发算术教学流程照常执行。

导出会从该轮之前保留的学生片段、已核实结果及连续公开提示重建预测输入，再对照程序实际送出的指导、学生的原始请求和答复。预测结果与实际表现的逐轮对照见 `feedback.jsonl` 的 `following_behavior_prediction`。运行摘要的 `behavior_predictions` 按动作与结果分别统计吻合程度，`usage_by_role` 单列实际新增及复用调用。预测器的文字依据保存在相应检查点。采用附加指导的观察保留教师和预测器的共同参与，教师单独归纳与晋级仅使用可归属于教师的结果。回归见 `tests/test_guided_local_steps.py`。

教师自撰提示实际送达后，原学生的后答可能给出了正确中间式，同时仍有实质缺陷。重新观察会检查同一学生的历史回执、已公开内容、当轮计算原文和题源算式。能绑定两端原文位置且此前未出现的中间式写入 `evidence.attributable_intermediate_calculations`，供披露教师归纳下一次怎样提示。事件沿用原 ID、整稿处置与来源版本，`learning_scope=checked_intermediate_in_mixed_reply` 单独标记这份有限证据。已消费事件不会再次排队。混合观察不提供迁移晋级成绩。Google 的二元归纳模板在单独使用这类案例时，判定范围是整份交付尚未证实，投影同时保留已复算的局部进展。

`guided_teacher_feedback.py` 核对冻结输入、模型请求与响应、已公开的提示，以及学生下一次请求实际收到的文字。SQLite 按真实回执指纹增量记录；原文及出处可从观察清单和题目回执复查。程序推荐、未发布、未收到下一答、评审不一致和仅由评审提出的新方法保留各自状态。首答复用时可显式提供原始父批次，复用原有回放验证用例核对字节和哈希。各版本的关系和上游真实归纳请求仍由现有 Google ReasoningBank 经验库保存。
跨运行复用遇到已回放的回执时，可为 `--reuse-matching-from` 加上可重复的 `--reuse-original-run`，逐级指定实际来源目录。每一层须匹配已冻结的清单、同题同角色的请求、回执文件摘要及整份原响应。缺少原件或哈希不一致时保留中断记录。新回执保留直接来源，被引用的回执继续指向上一级，可以一直查到真正产生输出的请求。
