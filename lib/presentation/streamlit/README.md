# 桌面控制台展示层

「工作管理」按任务名查找，再按创建时间、状态和编号选择运行批次。在这里切换运行过程、工作对话和样本报告，放大详情后仍可切换任务。「实时监看」只打开选中的批次，侧栏「工作监看」提供多窗口阵列。诊断记录在「工作管理 → 命令日志」里。

`task_catalog.py` 统一首页、侧栏、工作管理和监看的任务名、状态及节点进度。工作区内同名批次合并显示，有可靠父记录的恢复批次归在原任务下。统计按运行批次计数，已有合格产出的待处理批次标为部分完成。待处理原因按已有记录分类，不能据此推断样本审核结论。异常和已停止单列。

`workflow_monitor.py` 按工作区记住布局、置顶、搜索与页码。
`workflow_monitor_data.py` 通过工作流应用接口读取任务、近期请求和关联的问答、修订及评语。
概览按同一稿件的轮次组织提问、推理和回答，每轮可独立加载长消息。草稿和返修过程可在「记录」中查看。
`workflow_monitor_reader.py` 管理可见小窗的翻页游标、长请求的双通道续读与已核验的任务入库数量。浏览器只能申请当前可见任务和已下发的消息，历史页按需传送。阵列沿用报告后台核验，避免在每次刷新时读取整个训练包。
点任务标题进入详情。已入库问答从核验交付清单对应的训练文件按序号读取，一次一条。无交付时只展示工作过程，不用草稿补位。
`workflow_images.py` 为单轮和多轮问答生成限尺寸缩略图。过程记录通过工作流应用读取本次任务的原图，已入库记录只通过数据集应用读取交付清单内的图片。预览与训练记录分开传输。
点窗底的请求数进入任务内的请求阵列。点请求标题由
`workflow_stream_view.py` 按该请求的独立游标读取推理与正文。返回时保留原阵列。

`workflow_conversation_view.py` 在任务视图内呈现工作对话，按页读取真实记录，仅轮询当前任务的活跃请求。
「模型思考」和工具调用分别来自推理与响应通道。评级来自该样本的评审，入库动效依赖工作流交付清单核验。
地址参数 `?page=任务管理&watch=<run_id>` 定位当前工作区的任务。

输出打包页按训练格式展示自动入库的 S、A、B 和未分级行数。只有存在 B 级时才显示「导出不含 B 级的训练包」。它按需生成独立 ZIP，保留未分级记录，不覆盖原数据或完整包。含推理和直答两版共用一条审核决定。单条 B 级的原因与证据在任务报告中查看。
图文训练请下载 ZIP，解压后让 `images/` 与训练 JSONL 保持同级。单独下载的 JSONL 记录图像路径，图片文件随 ZIP 提供。

自动工作流 → 开放问答与需求。生成问答时分别填写对话目标与已确认事实。保留内部来源键“开放需求”，兼容旧草稿和复制的任务。切换到文档、人工或纯语料模式不携带这份事实。保存与恢复见 `tests/test_creation_draft_storage.py` 和 `tests/test_workflow_reuse.py`。

自动工作流 → 对话指导员 → 节点设置 → 启用多轮示范。新建时默认开启，已有草稿沿用原选择。打开后新建的默认原生 SFT 和多轮任务会在作者请求中加入[对应示范](../../../docs/context-tuning.md)，单轮与多轮审查分别采用独立练习。示范会增加输入用量，不增加模型调用。草稿和复制任务分别保留示范与按风格调用上下文的选择。修改开关不重写运行中的任务。

同一位置可选“局部修正知识推理中的来源旁白”。默认关闭，只做资料问答时隐藏。命中的原生知识问答轮次至多新增一次原作者编辑请求，保留原始记录，不能安全应用的补丁留待处理。

仅选择 Agent 且明确启用轨迹优化时，保留真实的 review 执行阶段并显示为“程序一致性核对”，不要求评分／修正模型、不提供不会运行的评审提示词和返工配置。现有模型角色选择合同通过可选 `targets` 接收目标范围；草稿、缺失模型检查、创建快照与画布使用同一条件。程序只核对答案与工具证据是否保留，不宣称任务已验证。旧无标记、工具重放及混合目标继续原评审路径。定向验证沿用 `test_agent_editor_mode_keeps_model_prompt_experience_and_missing_policy_in_their_nodes`。

