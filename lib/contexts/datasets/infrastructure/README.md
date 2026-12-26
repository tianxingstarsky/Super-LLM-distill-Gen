# 数据集存储与交付

`training_catalog.py` 为任务列表读取发布清单摘要。选择来源时，`training_sources.py` 逐条核对最终入库台账与训练主文件。多次运行先合成一个可追溯的母包，通用 JSONL 和训练平台副本都从母包生成。按行切分在平台转换后执行，不改动原始任务。

`portable_archive.py` 流式封装并校验母包。`training_packages.py` 管理版本、文件摘要和发布。`platform_files.py` 负责云端 JSONL 分片、方舟图片内嵌和本地训练目录封装，百炼的图片缩放及 ZIP 分片使用 `bailian_files.py`。接口与示例见[二次打包说明](../../../../docs/portable-training.md)。

`visual_latex.py` 读取 PDF 页面尺寸与区域原图，用临时 SQLite 索引检查论文分区、重复裁图和来源，暂存完整版本后再发布。复查从审计记录重建两组图文对，核实图像和清单摘要。转录样本复用 `tutor_qwen.py` 中的图像加载与目标掩码，并要求恰好一张图。[操作入口](../README.md#学术裁图转-latex)

`tutor_release.py` 输出按题隔离的教学训练与评测集。`tutor_qwen.py` 单独适配其
单轮终稿，可含一张原图。入口见 [图文预检](../../../../scripts/training/README.md#教学工作流的单轮终稿)。
显式传入 `length_bands` 可加载另行配对的单轮推理和多张题图。监督范围覆盖推理、答案及结束符，视觉输入只作上下文。旧版单图终稿仍严格校验。

`qwen35_training.py` 使用调用方提供的 Hugging Face fast tokenizer 和实际 Qwen3.5 模板，
把平台五档映射为目标的 `enable_thinking` 开关，默认全开；用户可提供0/1映射表。
不追加五档 system 指令。`bootstrap/datasets.py` 的
`qwen35_training_encoder` 装配此适配器；它不加载权重、调用模型或写出另一份数据集。
开启时逐助手轮完整监督推理和答案；显式关闭时只在目标视图中训练答案，原记录不变。
历史上下文 label 为 -100；过长样本报错，不静默截断。
首版支持文本 SFT／多轮，工具、媒体和不支持的角色明确拒绝，不删字段冒充兼容。
模板、tokenizer 和控制映射摘要随读取视图返回；训练与推理使用同一映射。
当前监督轮推理中的 `[[SJ_REASONING_EFFORT]]` 由此适配器直接替换为目标文字，
默认“思考已开启”；构造参数 `reasoning_reference_text` 可自定义。只改内存副本，
默认不修改原记录或自由文本控制自述；任务引用同名标记时拒绝歧义转换。无需外部工具或 Agent。
验证：`tests/test_training_control_loader.py` 和文档中的本机 tokenizer 验证。

`deepseek_control_text.py` 持有显式来源配置 `deepseek-v4.1-flash-control/v1`：
精确匹配已观察到的两种 verbosity 自述，返回标记化文字及原位置、原文、替换值。
它是源文本适配，不认证上游设置，不根据数值推断思考强度。`Qwen35TrainingEncoder`
在配置 `source_control_profile` 后，只适配当前监督助手轮的推理；公开任务引用这些
文字时拒绝歧义替换。默认保留 `[[SJ_OUTPUT_VERBOSITY:5]]`，可由
`verbosity_reference_text` 选择目标文字。未启用的旧读取行为、源数据和导出不变。
定向回归在 `tests/test_deepseek_control_text.py`；真实 tokenizer 验证见训练说明。

`control_text.py` 兼容转发到 domain 的唯一 `ControlTextAdapter`：构造时校验、冻结
配置并编译匹配，单次扫描只处理原输入，保留原位置收据。支持总开关、逐条开关、匹配列表、
标记及目标文字。DeepSeek 冻结配置转发到同一实现，旧收据形状保持。
`Qwen35TrainingEncoder(control_text_config=...)` 显式采用该配置后完全接管控制文字适配，
不叠加旧文字参数或隐式标记替换。`enabled=false` 保留原文字，独立于模型思考开关。
配置本身不读文件，JSON 读取由调用方负责；示例在 `scripts/training/control-text-deepseek.json`。
规则开关、配置快照和引用边界由 `tests/test_configurable_control_text.py` 验证。

`driver.py` 组合文件操作；`archive.py` 打包；`statistics.py` 扫描原生记录与文件字节；`verified_preview.py` 管理有限期预览核验；`release_catalog.py` 查找已发布版本。

普通视觉工作流以 `visual_sft_version=1` 标识。发布时，`training_images.py` 逐行核对
SFT、多轮及成对训练文件的图片顺序、各用户回合的 `<image>` 数量与审核记录，
将实际使用的原图复制到 `artifacts/images/`，并按相对路径登记 SHA-256。
整包解压后，训练行的 `images` 均相对 JSONL 所在目录解析。多个样本共享一张图时只保存一份。
筛除 B 级样本的 ZIP 仅携带保留行引用的图片。

同时启用 `visual_preference_version=1` 时，DPO 通过共享的 `prompt` 和有序的 `images` 绑定原图，
`chosen` 与 `rejected` 中不得另放图片占位符。未启用该版本的图文 DPO 以及依赖图片的 CoT、ORPO、
RLAIF 候选以 `visual_training_target_unsupported` 隔离。工作流附带的纯文本 `trl_dpo.jsonl` 遇图时报告不兼容。
从通用母包转成 TRL 平台包后，图文偏好对写入 `vision_dpo.jsonl`，消息内容为块数组，纯文本对仍在
`dpo.jsonl` 中。通用 JSONL、LLaMA-Factory 和 ms-swift 副本也保留配图。百炼、方舟和 Vertex
转换器会将不兼容的图文偏好对计入 `excluded`，并在 `issues.jsonl` 记录原行与原因。
回归见 [test_visual_training_archive.py](../../../../tests/test_visual_training_archive.py)
和 [test_training_packages.py](../../../../tests/test_training_packages.py)。

`filtered_archive.py` 按需写入 `delivery/without-grade-b.zip`。核验配方和正式产物后，逐行核对
各训练视图，用临时文件记录保留位置，原样复制入选的 JSONL 行。独立的 `training-subset/v1`
清单记录来源清单摘要、筛选条件、各目标保留和排除数量、各文件行数及 SHA-256。
ZIP 不含审核原件、负面轨迹、质量报告或原始资料。校验 ZIP 和来源后才原子替换上一次筛选包。
完整交付包和来源文件不变。验证见 `tests/test_filtered_training_archive.py` 和 `tests/test_workflow_archive.py`。

`corpus_index.py` 提供磁盘近重复索引与簇计数。重复判定规则仍属于纯领域算法，不能在 SQLite 实现中偷偷改变相似度或数字保护。

哈希和运行目录语义复用 `lib/infrastructure/workflow_store.py`。预览租约不能替代下载和发布时的完整性检查。统计不得把 TRL 等格式副本再次计为生成样本。

验证时包含大规模磁盘记录与内存上界，避免将批次装入列表再处理。

`asset_catalog.py` 按领域分类遍历本机文件。资料目录不进入检查点、流式日志、阶段及生产中间目录，避免它们耗尽交付文件的列举额度；高级目录仍可检查运行记录。计数只针对本次列举范围，达到上限需明确提示。文件预览、用于生成和下载继续重新核验路径与版本，不修改原文件。
