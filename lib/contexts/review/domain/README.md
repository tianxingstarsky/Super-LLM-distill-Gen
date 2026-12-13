# 审核规则

`native_review_examples.py` 仅为已开启原生 SFT 回答示范、启用同次评审并沿用默认作者与评审模板的新任务冻结审查练习。审查员分别练习保留正确内容、区分混合建议中的有效部分和拒绝把未验改稿当作成功经验。练习独立于作者示范，旧任务、手工模板和纯多轮任务不追加。验证见 `tests/test_review_evolution_transport.py`。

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