指导员节点的“生成内容”与“资料问答触发概率”配置逐题知识／阅读用途。新草稿默认知识约 80%、资料约 20%；路线按钮直接打开同一节点设置，历史草稿复制不会静默升级。概率不是数量配额，画布路线不增加模型或执行阶段。维护边界见 [混合问答路由](../../../docs/architecture/mixed-qa-routing-2026-11-03.md)。

对话指导员节点的“按对话风格调用上下文”只控制新建原生任务，并提供只读目录预览；沿用草稿保存，不热改运行任务。类型可组合，关闭后回到原路径；不提供按领域或永久用户标签的隐式分类。

长期经验的 Google 学习区说明宿主的通用判断目标。`no_update` 回执只提示本次无新增经验、完成观察，不替换当前编辑内容或个人版本；此状态不再释放为待领取反馈。候选仍须用户查看并采用，界面不把提炼完成写成质量提升。

这里把用户操作转换为应用用例调用，并呈现本地缓存、任务、审核与交付的真实状态。入口在 [`lib/webapp.py`](../../webapp.py)：装配页面依赖、保持历史路由、处理跨页定位，并启动后台命令。业务执行不在页面内实现。

原生 SFT 的已封存样本报告提供“用当前经验重答本页”。`workflow_reanswer_controls.py` 把当前分页的候选 ID、个人经验与可选的“仅本次重答的补充要求”交给工作流应用，创建待运行子任务；补充要求只作为本次作者的系统指令，不保存为长期经验，不改用户原话。父版本认证、问题/选区/合同复用及重新生成归工作流用例。点击创建不请求模型，不展开整个数据集，不覆盖原稿。

当前控制台面向桌面端。页面中的数量、状态与文件名来自实际工作区。

SFT 节点的「本地指导训练资料（CLI）」读取本机 Qwen 聊天模板服务的生成模型、上下文、输出和并发配置，提供可下载的 JSONL 示例与 `python -m lib.guided_answers` 命令。「引导学生执行下一步」在生成的命令中选择带行为预测的协议及独立输出目录，执行命令后生效。运行、逐次回执与导出归工作流用例。界面定向验证见 `tests/test_workflow_node_settings.py`。

SFT / 多轮的 `回答生成方式` 在本节点模型配置旁设置；原生 CoT 的风格、思考要点与实际调用模板在同节点的提示词页编辑。`workflow_generation_settings.py` 只组织草稿；新流程同次输出推理和答案，执行归工作流 application。旧独立 CoT 草稿通过明确的合并动作迁移，冻结任务保持原配方。思考要点按节点保存，不能跨 SFT、多轮和旧 CoT 串用。

## 视觉实现归属

- [`lib/console_theme.py`](../../console_theme.py) 维护共享色板、原生控件、侧栏和页首；[`shared.py`](shared.py) 维护页首与分区标题。分区标题只决定间距，不自动给父容器添加背景或阴影。
- `*_style.py` / `*_styles.py` 只维护对应页面的具名容器。首页的创建区域、任务列表和来源目录各有层级，不给每层布局再套卡片。
- [`workflow_workbench_style.py`](workflow_workbench_style.py) 只负责创建页，运行状态使用 [`workflow_run_styles.py`](workflow_run_styles.py)。制作方式旁的链接定位实际节点画布；依赖摘要与完整依赖列表随画布展示。
- 侧栏使用 Streamlit 自带 Material 图标；历史文字图标仍用于解析旧会话标签。显示图标与持久路由不得混用。

## 按用户操作找入口

