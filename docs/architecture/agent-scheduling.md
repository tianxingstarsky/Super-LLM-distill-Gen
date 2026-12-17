# Agent 生产调度

![自动评审、原会话追问、作者返修与交付收据的关系](agent-scheduling.svg)

[放大查看调度图](agent-scheduling.svg) · [各角色提示词与维护入口](agent-features.md) · [多轮问答工作流](../../lib/contexts/workflows/README.md)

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
