# 审核规则

### 阅读主编的工具决定

`document_submission.py` 只在空批注连续覆盖同一轮的完整相邻段落时，将合并范围还原到各段。带文字的合并批注无法确定要修改哪些段落，重叠、缺句、跨轮的范围也保留原状交给校验器处理。原始提交和实际修改授权可以分别追溯。

`reading_commands.py` 统一选择阅读协议、当前可用的编辑范围和允许的操作。模型实际看到的工具、应用执行和入库前的收据回放都使用这一份定义。检查修改历史时，先核对每轮的选区、操作和修改后的稿件，再核对最终决定。

新阅读配方由 `reading_commands.py` 解释 `admit` 随附的等级和依据。等级来自工具参数，`review_repair.score` 为空。S 表示充分准确，A 表示可用且有改进空间，B 允许推导中与主线无关的局部瑕疵。B 仍可按收据单独移除。可追溯的引用仅证明定位成立，不能证明陈述正确。

`guided_release_valid` 按每次受审原文、实际操作、配对经验回执和版本变化复验，不能凭等级字段补造放行。多个来源编号可指向同一判断，保留原裁决及全部有效出处。写权限仍仅限主选区及明确委托的其他选区。

分级阅读协议 v2 的 `review_document` 保留缩写所在句的完整选区。直接编辑支持同栏连续编号和唯一跨句引文。遇到同句重复时，通过同稿摘要、目标编号和保护编号辨别副本，回放时核对替换内容和字符范围。裸引文有歧义仍要澄清。旧协议的断句和编号不变。验证见 `tests/test_passage_revision.py` 与 `tests/test_reading_restore.py`。

新配方冻结 `retained_group=1`。跨句委托中，主编有时将多个只读编号放在 `retain` 字符串里的 JSON 数组中。全部编号须在当前稿中且与写入目标互斥。作者能看到整组受保护的原句，回放需核对原始委托和保护范围。旧配方继续使用原来的单选协议。验证见 `tests/test_reading_editor_linked.py`。

### 其他路线及旧阅读任务的自动入库分级

新建原生 SFT、多轮问答和对应的 CoT 投影使用内置引导评审时，配方冻结 `admission_version=1` 和 `GRADED_ADMISSION_V1`。评审沿用原有调用和证据编号。旧任务、个人评审模板、人工审核和建议模式不追溯分级。

- S 为五项满分，A 为其余达到原通过条件的记录。
- B 保留每轮正式答案正确、主线有据、只有推理旁支局部出错的记录。审查员明确同意交付，正确性 5，推理 3 且标明推理存在错误，其他项仍须达标。核对依据随 `checks` 和 `verdict.reason` 保存。缺少轮次证据、有实质争议或末答检查失败的稿件不能靠 B 入库。
- `guided_release_valid` 从已核对的原始决定重算等级。未评审、未获准或资格被后续去重撤销的行不参与入库分布。B 计入可交付数量，单独记录为 `accepted_with_caveat`，不计入严格通过，不自动成为成功经验或偏好对的优选答案。

导出见 [数据集用例](../../datasets/application/README.md)。验证见 `tests/test_guided_review.py` 和 `tests/test_workflow_production_lead.py`。

`reading_attribution.locate_reader_quote` 将盲读时引用的题面原文定位到同轮连续的 U 编号，返回原文切片和从零起算、左闭右开的字符范围。排版空白可折叠，重复或不连续的引文不能唯一定位。`trace_claims` 分别定位推导 R 和回答 A 中的原话。同一部分有多处命中时用 `ambiguous_sections` 标出。批注中 U 指向题面，S 指向独立解读。未知编号对应 null，已知论证没有可定位的题面引文时对应空列表。命中只证明出处，判断是否成立仍须另行核实。验证见 `tests/test_reading_attribution.py`。

新建分级阅读允许领导将一个替换片段随修改依据一同提交。`_matches_passage_receipt` 会核对替换正文及前后稿。作者拒改时，`resolved_author_objection` 用同稿原句、关联位置与同次提交的核查证据确认领导是否明确撤回质疑。作者的异议本身不改变评分。

`reading_restore.py` 为阅读稿提供可逆的局部回退。首次送审时用原文、当前稿摘要和片段偏移验证整份差异可复原工作草稿，领导只看改动两侧的正文。选择 `restore` 后一次性恢复指定片段，保留其他内容。导出时 `guided_release_valid` 重新核对选择、收据与复审。验证见 `tests/test_reading_restore.py`。

`reading_submission_feedback` 在拟放行的阅读提交只多写了核查项或疑点的额外属性时，合并提示协议错误和仍未核实的原句。只携带已声明的疑点字段。评审须在原对话一次性重新提交，先前的无效提交不能授权放行。