| 用户要做什么 | 页面 / 组件 | 职责与下游入口 |
| --- | --- | --- |
| 从资料或数据类型开始，找回最近工作 | [`home_page.py`](home_page.py) | `render_overview` 汇总已有任务和本地来源，设置创建入口或任务定位 |
| 导入资料、选择目标、配置节点、启动生成 | [`workflow_page.py`](workflow_page.py) | `render_workbench` 组织创建草稿和画布；执行、恢复交给工作流应用 |
| 查看流程依赖、选择节点 | [`workflow_canvas.py`](workflow_canvas.py)、[`workflow_canvas_frontend/`](workflow_canvas_frontend/) | 展示实际执行图与节点选择；不建立另一套调度顺序 |
| 在节点配置模型和解析能力 | [`workflow_node_settings.py`](workflow_node_settings.py) | `render_node_models`、`render_document_parser`；调用模型配置应用，能力探测见 [`workflow_model_capabilities.py`](workflow_model_capabilities.py) |
| 人工设计问答、反复增强 | [`human_workspace_page.py`](human_workspace_page.py) | 工作会话、设计草稿、轮次与结果；退出页面不停止正在运行的任务 |
| 找历史任务、看进度和样本报告 | [`task_management_page.py`](task_management_page.py)、[`workflow_report_panel.py`](workflow_report_panel.py) | 任务筛选与选择、真实运行状态、报告阅读；沿用工作流应用与已有报告 |
| 看节点实时输出和新产物 | [`workflow_stream_view.py`](workflow_stream_view.py)、[`workflow_live_artifacts_view.py`](workflow_live_artifacts_view.py) | 展示流式输出、调用与文件更新；不触发模型重跑 |
| 复用资料、预览训练数据、看分布 | [`asset_catalog_page.py`](asset_catalog_page.py)、[`dataset_browser_page.py`](dataset_browser_page.py)、[`sample_statistics_page.py`](sample_statistics_page.py) | 数据集应用提供文件目录、预览、分布与大小；[`source_handoff.py`](source_handoff.py) 将资料送入草稿 |
| 人工制作图片和文字样本 | [`manual_dataset_page.py`](manual_dataset_page.py) | 收集图片、问题和参考答案，调用人工数据集应用保存与导出 |
| 人工复核不同训练格式 | [`sft_review_page.py`](sft_review_page.py)、[`preference_review_page.py`](preference_review_page.py)、[`corpus_review_page.py`](corpus_review_page.py)、[`agent_review_page.py`](agent_review_page.py) | 使用各格式的审核应用，不在页面重写准入规则 |
| 保存问题、进入返工、发布审核版本 | [`review_rework_controls.py`](review_rework_controls.py)、[`review_release_controls.py`](review_release_controls.py) | 保存审核记录后进入已有返工/发布用例；保存问题不等于启动模型 |
| 下载结果与历史发布 | [`package_page.py`](package_page.py) | 展示审核发布与自动候选包，交付前由数据集应用核验 |
| 调整语言、共用连接与默认偏好 | `webapp.page_system_settings`、[`backend_page.py`](backend_page.py)、[`generation_settings_page.py`](generation_settings_page.py) | 共用连接和全局默认值；具体任务的模型、提示词仍在工作流节点选择 |
| 独立运行旧 CLI 工具和查看命令日志 | `webapp.page_run`、`webapp.page_gates`、`webapp.page_prefs`、[`monitor_page.py`](monitor_page.py) | 兼容单项工具、当前命令确认和命令偏好；不替代自动工作流 |

`webapp.py` 的公开 `page_*` 名称保留兼容。不要仅凭 `page_run` 或 `page_gates` 推断新工作流执行路径；它们是旧单项命令入口。私有 `_start_command_job` 启动后台命令，`_render_command_job_status` 只渲染命令日志，`_workspace_output_dir` / `_output_file` 只定位持久目录与文件。

## 节点设置按职责组织

| 配置内容 | 维护文件 | 边界 |
| --- | --- | --- |
| 模型选择、能力和共享并发 | [`workflow_node_settings.py`](workflow_node_settings.py)、[`model_scheduling_controls.py`](model_scheduling_controls.py) | 人工声明和探测证据分开；模型运行时由 models 域负责 |
| 文档与 DSH 会话导入 | [`docling_settings.py`](docling_settings.py)、[`conversation_import_controls.py`](conversation_import_controls.py) | 展示上传、预览、问题与确认；解析数据库不在页面实现 |
| 导入会话的缺失推理 | [`conversation_reasoning_controls.py`](conversation_reasoning_controls.py) | 输入节点选择保留、仅补缺失或排除；复用节点模型和提示词，启动时冻结，合成解释不冒充原始思考 |
| Agent 轨迹优化与重放选择 | [`workflow_agent_settings.py`](workflow_agent_settings.py)、[`workflow_node_settings.py`](workflow_node_settings.py) | 新空草稿默认流程与 CoT 优化；旧草稿及旧任务复制保留工具重放。模型、完整提示词与推理长期经验均在 Agent 节点，不新增设置页或调度器 |
| CPT、指导员、偏好与生产策略 | [`workflow_cpt_settings.py`](workflow_cpt_settings.py)、[`workflow_director_settings.py`](workflow_director_settings.py)、[`workflow_preference_settings.py`](workflow_preference_settings.py)、[`workflow_production_settings.py`](workflow_production_settings.py) | 编辑当前草稿；启动时冻结，不热改已有任务 |
| 提示词模板、导入、恢复和个人保存 | [`workflow_prompt_settings.py`](workflow_prompt_settings.py)、[`prompt_library_controls.py`](prompt_library_controls.py) | `render_node_prompts` 编辑节点实际使用的模板；`node_prompt_snapshot` 创建冻结输入 |
| 推理方式、风格、语言、深度和修剪 | [`workflow_generation_settings.py`](workflow_generation_settings.py) | 显式推理深度与模型原生思考强度分开；关闭生成保留选择，但不伪称已生成新推理 |
| 自定义思考要点与旧自检协议 | [`reasoning_checklist_controls.py`](reasoning_checklist_controls.py) | 按保存的协议解释配置；不把旧清单悄悄迁移为新行为 |
| 长期经验与轨迹进化 | [`workflow_experience_controls.py`](workflow_experience_controls.py)、[`experience_evolution_controls.py`](experience_evolution_controls.py) | 显示初始版、个人版本、DSH 轨迹提案与采用；提案不是验证成功，采用/回退保留父版 |
| 评分修正与打包评审 | [`workflow_review_repair_settings.py`](workflow_review_repair_settings.py)、[`workflow_package_review_settings.py`](workflow_package_review_settings.py) | 配置既有 review 域用例；不在控件中建立另一条返工循环 |

