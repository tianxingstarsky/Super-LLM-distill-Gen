# 工作流

管理一次生成任务的创建、执行、恢复、停止和过程查询。数据集交付与人工审核分别属于 datasets 和 review。

## 本机师生对话与自动审查

使用支持聊天、工具调用和 `/slots` 的本机服务。一个槽位至少有 90,000 上下文，每次输出上限 32,768。默认连接本机 8080 端口。`--model` 填服务实际提供的模型 ID。先将题目保存为 UTF-8 JSONL，例如 `questions.jsonl` 的一行可以是

```json
{"case_id":"area-01","question":"一个立方体的体积是 1 立方英尺。它的表面积是多少平方英寸？请说明。"}
```

```sh
python -m lib.tutor_dialogue --input questions.jsonl --model MODEL_ID --output .dataforge/tutor-run
```

- 可加 `--prefix lessons.json`。文件含 `messages` 数组，以完成的教师答复结束。系统消息由本次协议提供。只给教师加载历史对话。请先核实教学样例确已修正，不要混入待测题和答案键。
- 可把现有推导放在同一行的 `teacher_work`，跳过教师首稿。若已有实际交付，再附 `student_answer` 作为第一份回答。单稿时直接送审。其他字段不会发给模型。学生在独立上下文中看到原题和当前解稿。仅学生写错时，它还会看到上一份交付和针对该稿的反馈。
- 新批次默认使用 `--review-mode answer`。审查员只收到原题与学生完整回答，独立核对最终结果。末答正确就放行，中间推导和附加说明的问题可留在意见里，不触发返稿或复核。结果错误、缺项或互相矛盾仍退回修正。证明题的证明本身就是答案。教师解稿和各份学生回答均完整保存。放行不保证推导正确。
- 新批次默认每题一份回答。仅在 `answer` 模式可加 `--answers 2` 或 `--answers 3`。各稿使用同一份教师解稿，各自独立作答。首稿沿用原设置，第二稿侧重如何发现解法，第三稿侧重取舍和边界。程序合并完全相同的原文，按题目和原文的摘要确定匿名顺序。审查员在一次审查中先核对末答，再比较正确稿的解释，直接采用选中原文。所有候选都未通过时，只对退回的那份做单稿返修和复审。审查没有给出有效编号时不会默认选第一份。
- 多稿任务在 `outcome.json` 的 `election` 中保存候选 `candidates` 和字母到数组下标的映射 `order`。下标从 0 开始。导入首稿的 `call` 为 0。初选通过时 `selected` 为获选下标，全部退回时它为空，`repair_base` 指向待修改的稿件。最终是否放行看 `status`。恢复时省略 `--answers` 沿用原数量，更改数量须用新输出目录。
- 选稿适用于同一解法有多种讲法的场景。三个学生回答共用教师的解稿，可能沿用同一个错误。新版优先看原文有没有解释关键做法的来由，旧的 1.9 批次保留原选稿提示。一次选稿可以包含计算器往返，实际请求数以 `calls` 为准。
- 如需筛选推导也可靠的训练样本，使用 `--review-mode full`。此时审查员同时看两份稿。恢复时省略此选项沿用批次原模式，包括 1.7 的全稿审查。切换模式须用新输出目录。
- 需要重新求解时，反馈回到原教学对话，重做解稿后再交给学生。只有交付出错时，只修改交付。每次改稿都重新审查。教师和审查员可以调用数值计算器，所有表达式及返回保存在 `observations`。历史工具代码不重放。工具不支持运行 Python 脚本。表达式不受支持时可在剩余次数内重新计算。正文里写出的工具标签不会当作工具调用或交付，允许一次带着已有返回重新收尾。

仅在全稿审查时执行以下检查。

- 程序先复算两份稿里能可靠识别的数值等式。有反例时直接把原式、位置和各边的值送回作者，记录在 `reviews`，来源为 `calculator`。这一步无需模型请求。未找到矛盾不代表证明正确，仍需审查员判断。
- 审查时额外标出两稿中不同的小标题和范围断言，附原文与行号。索引只用于定位，保留两稿全文。审查员先写证据，末行提交唯一决定。已明确纠正的试探可以保留，能举出反例且没有撤回的断言应退给作者。
- 部分审查意见既指出事实冲突，又以措辞或末答正确为由放行。程序依据中英文表述识别这类疑点，将该决定标为 `provisional`，请原审查员对照原稿澄清一次，计入总次数。再次冲突则以 `review_conflict` 保留两稿和反馈。措辞匹配可能有遗漏或误报，不能替代完整的数学验证。
- 数学解稿在送审前还会检查单行美元符号公式内的悬空乘号。原文片段与位置随反馈退回对应作者，保留原始收据。它只适用于完整运算式，讲解运算符本身的示例可能被误标。

### 让教师独立解题再竞选

通常选 `--teacher-drafts 1`，让一位教师从首稿继续修正。需要比较不同解法时选 `2` 或 `3`。请为不同组指定不同的输出目录。多路使用匿名选稿，单路使用下文的并列核对，两者的审查协议不同。

```sh
python -m lib.tutor_dialogue --input questions.jsonl --model MODEL_ID --teacher-drafts 2 --max-calls 8 --output .dataforge/teacher-pair
```