`review_dialogue.review_field_conflicts` 在阅读工具拒收后根据本次提交协议定位错误字段。反馈只包含路径、规则及允许的字段或预期类型，不能据此补造分数、证据或放行意见。验证见 `tests/test_guided_review.py`。

`guided_review.resolve_reading_selection` 只解释评审主动选中的编号。依据来自本轮或之前的用户原文，主改句和保护句必须属于当前受审轮的推导或答复。编号不授予改写整栏、跨轮修改或动用保护片段的权限。逐字片段无法定位而补选整句时，原片段的替换正文失效，只将新位置和修改建议交给作者。选区仍经普通返修分支验证。

`revision_issues.reading_revision_brief` 在同题返稿时列出本稿新增或改变的句子、旧委托要求保留的片段和当前未决项。旧保留项仅供重新判断，不代表文字仍在本稿，也不授予修改权。核查目标与交付判定使用同一套引用定位。

`guided_review.reading_release_basis` 只在新阅读编辑协议中复用当次已提交的逐项依据。只有明确放行、仅缺总评、各项字段合法且评分和证据检查成立时才复用。原评语必须逐字保留，仍需处理同会话的未决分歧。验证见 `tests/test_guided_review.py`。

`revision_issues.reading_peers` 按同轮同栏原句追踪同一核查中未改动的另一处陈述。复审如要认定保留有理，须单独引用当前编号并给出核查。关联不扩大编辑权限。验证见 `tests/test_guided_review.py`。

`answer_delivery.answer_lines` 按原答复的实际换行列出每行包含的片段。阅读评审可据此区分句子编号和项目数量。多句可同处一行，缩进的续行可以共享编号。验证见 `tests/test_guided_review.py`。

阅读联动返修由 `revision_issues.linked_selections` 解析同轮的额外 R/A 原句。复审时，`unchanged_reading_issues` 以原句重新定位仍未处理的实质疑点。导出验证从历史委托和受审原稿重建选区，重放两个字段的修改并核对交付内容。验证见 `tests/test_passage_revision.py` 和 `tests/test_guided_review.py`。

阅读评审 V2 的 `revision_issues.unchecked_reading_issues` 在同稿中对齐疑点与核查。涉及正式答复时，仅核查相邻推导不足以解除疑点。实质分歧需有针对同一断言的明确核实，不能靠清空列表消失。纯措辞建议不触发额外调用。验证见 `tests/test_guided_review.py`。

`revision_issues.reading_check_targets` 与审核判定共用原句定位规则。每项 `issue` 从 1 起对应一条未决疑点，`one_of` 列出本稿可核对的编号。仍涉及答复时核对 `checks.claim`，仅涉及推导时核对 `checks.inference`。失效编号单列。若核实后撤回实质疑点，`watch` 还须标为 `resolved` 并引用同一核查编号。

`reading_check_followup` 在新阅读追问中合并指向相同原句集合的核查目标，保留更严格的撤回条件。`issues` 对应本次 `reading_issues`，`open_checks` 沿用返稿 `revision_brief.open_checks` 的编号。两组编号都从 1 起算。原始疑点和逐项判定不合并。

新目标启用 `issue_tracking=1` 后，领导可在 `watch` 记录多个疑点，一次只委托一处具体修订。`revision_issues.py` 从同题历史重建 `revisit`，在返稿里按轮次、字段和原文找回旧引文，同时带回与修订点关联的检查。编号只在各自稿件内有效。原文仍在可能是旧评语有误，找不到原文也可能只是换了说法。领导在原对话中结合推导和正式答案决定下一步。疑点随请求与原始工具提交存档，训练消息不包含这些记录。回归见 `tests/test_guided_review.py`。

目标任务通过 `goal_review.py` 将主审的 `release`、`check`、`repair`、`hold` 和实际评分接入逐轮核查。没有明确决定或缺失分数时不推测结论。`guided_review.py` 复核原始提交和逐轮证据，只有明确请求 `check` 的合格稿需要额外的独立末答凭据。旧配方沿用原先的双审合同。对应验证见 `tests/test_guided_review.py`。

`review_dialogue.py` 在本次可用的证据里定位可能被评语忽略的片段，位置匹配只用于追问。仅在已有明确决定、其余字段符合原结构时才允许单独补交缺失的分数或保留引文。