模型和提示词配置都留在节点内。不要新增重复总配置页。节点前后导航按实际图计算，切换时保留草稿和角色绑定。

资料库的“用于生成”在保存来源时，同时持久化自动生成模式与关闭人工增强；重新打开草稿
不能恢复成旧的人工模式。先保存成功再同步会话状态，保留已有目标、节点模型和来源选择。
首页快捷入口同样将制作方式与人工增强标记同步到草稿；无变化的页面重绘不重复保存。

Agent 节点的“流程与 CoT 优化”不要求本机工具重放。每条轨迹默认一次作者调用，仅编辑最终助手 CoT；最终答案、其余助手推理、全部工具参数、观察和顺序由业务合同保持不变。流程建议单独保存，不把新工具、改参或不明删步建议记成已执行轨迹。输入节点继续控制缺失推理的保留、补写与排除；保留且没有最终推理时无需作者调用。新模式冻结 `agent_trajectory_optimization_version=1`，提示词 `workflow.agent_trajectory_optimization` 绑定 Agent/generation，长期经验复用 reasoning 范围及已有 Google 学习版本。只读运行详情展示实际冻结内容，不将优化完成称为工具重放成功。

`initialize_agent_processing` 在新草稿的其他默认字段写入前判断默认值，`workflow-agent-trajectory-optimization` 是持久布尔字段；复制旧配方显式写入 `False`，复制新配方按版本标记恢复。Agent-only 补写复用本节点作者，不再要求旧输入节点的两步模型；混合 SFT 工作仍保留其实际需要的输入补写。定向入口：`tests/test_agent_optimization_ui.py`、`tests/test_workflow_node_models.py` 与既有节点导航验证；依赖边界调整再运行 DDD 检查。真实桌面操作由浏览器另行验收，AppTest 不等于截图验收。

指导员的新混合学习目标在画布中展示知识问答与资料问答两条轻量路线，并按已保存概率标注，最后合流到同一个 SFT／多轮生成节点。路线不伪装为额外模型阶段，也不增加调用或虚构完成计数；实际阶段与依赖仍由工作流执行图提供。历史未启用混合策略的配方保留原图。

## 页面状态、路由和兼容规则

