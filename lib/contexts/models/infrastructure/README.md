# 模型配置与请求适配

本地 Chat 客户端按需查询一次本机 `/v1/status`。Strata 声明 `prompt_and_validate`、整段缓冲且没有约束解码时，工作流按每次请求的输出用途选择协议。

中文长工具对话的 UTF-8 字节数可能远大于实际 token 数。只有预检超出窗口、直连本机 Strata 且已加载同名模型时，才用该引擎的 `/v1/messages/count_tokens` 复核文本、原生推理、工具往来和工具定义。预留完整输出和协议差异余量后须同时满足引擎与任务窗口。图片、无法还原的提供商状态、计数异常仍按原预检结果处理。计数不会改写实际发包或截短历史。

| 请求用途 | 发送方式 | 监看行为 |
| --- | --- | --- |
| 原生回答、阅读对话、推理正文 | 普通 Chat，不附加格式 | 按实际推理和正文增量展示 |
| 仅用一个字段装载正文的旧模板 | 保留模板，接收后解析单个对象 | 实时展示，保留原始响应 |
| 指导员计划、路由、证据列表 | `response_format.type=json_object` | 等待服务端整段返回 |
| 提供字段定义的主审和交付检查 | 端点支持时用 `json_schema`，其他端点沿用原协议 | Strata 缓冲期间标明等待状态 |
| 工具回合 | 原生 `tools` 和 `tool_choice`，不叠加 `response_format` | 仅显示实际收到的增量 |

服务端可能拒绝不合格式的结果。必需的结构化请求不会因参数拒绝而静默转为普通文本，也不会把推理当作缺失的正文。程序继续核实字段、逐轮引用和业务结论。响应未通过校验时查看请求和审核记录，不能仅凭 JSON 合法就入库。格式决定只作用于本次发包，其他回合继续使用各自的协议。

严格 Chat 工具请求中，单项提交沿用 `required`。调用方能够处理所有候选工具时可用内部选项 `required_any`，适配器在校验工具集合后以标准 `tool_choice=required` 发包。可用 `tests/test_strict_authored_submission.py` 检查实际发包与重复工具名拒绝行为。

文本、流式及工具请求在实际参数映射后，将 canonical 思考档位与供应商实际选择保存到可信 `response_details.generation_control`。收据只说明这次请求的配置；正文 JSON 同名字段不能覆盖它，工具或评审请求也不自动成为样本标签。未选 canonical 协议的旧请求不增加字段。

`tool_request_adapter.py` 允许无工具的 `tool_choice="none"` 非严格最终响应，复用请求、结算与原生推理保留路径；线上省略空 `tools` 和 `tool_choice`。普通工具选择与严格工具提交仍要求有效工具，不以虚构工具实现 system 提醒重答。

显式选择 `tool_choice="required"` 只适用于严格 Chat 且只声明一个工具的请求。默认仍为 `auto`，实际支持情况由上游决定。协议验证见 `tests/test_strict_authored_submission.py`。

`retry.py` 是唯一 Tenacity 请求执行器。`telemetry.py` 使用 Langfuse observation API 记录实际模型请求、用量与失败；未配置时不连接追踪服务，追踪故障不重试业务。

`provider_failures.py` 用 OpenAI/Anthropic SDK 与 HTTPX 的真实异常类型识别传输失败，并统一读取响应头。重试边界遵循上游 `x-should-retry: false`，优先读取毫秒等待信息，再读取 Retry-After 秒数／日期；显式允许重试不覆盖额度、认证和质量校验等终止条件。SDK 内部重试仍关闭，次数、取消、共享冷却和结算仍由现有请求用例负责。验证见 `test_model_request_reliability.py`、`test_model_stream_transport_recovery.py`。

`strict_tool_stream.py` 为显式严格 Chat 工具提交提供真实流式传输，使用 OpenAI SDK 累积完整响应。官方 DeepSeek 请求局部切换 beta 地址，不改变共享客户端或关闭思考。工具参数、原生推理与使用量完整保留；缺结束标记、截断和无效参数不作为完整候选，不降级为正文 JSON。验证见 `tests/test_strict_authored_submission.py`。

确认本机 Strata 缓冲结构化响应后，使用观察器的普通 Chat 工具回合也通过 `consume_chat_tool_stream` 合并原生 SSE。普通请求保留原端点、工具定义和参数协商，按索引聚合每次工具调用。推理、正文和参数在收到分片时立即通知，结束后读取单独的用量分片。明确拒绝流式时使用实际回退响应的交付方式。验证见 `tests/test_model_tool_calls.py`。