`preference_comparison.py` 按样本身份固定 A/B 顺序，校验一次提交的双份评分和偏好方向。合成对照沿用原有的引文、偏差类型和推理约束。经认证的同题失败稿保留完整推理与原始依据，仍要核对本轮评分和分差。收据绑定两侧正文、分数、比较依据及来源，拒绝时不交换标签或调整分数。验证见 `tests/test_contrastive_preference_pipeline.py`、`tests/test_preference_revision_v3.py`。

仅复用已审失败稿时，`reviewed_failure.py` 也会核验原生 SFT 同次评审收据。只有真实返稿和首稿同题、原始工具提交明确拒绝首稿、正确性与推理均低于 4 分且推理判为无效时，才保留首稿作为负例。仅资料支持不足、缺少原始提交或缺少完整推理都跳过。第二版来源收据绑定原始两稿和首审记录，A/B 评审看不到首审决定。返稿仍须赢得比较并满足质量和分差要求。验证见 `tests/test_native_preference_failure.py`。

`native_review_examples.py` 为启用多轮示范并沿用默认模板的新任务分支冻结审查练习。原生 SFT 采用同次进化提交，多轮采用整段建议评审，混合任务按目标选择协议。审查员分别练习保留正确内容、区分混合建议中的有效部分和拒绝把未验改稿当作成功经验。练习独立于作者示范，旧任务和自定义模板不追加。验证见 `tests/test_review_evolution_transport.py`。

第四版起把小结和附言纳入同一次审查。正确的中间值不能抵消结论里的方向、日期或条件错误。第五版还区分同一对象前后的变化与同一时间不同对象的差距。评审员提出替代说法时也要核实依据。事实等价的语气差异可以保留。确认改进时，用同一首稿、原生推理和证据分别检查错稿能否退修、正确稿能否保留。未经复审的改稿仍然单列。

`review_evolution.py` 持有新原生 SFT 同次评审合同：质量决定、本题临时提醒、可选通用经验提案分别提交，字段封闭；Memory Item 的 Markdown 由程序从语义字段生成。首稿通过就结束，需要修正时只生成一份未经再次评审的新稿。新稿收据绑定首稿、完整原生推理、同次评审、经验提案及派生 system 快照，质量状态保持 `not_assessed`；打包和恢复复用精确收据，不重新购买评审。验证：`tests/test_review_evolution_contracts.py`、`tests/test_native_sft_review_evolution_application.py`。

工具提交使用扁平质量字段、临时提醒和经验语义字段；程序严格核对字段后组装既有嵌套业务对象，仍执行原质量、非空内容及经验适用条件校验。供应商 Schema 不使用其不支持的长度或数组数量关键字；历史嵌套合同继续保留。

`advisory_policy.py` 验证新冻结 `review_advisory_policy_version=1` 的按政策导出收据：候选正文、评审配置和完整原意见必须分别匹配哈希，状态为 `released_advisory`，不把拒绝或未决意见改成通过。结构与文件完整性仍由各边界验证；无该策略的历史配方沿用原资格判定。验证：`tests/test_advisory_release_binding.py`。

`checkpoint_parent.py` 定义未封存任务的不可变检查点评审来源。
该来源只能选择原候选进行零返工评审，不能人工批准、改正文或替代已封存的跨格式谱系。
`repair.py` 对它与原 `revision_context` 分流，旧的人工作业认证规则不变。

`consolidated_claim_review.py` 的审计 v6 将同一助手轮集中评审，允许明确列出的多个单元共享依据与前提；程序展开后仍通过既有逐单元、逐字来源、条件和全覆盖校验。原分组响应、程序展开及兼容校验产物分别保存，不能称为独立的两次模型审查。只对实质反驳或证据不足的具体单元进行一次集中复核，完整原文和来源继续可见；未决、不完整与伪造依据不能通过。认证绑定原始回执和确切请求，旧 v1–v5 收据不改写。`resolved_claim_assessments` 供待复核判断与返工反馈读取复核后的决定，完整发布认证仍由 `validate_consolidated_claim_audit` 负责。验证：`tests/test_consolidated_claim_review.py`。

`control_text_suggestions.py` 为同一次评审提供附属匹配建议合同。仅明确开启的 v3 配置参与；
旧配置缺少 `review_suggestions` 时保持旧请求。模型只选择来源编号、已有规则及精确原句，
候选哈希、消息字段和字符位置由程序绑定。逐轮评审只可见当前受审轮的开头，不能引入未来轮次。
建议只向已启用、未设置替换文本的规则增补原句；正文引用、越界原句、孤立短词与已有匹配的
短子串不进入待确认列表。新增写法像手改匹配一样清理旧自述字段和值，不能冒充已知数值。
这里核对的是证据和操作范围，不宣称同义关系已获证明。原质量合同和内容缺陷判定保持独立。