- [`i18n.py`](i18n.py) 只负责显示语言；路由采用稳定内部标识，英文标签不能成为 `PAGES` 的查找键。历史 URL、任务定位和控件键继续兼容。
- [`app_navigation.py`](app_navigation.py)、[`review_navigation.py`](review_navigation.py) 管理跨页定位。报告进入审核、返工、导出再返回时，保留任务、阅读类型和页码。
- Streamlit session state 保存界面状态；工作流应用提供持久任务状态。创建草稿通过既有草稿服务保存，冻结配方不随界面重绘而修改。无变化的重绘不重复保存，失败后仍允许重试完整草稿。
- 对话导入格式与缺失推理策略都是持久草稿字段；更改其控件时同步检查 `creation_draft.py` 的枚举和键范围。验证需注入生产页的 DSH 导入入口，不能只覆盖没有导入器的简化工作台。
- 缺失推理策略使用私有草稿字段 `workflow-conversation-reasoning-version`（1–3）。新选择使用版本 3，并在输入节点分别编辑“答案提炼为推导提示”和“正文 CoT 补写”；历史无版本草稿及复制的版本 1、2 任务沿用原方式，直到用户重新选择。版本 2 始终绑定 hints 1.0 与补写 2.0；版本 3 绑定 hints 1.1 与补写 2.1，区分工具调用决策和文本回答。显式切换时仅将逐字匹配旧内置 1.0/1.1/2.0 的补写模板以及旧 hints 1.0 升级，自定义正文保持原样并提示适配新的输入字段。任务页面始终读取已冻结正文。
- [`work_drafts.py`](work_drafts.py)、[`workflow_reuse.py`](workflow_reuse.py) 负责恢复与复用。自动生成、人工增强各自的入口模式保留；旧草稿缺少新开关时不自动开启。
- [`selection_labels.py`](selection_labels.py) 通过稳定编号区分重名工作和样本。提交仍使用原 ID；短编号碰撞时扩展，不以显示文本决定对象身份。
- DSH 导入确认将来源与转换收据的引用保存到草稿；重开页面后由导入用例核对持久收据与来源内容。只有全部选中来源被已认证回执覆盖时才省去不会运行的指导员配置；混合或未知来源沿用原流程。收据恢复失败保留选择，提示重新导入确认，不能凭草稿标记直接放行。全部输入隔离时显示原因和调整入口，不能声称已有可用素材。
- 新生成问答的指导员显示为必需步骤，不再提供关闭开关；模型与提示词继续在节点内配置。旧草稿关闭值在新建工作台中改为启用，已冻结运行不热改。完整导入对话仍绕过，CPT-only 不启用；外部创建入口也使用相同领域规则，并在来源快照上确认完整会话例外。
- `workflow_reuse.py` 分别复制 SFT／多轮的原生生成方式、风格及思考要点，保留节点隔离。旧任务复制为新草稿时显式保留普通生成方式，用户点击合并按钮才迁移独立 CoT；不重写原配方、来源或输出。节点切换与磁盘重启的行为由 `test_workflow_native_generation_ui.py` 和草稿存储回归覆盖。
- 任务列表默认：已完成且不活跃的工作打开样本报告；运行中和待处理的工作打开过程视图。用户手动选择通过非控件状态跨页面保留。
- 文件目录默认展示资料和交付文件；运行记录通过显式开关显示。文件行提供任务编号与定位，时间排序来自真实文件状态。
- 人工图文提交时读取并校验当前输入，不要求先按回车。空输入不进入存储；同名集合的选择依赖稳定 ID。

## 推理、经验和结果的准确呈现

输入节点的缺失推理补写标为“待完善（实验性）”：可以生成正文解释，但尚未保证与原答案一致，不能视为恢复真实推理或自动质量通过。保留功能入口、现有默认选择与运行/导出合同；不能将关闭模型思考必然导致错误写成已确认结论。

`workflow_generation_settings.py` 区分五种 CoT 方式：原生思考同次回答、显式推理与答案、保真风格改写、推敲后定稿试验、原生前缀续写。它们的请求次数、原稿与交付内容不同，不能统一标成“原生思考”。

当前未保存自检版本的新草稿使用生成中推敲（协议 7）。关闭“自定义思考要点”仍保留内置指引，不因此购买独立评审。旧协议 1–6、证据策略和风格准入值按原记录恢复；只有用户显式切换才改变新任务。`[prefix]` / `[final]` 阶段标记与 `? ` 可不适用标记在编辑、恢复、个人模板保存时保留。证据策略 2 的指定语言与风格要求仍按原合同执行。

原生同次回答、协议 7 下的保真改写可配置内容抽检或逐条核验；新选择的抽检初值为 20%，已有任务恢复原值。未抽检必须显示未核验，生成完成、自查完成和质量通过不能混用。保真改写保留完整原稿，NeMo / OpenThoughts 导入的推理与答案需有明确边界；原稿对照进入报告，不混入训练正文。

“审慎探索”等内置风格可载入编辑框并保存个人模板；超过 4,000 字符保留原输入并提示，不截断。多轮“资料阅读与情景对话”在本节点编辑场景、用户、回答三套提示词；资料和规则会随该模式导出，故事只供模拟器，轮数是上限。

长期经验候选只代表提案。采用与回退保存新版本；错误轨迹可供提炼，但不能因此获得训练导出资格。具体收集、提炼、采用与可选返工能力由经验应用提供，页面不能把尚未接通的自动更新路径描述成已经运行。