- 每题只提供 `case_id` 和 `question`。可共用 `--prefix` 中已完成的教学对话。各路教师重新从题目出发，开启高强度思考，互不可见。单槽服务会依次生成。各路使用相同的采样配置，确定性解码有可能产生相同解稿。
- 多路审查员只见原题与匿名的完整解稿，按末答核对，正确稿之间再比推导。原生推理、工具回执保留在各自的请求记录里。竞选直接交付获选的 `teacher_work`，不经过学生改写，`student_answer` 为空。不要与 `--answers`、`--review-mode full` 或已有解稿混用。
- 每题最多使用 `--max-calls` 次模型请求，包括所有独立求解、工具续轮、审查、返修与复审。最低为教师份数加一次审查。全不合格时只退回指定的那一稿，修改后单独复审。剩余不足两次就停止，不再派发无从复审的返修。
- 查看 `outcome.json` 的 `election.candidates`。每份完整解稿的请求区间为 `start_call` 到 `call`。未完成的稿件只在 `incomplete` 里记录区间，不参与选稿。完全相同的原文只展示一次。`selected` 只表示首轮选中，`repair_base` 是首轮退修的下标。最终以 `status` 和 `teacher_work` 为准。分析通过率时还需单独对照标准答案，所有未交付的题也计入分母。

### 单路教师怎样接着解

新建 `--teacher-drafts 1` 批次时，审查员同时读原题、当前解稿和验算记录。修稿时再附上轮稿件和分歧。程序将短符号串按位置展开，方便发现漏字、换序。审查员从第一处实质分歧给出反馈，指出哪些思路仍可用。教师收到自己的上稿和本题的反馈继续推导，交付可独立阅读的完整解答。旧题对话只用于首稿，教师不接收审查员的私有推理。

放行时查看 `reviews[].evidence` 中的题面、稿中、末答三处引文。程序只确认引文存在于相应原文，无法据此证明数学等价性或保证摘录就是最终结论。只有放行指令、没有有效证据的回复记为 `invalid_review`。退回后仍须留出一次修稿和一次复审。

1.14 要求修稿末答沿用已定义的事件代号，复审时单独检查条件有无变化。若整条公式引文定位失败，程序会兼容行内和块级美元符号、命令的双重转义及公式末尾的英文句号。仍须匹配完整算式，核查记录只保存原稿中的实际引文，原始审查回复另存。

1.14.1 还可定位带原文前后缀的单个公式。数字分子带括号时，单个数字分母的花括号可以省略，例如 `\tfrac{62}9` 与 `\tfrac{62}{9}`。多位分母、符号和周围文字不得改写。已归档的 1.14 审查决定保持原样。

遇到需要枚举、计数或列方程的题，可为单路的审查与续推启用可选计算笔记本。首稿仍使用原数值计算器。

```sh
python -m pip install -r requirements-tutor.txt
python -m lib.tutor_dialogue --input questions.jsonl --model MODEL_ID --teacher-drafts 1 --notebook --max-calls 8 --output .dataforge/teacher-single
```

笔记本使用独立 Monty 进程运行受限 Python，每次从空环境开始。代码上限 4096 字节，输出上限 2048 字节，执行时间上限 0.5 秒。使用 `itertools.combinations` 等枚举，精确分数表达式可交给 `calculate`。`fractions`、NumPy 和 SymPy 不可导入。仅接受实际工具请求，正文中的代码永不自动执行。一次工具往返后的模型续答也占用请求次数。

恢复时保留 `--notebook` 和原目录。计算收据按题目和代码复用，可在 `observations` 中查到调用序号、作者和结果或错误。核对时要看代码使用的条件，执行成功也可能算错对象。已被后续请求使用的笔记本收据缺失或被改动会中止恢复。1.11 至 1.13 的任务按原协议回放，需另建目录启用新版。

审查员可集中调用一轮工具。续推时，若首轮计算有误且剩余请求能覆盖收尾和复审，教师还可更正一次计算。是否继续由模型决定。计算过程和工具错误都保留，复审可以区分不同角色和轮次。

### 其他运行与恢复说明

- 走学生交付时，`--max-calls` 每题至少为 3，且须容纳教师首稿、全部候选和首次审查。以 `--answers 3` 为例，从原题开始至少需要 5 次，已有教师稿需 4 次，同时提供教师稿和第一份回答需 3 次。任何一题预算不足都会在批次开始前报错。工具续轮只能使用留足交付和审查后剩余的次数。
- 默认每题共 8 次模型请求，含工具续轮、返稿与复审。可用 `--max-calls` 调整。开始审查时若至少剩 4 次请求，计算器续轮会为可能的教师修正、学生重答和复审预留 3 次。遇到工具标签误写入正文时，收尾请求可能占用预留次数。教师只剩最后一次改稿机会时，保留本题已有推导、反馈和计算记录，移除旧题的工具演示，直接交稿。剩余次数不够完成下一次交付与复审时，保留未通过稿，不消耗最后的零散次数。批次全部放行时退出码为 0，有未通过题时为 2。
- 查看每题的 `outcome.json` 和按序号保存的请求。只有 `review_passed` 代表审查员放行。它不等于独立核验，也不会直接写进训练集。预算耗尽、正文截断、工具或审查格式异常均不放行。原命令可恢复已确认请求。请求状态未知时先核实服务端记录，避免重复派发。输入、角色或收据不符时停止恢复。

入口和维护分工见[功能目录](../../../docs/architecture/agent-features.md)。定向验证使用 `tests/test_tutor_dialogue.py` 和 `tests/test_tutor_calculation.py`。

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
