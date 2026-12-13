# 代码导航

[CLI 代码练习](../docs/architecture/cli-sandbox.md) 通过 `python -m lib.cli agent-sandbox` 运行受控任务。与 `agent-trace` 的只读历史检查分离。

网络重试、可选追踪和知识库协议复用 Tenacity、Langfuse 和 Qdrant/OpenAI SDK。现有业务编排保持原实现；组件取舍见 [开源运行时说明](../docs/architecture/open-source-runtime-2026-10-26.md)。

先按业务找代码，再看所在层。完整约定见 [架构指南](../docs/architecture.md) 和 [命名与职责](../docs/architecture/naming.md)。

| 目录 | 找什么 |
| --- | --- |
| [contexts](contexts/README.md) | 工作流、数据集、审核、模型配置、文档处理与可选训练验证的正式业务边界 |
| [bootstrap](bootstrap/README.md) | 创建用例，注入文件、数据库、运行时实现 |
| [presentation](presentation/README.md) | 页面和交互，不承担业务判断 |
| [domain](domain/README.md) | 尚未迁入 context 的纯规则，以及旧导入别名 |
| [application](application/README.md) | 尚未迁移的用例、端口和旧入口兼容门面 |
| [infrastructure](infrastructure/README.md) | 剩余执行器、文件存储、模型与解析适配器 |
| [prompts](prompts/README.md) | 有版本的提示词资产 |
| [adapters](adapters/README.md) | CLI 管线的数据格式入口 |
| [components](components/README.md) | 控制台嵌入的浏览器组件 |

`webapp.py`、`cli.py` 是入口。`llm_client.py` 和 `model_tool_calls.py` 只转发到 models 域的唯一实现；其他 `model_*` 仍承接共享调度、流式传输及协议辅助。`doc2corpus.py`、`workflow.py` 保留兼容入口。不要继续向这些入口追加领域规则。

新增功能先决定所属业务域；用例中需要外部能力时，在该域 application 定义端口，在 infrastructure 实现，并由 bootstrap 装配。历史任务、缓存键、提示词版本及导出字段的变化须单独设计迁移。

执行链维护入口：

| 想修改的行为 | 从哪里开始 |
| --- | --- |
| 普通批次、运行恢复和取消 | [工作流应用层](contexts/workflows/application/README.md) 的 `ExecuteWorkflowRun` / `GenerateDatasetBatch` |
| 多轮角色调用、自然停止、逐轮与整段评审 | 同目录的 `GenerateMultiturnDialogue` |
| 大批量窗口、收据恢复、质量饱和与最终补充 | 同目录的 `ExecuteProductionRounds` / `GenerateProductionBatch` |
| 自动评分修正、重复稿停止、人工待复核和返工 | [审核应用层](contexts/review/application/README.md) 的三类自动评审用例 |
| SFT、指导问答、CoT 与推理修剪 | [工作流应用层](contexts/workflows/application/README.md) 的 `GenerateSft` / `GenerateDirectedSft` / `GenerateCot` / `TrimReasoning` |
| 节点提示词、来源角色、检查点与流式请求 | 同目录的 `RequestNodeModel`，具体请求由 `CheckpointedModelRequest` 适配 |
| 模型重试、排队、工具决策与 JSON 结果 | [模型应用层](contexts/models/application/README.md) 的请求用例 |
| 改变模型或存储实现而保持上述行为 | [组合根](bootstrap/README.md) 注入新端口实现 |

## 离线查看 Agent 命令行轨迹

在仓库根目录运行 `python -m lib.cli agent-trace --input sample.jsonl`。输入为已转换成标准 `messages` / `tools` 格式的 Agent 样本，JSONL 每行一个对象，也可传入包含单个对象的 `.json` 文件。命令只读取样本，不执行其中的命令，不联网，也不修改工作区缓存。

默认按输入顺序向标准输出写入 JSONL。加 `--out audit.jsonl` 可新建报告文件，已有文件不会被覆盖。每条报告保留样本 `id`，`status` 为 `indexed` 时可查看 `events` 中的事件，`no_cli` 表示未识别到命令行事件。遇到无效样本会输出 `invalid`、原因 `issue` 和从 1 开始的输入行号 `line`，继续处理后续样本，最后返回退出码 2。

## 披露教师的增量经验

使用 `python -m lib.guided_teacher_feedback --help` 查看入口。运行后用 `observe --run RUN --input INPUT --library LIB` 观察已结束的题。重复执行或继续观察其他分片时共用同一个库。带回放首答的分片可加 `--source-run PARENT`。保留父回执用于认证；原始模型调用只计一次。用 `status --library LIB` 查看可归纳的新增观察。

`learn --library LIB --local-url http://localhost:8080/v1 --model MODEL --output candidate.json` 默认每次处理最多16条，至少累积8条；可通过 `--min-new` 和 `--batch-size` 调整。下一版可用 `--parent EDITION` 延续已有经验。转移性核查会挡住已观察到的特定题面引用和内部遥测字段。判断有依据的新变化才消耗一次本地模型调用；结果可能为无更新。

`adopt --library LIB --edition EDITION --trial --output experience.json` 为新实验冻结候选。将 `--experience experience.json` 交给新批次的 `lib.guided_answers`。用 `verify --run NEW_RUN --experience experience.json` 检查真实教师 system 发包与完成回执。仍在运行的题可加 `--case-id ID`。观察对照批和试用批时，应按冻结试验清单提供全部留出题 ID。常规采用检查两道同题、同首答的新增收益及全部观察题的覆盖。只要求末答的题按可重算的数值判定；要求完整解答的题需要可复算的新中间结果或对应轮次已通过的实际训练交付。缺少对照、后续学生发言或真实教师动作时保持试用。个别评审认为学到了某种方法，或生成更长，不作为这些收益。退回已有版本可指定其 ID；退回初始规则使用 `--edition initial`。批次中还有其他角色的经验时传入 `--base BASE.json`。这些操作面向提示经验，学生模型和教师模型都不在此处更新权重。
