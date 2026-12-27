# 维护文档导航

[从真实会话到模型训练](training-handbook.md)介绍如何处理 DSH 记录、选择导出文件、设置监督范围，并用未见任务检验工具使用能力。

[多轮上下文调校流程](context-tuning.md)从失败稿和正确稿出发，说明如何编辑整套示范、核对角色与工具回执、做同题对照和回退。

[未来方向 · 多模型接力返修](architecture/multi-model-repair.md)记录算力充足后如何让不同模型独立查证、接手修改，以及怎样验证接力是否值得。

[开放式问答](open-conversations.md)介绍如何在自动工作流里分开填写对话目标和已确认事实，按当轮语境生成回答，并用本地模型重新回答已有问题。

[论文双稿核对与图像转 LaTeX 训练](academic-transcription.md)介绍清晰度筛查、同框修整、训练集交付和同题经验提炼。

- [披露式推理生成](guided-reasoning.md)涵盖本地模型、逐步披露、批量准备、训练导出和恢复。
- [本地训练验证](local-training-validation.md)：原模型、SFT、CPT→SFT 的单次遍历对照、监督检查、断点与评测证据。
- [Qwen3.5-4B 单轮实测](local-training-validation-2026-11-16.md)：同题三组真实输出、loss 与语义质量差异、精度校准和实际资源。

- [Beta 原生 CoT 续写](architecture/native-prefix-continuation-2026-11-15.md)：已有推理和评审复用、一次续写、来源与费用证据。

- [V0.0.5 发布说明](release-v0.0.5.md)介绍当前预览的任务监视、阅读返修、入库记录及安装升级。
- [V0.0.4 发布说明](release-v0.0.4.md)记录混合知识问答、Agent 轨迹编辑及安装边界。
- [V0.0.2 发布说明](release-v0.0.2.md)：缺失推理补写的历史验证与社区参与方向。
- [V0.0.1 发布说明](release-v0.0.1.md)：初始预览的历史验证记录。
- [Agent 功能维护地图](architecture/agent-features.md)：按功能查找提示词、用例、状态和共享设施。
- [Agent 安装与调度](agent-setup.md)：DeepSeek Harness 与 Codex 的独立接入和可交给 agent 的安装任务。
- [Agent 操作与排错](agent-operations.md)：技术开关、适用条件、故障原因、可用动作和生效证据。
- [无上下文验证](agent-cold-validation.md)：不可变安装包、真实调用与未验证边界。
- [架构](architecture.md)：当前业务域、依赖方向和一致性边界。
- [命名与职责](architecture/naming.md)：变量、函数、类和文件的放置规则。
- [迁移记录](architecture/migration.md)：兼容路径、已处理范围与剩余边界。
- [自动工作流](automatic-workflows.md)：用户操作与执行机制。
- [文档处理](cpt-document-processing.md)：CPT 与解析能力。
- [模型发现](model-discovery-and-tests.md)：声明、探测与连通测试。
- [外部控制协议](external-control.md)：独立插件的调用合同。
- [样本统计](sample-statistics.md)：分布与文件大小的口径。
- [思考强度转换](training-reasoning-control.md)：统一五档存储、原生控制映射、Qwen3.5 惰性加载示例，不复制模型专用数据集。
- [内测发布准备](release-readiness-2026-10-27.md)：当前能力、真实样本观察、验证结果和未完成范围。

历史报告保留当时的环境和结论，不能代替当前代码说明。修改行为时更新负责该行为的文档，避免不断向同一个架构文件追加完整工作日志。
