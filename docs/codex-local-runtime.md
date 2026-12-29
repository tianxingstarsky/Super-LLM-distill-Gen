# 用 Codex CLI 驱动本机 Qwen4 评审

工作台可以把一次文本评审交给开源 Codex CLI 的 App Server。Codex 负责会话、发起模型请求、接收工具调用和把回执送回模型。Strata 在本机推理。书简立方负责选择材料、授权工具、校验结果、安排返修、管理候选经验与交付。

这项能力与 [Codex 外部监督插件](../plugins/codex-shujian/README.md) 可以分别使用。启用内部运行时无需安装监督插件，也无需登录云端账号。

## 使用方法

1. 在启动工作台的同一环境中运行 `codex --version`。需要原生可执行文件，Windows 上为 `codex.exe`。可从 [OpenAI 官方发布页](https://github.com/openai/codex/releases) 获取。实际验证使用 `0.180.0-alpha.5.1`。以隔离握手是否成功为准。
2. 启动本机 Strata，确认 `GET /v1/status` 的 `service` 为 `strata`，`model` 与评审节点相同，`dialects` 包含 `/v1/responses`。模型设置沿用本机 Chat 地址，例如 `http://127.0.0.1:8080/v1`。评审走同一地址的流式 Responses 接口。
3. 新建自动生成任务，选择文本、自适应 SFT、原生联合回答和自动评分。进入「评分与修正」，选择本机 Qwen4，打开「使用本地 Codex CLI 评审」。如启用独立评审模型，需要把该模型绑定到本机 Qwen4。要让它查原文，还需开启对应的文档查证工具。
4. 启动后在工作监看看模型活动和工具。任务配方会冻结 `review_agent_runtime="codex_cli"`。旧任务和关闭开关的新任务继续使用原通信方式。要切回默认方式，请复用配置新建任务并关闭开关，无需删除旧记录。

## 哪些环节由谁负责

| 环节 | 行为 |
| --- | --- |
| 会话启动 | 每次工具评审启动一个临时 App Server。通过标准输入输出通信，使用独立工作目录和配置，不复用用户登录、插件或项目指令。先核对隔离状态、模型和提供方，再注入历史与稿件。 |
| 上下文学习 | 把已有示范、任务历史和工具回执按 Responses 原生角色传入。保留调用编号，遇到历史重号时仅在发送视图中消歧。 |
| 查证和修改 | 只注册本次配方提供的函数。查原文、RAG、批注、受限 Python、编辑或回退仍需经过各自的业务处理器。宿主函数沿用原权限，不能借此直接访问 Codex 的终端或项目文件。 |
| 评审与进化 | 沿用原稿、逐轮核查、局部修订、候选经验协议。字段不合要求时，提供一次工具反馈供原会话补交。候选经验仍由原有进化框架审核和采用。评审记录不混入训练问答。 |
| 停止与恢复 | 收到提交后，宿主中止本轮后续生成并收取用量，避免再请求一段复述。保存已完成的工具回执和评审检查点。临时线程不可恢复，进程中断时未完成的模型计算可能需要重做。 |

目前接管文本 SFT 的工具评审、对话评审和阅读决策。指导员、作者、作者返修、视觉评审、偏好对比较、训练与导出仍使用已有实现。原有模型队列限制并发。Codex 通过 `effort` 传递思考强度，未指定时使用 `high`。采样参数、输出长度由本机服务和 Codex 的 Responses 请求决定，不能假设 Chat 接口的逐请求参数会自动生效。

## 如何读记录

- `response_details.transport=codex_app_server` 表示此轮经过官方 CLI。`thread_id` 和 `turn_id` 用于关联调用。`usage.calls` 按线程累计用量的增长统计，工具执行次数单列。上游未返回用量时，已启动请求按至少一次记录，不猜 token 数量。
- `turn_status=interrupted` 与 `submission_received=true` 同时出现时，表示宿主已收到正式工具调用并停止后续生成。要看评审是否可解析，请看 `review_observation.status`。最终可用性还取决于原有证据、评分、返修和交付检查。
- 文档评审的 `document_tool_history` 保留已回执的调用和最后的提交。`noted=false` 表示批注未生效。引用原文时应提供能定位的原句，评论稿件时可把原文引句留空，在 `ref` 和 `note` 中指明稿件位置与意见。
- `codex_cli_not_found` 时检查启动工作台的进程路径。`codex_isolation_or_model_mismatch` 时检查 CLI 版本和模型绑定。`codex_strata_model_unavailable` 时检查本机服务、已加载模型及 Responses 支持。失败不会转发到其他供应商。

## 上游依据

[App Server 文档](https://developers.openai.com/codex/app-server/) · [隔离动态工具协议](https://github.com/openai/codex/blob/cfbdbdcc4a6308425c91e70d30fca332f1bdd530/codex-rs/app-server/README.md#isolated-dynamic-tools-experimental) · [官方隔离测试](https://github.com/openai/codex/blob/cfbdbdcc4a6308425c91e70d30fca332f1bdd530/codex-rs/app-server/tests/suite/v2/dynamic_tools.rs) · [提供方配置](https://github.com/openai/codex/blob/cfbdbdcc4a6308425c91e70d30fca332f1bdd530/codex-rs/model-provider-info/src/lib.rs)

隔离工具接口仍属实验功能。升级前宜用已有脱敏收据核对握手、工具 ID 配对、失败反馈和检查点命中。当前适配直接使用 App Server 的 stdio 接口，以保留现有函数定义、调用编号和失败回执。
