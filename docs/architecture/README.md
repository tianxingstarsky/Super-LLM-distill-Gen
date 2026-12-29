# 架构维护记录

[Agent 生产调度图](agent-scheduling.md)展示生成、同稿追问、独立末答检查、作者返修和跨题经验如何衔接。

[教师批次总审](tutor-batch-supervision.md) 说明如何从历史收据、参考答案和训练导出发现系统性缺陷，按需委派独立盲解。

[数学评审的多轮校准](reviewer-calibration.md) 说明如何从分歧提炼候选笔记、冻结未见题并做同题对照。

[数学工作单元的改造计划与验收](tutor-evidence-acceptance.md) 说明答案边界、自我质疑、元验证、纠错追踪和外部评测。

已有 Agent 轨迹的流程与 CoT 编辑、免重放的一致性边界、Google 经验与官方样本见 [Agent 轨迹优化](agent-trajectory-evolution-2026-11-03.md)。原工具与最终答案保持归属，待确认的流程建议不冒充已执行结果。

知识为主、资料问答按概率穿插的节点配置、真实生成范围、逐题冻结与历史兼容见 [混合问答路由](mixed-qa-routing-2026-11-03.md)。画布路线共用原有 SFT／多轮模型，不增加路线选择调用，也不按固定数量凑比例。

同题中文原生推理、首轮固定工具与接口、三处局部补丁，以及两次实际调用的费用和用户接受的草稿差异见 [中文局部编辑实测](chinese-native-local-edit-2026-11-03.md)。没有新增评审或整篇重写，按普通可用候选保留；未评审不等于因轻微措辞被拒绝。

知识问答推理的派生编辑、程序段落定位、原上下文自编辑，以及缓存和语义保真的实际边界见 [知识表述编辑验证](knowledge-reasoning-editor-2026-11-02.md)。该功能仍是独立验证，未自动开启生产节点或默认导出。

原生输出重复短语的历史回灌、合成场景来源、完整请求观测与多模型控制边界见 [输入溯源记录](request-provenance-2026-11-01.md)。干净上下文两条实测仍复现该短语；官方编码证实思考强度会转为模型侧明文指令，客户端请求不等于最终模型输入，该具体短语来源仍未确定。

Agent 与模型节点的唯一提示词归属、实际用例、状态和共享设施见 [功能维护导航](agent-features.md)。`workflow.py` 已改为显式兼容转发，全部既有模板版本和值按注册表快照核对；本次不修改运行时循环。

推理时利用用户发言示范、角色边界，以及 NVIDIA User Sim / Personas / Chat-v3 的采用范围见 [用户模拟与共建底座](user-simulation-2026-10-29.md)。当前只更新可编辑模板，没有引入另一套调度、训练模型或下载数据集。

[Agent 运行环境适配](codex-harness-adoption-2026-10-29.md) 记录了当时借鉴 Codex、OpenCode 与 ADK 的设计。生产任务由项目的 [工作流运行时](../../lib/infrastructure/training_workflow.py) 调度，[生产负责人](../../lib/contexts/workflows/application/production_lead.py) 管理工作单元，[评审会话](../../lib/contexts/review/infrastructure/README.md) 保留消息和工具回执。要查实际使用的模型，请看任务配方的 `endpoint_pins`。

[Codex 连接器](../../plugins/codex-shujian/README.md) 让外部 Codex 通过控制接口操作项目。应用没有内嵌 Codex CLI 会话引擎。外部子智能体数量、本地模型请求并发和模型服务的推理槽是三个独立设置。

可使用的初始风格、DSH 轨迹分组、个人版本与操作历史整理见 [简洁全面与个人进化](experience-evolution-initial-2026-10-27.md)。

Google Chrysalis / ReasoningBank 的实际代码核对、依赖取舍与经验投影缺口见 [自进化 Agent 适配分析](google-evolving-agents-2026-10-27.md)。本次尚未引入框架依赖。

NeMo / OpenThoughts 结果互通、保真风格改写与依赖取舍见 [CoT 风格转换](cot-style-transfer-2026-10-27.md)。

数值参考验证、局部编辑与生成/评审资料范围对齐见 [CoT 开源机制接入](cot-open-source-adoption-2026-10-27.md)。

通用能力的开源替换、依赖版本、保留合同与离线验证见 [运行时复用](open-source-runtime-2026-10-26.md)。

当前设计见上级 [architecture.md](../architecture.md)。本目录保存 [命名约定](naming.md)、[迁移边界](migration.md) 和独立验证记录。

`implementation-notes.md` 是保留的历史实现资料，不是新增代码的默认设计。验证报告应注明代码范围、环境、失败修复、跳过项和实际测试结果。

执行流程迁移见 [多轮、生产轮次与自动评审验证](pipeline-verification-2026-10-23.md)。其中区分真实历史文件核验、冻结实现对比、离线端口测试和完整回归，不把内存替身测试写成实际百万数据生成结果。