工具通道 `recover_arguments=True` 仅恢复完整 Chat 响应：损坏 JSON 留在 `tool_argument_errors`，回放参数包装为不可执行的错误对象，调用方返回 tool 诊断。同一次响应只计费一次；不补参数语义、不删推理。默认仍严格拒绝，Responses/Anthropic 签名不改写。工具的 length 终止映射到 `ModelOutputLimitError`，不当断线重试。

Chat 的 `finish_reason=length`、Anthropic 的 `max_tokens` 和 Responses 明确报告的 `max_output_tokens` 映射到显式输出上限错误；没有终止事件仍是未完成响应。流式及兼容非流式回退均不得把平衡 JSON 前缀认定为完成。对应 `test_model_streaming.py` 验证不会按断线重复请求。

| 文件 | 责任 |
| --- | --- |
| `configuration.py` | 模型配置端口，本地服务配置读写 |
| `request_runtime.py` | `ChatClient`、SDK 构造、Chat/Responses/Anthropic 协议协商、端点快照和既有预算台账 |
| `request_adapter.py` | `SDKModelRequestAdapter`、`ClientJSONResponseAdapter`；连接共享准入、使用量结算与请求传输 |
| `tool_transport.py` | 工具历史、协议报文、响应校验和完整工具决策 |
| `tool_request_adapter.py` | `SDKToolRequestAdapter`；工具请求准备、使用量提取和结果读取 |

`lib/llm_client.py`、`lib/model_tool_calls.py` 指向上述唯一模块，保留旧调用方和 monkeypatch 的模块身份。文本、JSON 和工具调用的重试策略属于 application，通用循环由注入的 Tenacity 执行，客户端入口通过 `bootstrap/model_requests.py` 装配用例。

共享文件队列仍在 `lib/model_request_scheduler.py`，流式消费在 `lib/model_streaming.py`，诊断、冷却和错误分类在 `lib/model_request_reliability.py`，其余 `lib/model_*` 保留协议辅助实现。能力发现和实际连通测试仍在 `lib/infrastructure/model_discovery.py` 与 `model_capability_probe.py`。这些适配器可继续整理归属，不复制第二套调度或网络逻辑。

DeepSeek beta 原生推理前缀的传输收据版本 2 使用一个换行作为 assistant.content 的可见续写起点，reasoning_content 原样发送。真实 V4.1-Flash 对空 content 的部分请求仅返回 reasoning_content 后 stop；同一实际问题与推理换成非空空白起点后恢复了可见答案。此修复不把推理通道当答案、不清洗或补写模型答案；恢复答案仍需原有评审。版本 1 的历史收据仍可读取，不改旧缓存或导出字段。回归见 `test_reasoning_prefill.py`、`test_reasoning_prefill_history.py`。

原生返工可显式传入 `reasoning_prefix_mode="reasoning"`，使用空 `assistant.content` 保持推理续写边界；完整 `reasoning_content` 前缀不裁剪。该请求仍经同一客户端的局部 `/beta` 地址、共享并发、结算和流式通道，不构造工具调用。收据版本 3 记录 `continuation_mode="reasoning"` 与精确前缀摘要；默认 answer 模式和版本 2 收据保持原样。模型返回的新增推理与输入前缀分别记录；只有推理而没有答案的响应仍失败，不自动改边界重买，不以推理冒充答案。此类已计费用响应的完整推理与前缀收据保存在异常 `response_details`，不能发布成成功结果。参数、实际 SDK 发包、流式捕获及拒绝行为由 `test_reasoning_prefill.py` 验证。

两种前缀响应另记录上游实际 `finish_reason`：非流式直接读取 choice，流式读取实际终止 choice，不从本地成功判断猜造 `stop`。默认无前缀请求的详情字段保持原样，前缀收据本身的版本与字段不变。

明确的 token 截断也在 `ModelOutputLimitError.response_details` 保留完整已收推理、可见片段、供应商终止原因和已报告用量，流式终止事件中的最后增量不能丢失。用量只结算一次，成功详情不发布，不将截断误当断线重试。应用可据此把已付费失败保存为无效检查点；恢复不能重买同一请求。非流式响应额外保留供应商响应快照，真实完整发包仍由调用方的独立审计记录提供。

`SDKToolRequestAdapter.response_details` 保留上游明确截断的响应正文，供应用层标记为未完成诊断。原始正文可包含未完成的工具参数，不能回放为可执行调用；不包含请求头。完整响应的字段合同保持不变。

配置读取不发送生成请求。密钥只留在服务端配置或受控环境中，不进入任务导出、报表或错误文本。不要让 application 导入供应商 SDK。

验证：`tests/test_llm_client.py` 和 `tests/test_model_*` 使用临时目录、模拟响应及本地模拟服务；完整回归须顺序运行，避免多个进程占用同一模拟端口。