`generation_control_history.py` 在人工或模型改写后退休受影响的生成档位收据。逐助手比较实际前缀与响应，未改轮次保留；变化的回答及后续受影响上下文不沿用旧标签，原收据进入历史。单纯重新评分不改变标签，也不会把评审模型档位当作回答档位。

窗口请求中的条件登记仅是提示，不是事实来源。`project_review_window_hints` 在模型可见视图中只携带当前窗口的登记，保留完整原文、推理、全部单元锚点与来源，并用 `condition_ledger_view` 标明完整登记的哈希。完整登记与引用验证仍保留在原始请求/审计中，避免每个窗口重复携带全部长登记而误触上下文上限。此投影不修改输出上限或上下文预检。

`sft_review.py`、`corpus_review.py`、`preference_review.py` 定义各类内容的可审核形式与决定规则。`review_queue.py` 和 `review_audit.py` 定义队列、身份与审计合同。

这里不能读取样本文件、创建版本或调用评分模型。规则必须可用普通 Python 值验证。保留多轮消息、推理与证据对应关系，不通过删字段让审核通过。

| 自动评审规则 | 责任 |
| --- | --- |
| `repair.py` | 评分修复配置、显式返工输入与历史 CPT 评审策略 |
| `candidate_content.py` | 可编辑内容、不可变工具事实、训练表面校验及原生推理谱系；共享修订入口经 workflows 合同将改写后的导入收据保留为输入历史 |
| `reasoning_history.py` | 原生 prefill 的历史证据随实际内容变化退休，保留原文审计 |
| `automatic_rules.py` | 已冻结配方中的语言、推理和知识运用要求 |
| `wire_schema.py` | 完整 JSON Schema、普通评分合同与不回显原文的字段诊断；旧 schema 路径只转发 |
| `source_reference_diagnostics` | 为无效引用指出引文逐字存在的真实资料路径；不替换引用、不做模糊匹配，重试仍须重新通过原校验 |
| `claim_windows.py` | 原文不变的评审窗口、引用绑定、全量覆盖与保守汇总；原始窗口响应和程序组装结果分别保存 |
| `preference_feedback.py` | 保留正负例原始评分；把既有分差阻断原因明确反馈给修正，原问题不变，两侧已有推理字段禁止丢失 |
| `claim_repair_feedback.py` | 认证完整 v5 评审后投影争议原句、字段位置与关联条件；评语仍是意见，不是事实，过期单元不能套到新正文 |
| `context_quote_feedback.py` | 在格式重试中定位不精确的上下文引文，给出真实字段与有限的逐字原文；不模糊匹配、不自动改写评审或替引用补字 |
| `training_lineage.py` | 为经认证的同一任务保留跨 SFT/CoT/DPO/ORPO/RLAIF 格式身份；不以相同题面或资料来源代替谱系证明 |
| `preference_candidates.py` | 正负角色不交换；独立评分与偏差设计分开。新类型核验绑定用户概念原句与回答中的发散转折；合成负例另核对短推理比例 |
| `reviewed_failure.py` | 重新认证完整评审，选择同题、同工具事实、任务与推理均失败的原稿；保存来源与完整正文，不把待复核、格式/连接错误当内容负例 |

规则文本和版本分支沿用旧任务合同。这里的 `candidate_digest` 与既有 canonical JSON 哈希完全一致，不能换序列化算法来“统一”旧缓存。

`preserve_provider_reasoning` 同时接入导入收据的纯变化规则，供修剪、人工修订、自动返工和原生重生成共用；不改变评分、生成正文或审核决定。来源范围、原收据保留及无修改兼容验证见 `tests/test_imported_reasoning_provenance.py`。

版本 3 的修正反馈可包含窗口质量意见，即使所有事实单元通过，也不能漏掉互译或核查不满足要求的判定。评语仍不是事实。复用真实负例时原文及推理不可更改；候选修正后再重新评分双方并核对原分差，审核证据只进入管理记录，不混入训练回答。

维护者修改决定语义时，同时覆盖来源变化、无效决定和并发冲突测试；存储锁实现属于 infrastructure。

`claim_review_transport_version=1` 仅在新配方启用。窗口保留全部候选、推理、可见历史与来源，只限制每次返回的判断范围；跨窗口条件仍可逐字引用。汇总必须重新通过原有完整条件合同，缺项、重复项、伪造引用和未决内容不能放行。审计 v5 保存窗口原始响应及其真实检查点，`assembled_response` 明确是程序汇总，不伪称单次上游响应。历史审计 v1–v4 不改写。验证见 `test_claim_review_windows.py`。