报告、审核与输出必须区分自动候选、审核发布和返工子版本。返工按子任务实际目标展示，不继承父任务全部分类。已有人工审核发布优先展示，默认选中审核后的训练文件；原包与历史发布仍可访问。读取报告不改写产物；保存全部审核决定成功后才能进入返工。

报告的“人工审核与发布”处理通过、退回和审核版本；“评分、修正与返工”打开评分修正工作室。
“重答本页原生样本”只选择支持保持原题重答的原生记录，显示可重答和保持不变的数量；
导入会话、工具轨迹等不兼容记录使用评分修正入口。页面仅做能力筛选，创建时继续认证父版和来源。
新建的待运行子任务自动打开，按钮为“开始执行”；中断或失败的任务保留断点继续入口。

[`workflow_recipe_controls.py`](workflow_recipe_controls.py) 按需下载完整冻结配方。界面只显示摘要，不将多兆字节原稿或核查 JSON 反复发入折叠区。现成 ZIP 优先下载，下载前重新核验，不能用页面旧状态代替交付检查。

## 依赖与样式归属

`workflow_control_text_settings.py` 管理 SFT、多轮和历史 CoT 的“输出适配”表单与本地预览；
默认只读；编辑缓冲与生效配置分开，预览后校验并显式保存，保存失败或取消不覆盖原配置。
上一版配置和默认模板先载入缓冲，确认保存后恢复；持久上一版不进入任务配方。
规则由 datasets 公共 API 校验，启动时冻结。新编辑采用 v3：用可编辑的 `reason-strength`
成对标签包裹原控制文字，直接预览导出的标记视图；目标替换只在训练加载时发生。
已有标记/回执标识与包裹标签分开显示。旧 v1 占位符和 v2 范围标注任务保持兼容，不热迁移。
`workflow_node_guide.py` 持有各节点中英文“使用说明”与故障定位，不能在说明里增加业务行为。
`workflow_page.py` 负责页签和错误跳转，`workflow_reuse.py` 恢复配方快照。
节点开关影响新任务导出及训练读取视图，原生推理和历史任务不被重写。
v3 仅匹配可调的推理开头范围；评审建议由注入的 review 应用查询与认证，页面只展示出处、
试匹配并载入未保存草稿。原文出处核验不等于语义等价。确认保存使用创建草稿的字段级原子比较，
成功后才更新建议状态；取消、版本冲突和保存失败均不采纳建议。页面不调用模型或直接读取队列文件。


应用对象从 [`lib/bootstrap/`](../../bootstrap/README.md) 注入，跨域逻辑走各域 `api.py`。页面不定义生成策略、去重、审核准入、缓存身份或发布条件，也不创建另一份模型调度器。

[`shared.py`](shared.py) 提供页首和小节标题，`*_style.py` / `*_styles.py` 负责页面视觉，公共主题在 [`lib/console_theme.py`](../../console_theme.py)。[`page_motion.py`](page_motion.py) 只管理页面切换动效。样本/报告的大小显示复用 [`file_sizes.py`](../file_sizes.py)，原始字节值仍供排序与导出。

## 按影响路径验证

只运行本次改动涉及的路径；下表是定位索引，不是每次必须全部执行的清单。界面改动还需真实桌面截图与操作检查。

| 改动范围 | 现有验证入口 |
| --- | --- |
| 控制台入口、导航和旧链接 | `tests/test_console.py`、`ui_tests/test_console_ui.py`、`ui_tests/test_human_workspace_navigation.py` |
| 导入与节点操作 | `ui_tests/test_conversation_import_ui.py`、`ui_tests/test_workflow_operation_logic.py`、`ui_tests/test_workflow_ui.py` |
| 提示词、风格和自检恢复 | `tests/test_workflow_prompt_library.py`、`tests/test_workflow_generation_ui.py`、`ui_tests/test_reasoning_checklist_controls.py` |
| CoT 模式与核验策略 | `tests/test_cot_answer_mode_draft.py`、`tests/test_cot_review_policy.py`、`tests/test_cot_style_transfer.py` |
| 报告、返工、配方和输出定位 | `ui_tests/test_result_actions_ui.py`、`ui_tests/test_recipe_download_ui.py`、`ui_tests/test_package_page.py`、`tests/test_review_navigation.py` |
| 人工图文与同名对象 | `tests/test_manual_dataset_page.py`、`tests/test_selection_labels.py` |

修改依赖时补跑 `tests/test_ddd_architecture.py` 与相应业务回归。纯说明文字调整不跑业务测试；默认不启动全仓回归。
