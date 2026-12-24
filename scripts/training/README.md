# 训练加载示例

| 想做什么 | 入口 | 结果 |
| --- | --- | --- |
| 检查同一份 JSONL 如何进入 Qwen3.5 | `preview_qwen35.py` | 逐助手轮的 token 数、监督范围、适配器摘要，可选完整文本 |
| 核对教学工作流的图文训练包 | `preview_tutor.py` | 读取本地 Qwen3.5 处理器，逐行报告实际输入长度、监督长度和视觉网格 |
| 选择目标的原生思考开关映射 | `qwen35-thinking-on.json` / `qwen35-low-off.json` | 默认全部开启，或仅将 `low` 作为关闭思考的读取视图 |
| 标记 DeepSeek 的固定控制自述 | `--source-control-profile deepseek-v4.1-flash-control/v1` | 已确认的字面串变为可替换标记，原数据保持不变 |
| 修改或停用控制文字适配 | `--control-text-config control-text-deepseek.json` | 使用可保存的逐条规则；`--no-control-text` 临时全部关闭 |
| 在自己的训练器中复用加载器 | [训练强度转换说明](../../docs/training-reasoning-control.md) | 惰性读取与保留 labels 的接入示例 |
| 运行本地原模型、SFT、CPT→SFT 对照 | `validate_local.py` | 预检、单次遍历的 LoRA 训练、完整留出生成、断点与 HTML 报告；见 [操作说明](../../docs/local-training-validation.md) |
| 运行本地可验证奖励的 RL 对照 | `validate_grpo.py` | 可选 TRL GRPO、最多一轮、训练前后完整推理与资源报告；见 [操作说明](../../docs/local-grpo-validation.md) |

这里保留训练加载示例，并提供显式启动训练验证的薄入口。训练控制规则归 datasets domain；逐轮转换归 datasets application；模型模板和 tokenization 归 datasets infrastructure，经 `lib.bootstrap.datasets` 装配。训练验证用例归 training context，经 `lib.bootstrap.training_validation` 装配。产品页面不能反向依赖本目录。

## 教学工作流的单轮终稿

```powershell
python scripts/training/preview_tutor.py --release path/to/unpacked-release --model path/to/qwen35
```

在已安装 PyTorch、Pillow 和支持本机 Qwen3.5 的 Transformers 环境中运行。输入为
[`tutor-release/1`](../../lib/contexts/workflows/README.md#看图验收和返工)
目录或解压后的训练包。只读 `train.jsonl` 和其引用的 `images/`，不加载模型权重。
图题须保留原相对路径与文件内容。原生推理未作为监督目标，数学正文中的证明完整保留。
输出的 `image_grid` 对纯文本为空，对图题标明实际处理的时间、高、宽网格。

在自己的训练循环里，可直接迭代
`lib.bootstrap.tutor_export.qwen35_tutor_batches(directory, model_directory)`。
每次返回一条含批维度的 CPU 张量字典。按本地模板屏蔽提示、图像和空思考前缀，
只监督终稿与结束符。生成样本的审核仍须在导出前完成。

### 图文题的推理与直答

对已配好最终推理的单轮训练目录，运行以下预检。

```powershell
python scripts/training/preview_tutor.py --release path/to/visual-sft --model path/to/qwen35 --by-reasoning-length
```

目录内的 `train.jsonl` 每行含一问一答的 `messages`，可带 `training_control`。
将题图按序置于 `images` 列表中，每个路径均为 `images/<文件内容的 SHA-256>.png` 或 `.jpg`。
处理器会在问题文本后依次读入这些图片。只放作答前可见的图，解析图不要混入题干。
助手可附最终的 `reasoning_content`。程序核对图片摘要、视觉网格、推理、答案与结束符，
只监督助手的目标文本。旧版教学包只保存终稿，未提供推理的行按直答处理，不从审核记录补写。
在独立训练脚本中向 `qwen35_tutor_batches` 传 `length_bands=ReasoningLengthBands()`，
可用 `on_target` 回调接收每行的分档，模型输入仍只含张量。

## 通用文本训练记录

加 `--by-reasoning-length` 按最终推理的非空白字数自动分档，支持混合直答与推理记录。
分档时保持五档均开启思考的默认映射。预览会列出原档位和当前档位，详见[五档分界](../../docs/training-reasoning-control.md#按每轮最终推理的字数分档)。

从仓库根目录运行，路径换成已有文件和本地 tokenizer 目录：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/training/preview_qwen35.py --input path/to/sft.jsonl --tokenizer path/to/qwen35-tokenizer --take 2 --show-text
```

旧记录没有 `training_control`，或 `by_message` 缺少某个助手轮时，只有明确选择的 `--default-effort high` 才会补充本次读取视图。这不会改写文件，也不能证明旧样本生成时使用过该强度。`--max-length 32768` 会拒绝超长样本，不截掉推理或答案。

`--effort-mapping scripts/training/qwen35-low-off.json` 在读取时把 `low` 转为 `enable_thinking=False`。默认五档都映射为 `True`。关闭思考的视图使用空 think 块和答案，原记录的推理仍完整保留。映射只写原生开关，不向 system 追加五档说明，也不要求目标模型另学五档。

确认输入来自 DeepSeek V4.1-Flash 后，可启用 `--source-control-profile deepseek-v4.1-flash-control/v1`。
它只标记助手推理中已确认的 `Desired oververbosity 5` 和 `desired verbosity 5`，
生成 `[[SJ_OUTPUT_VERBOSITY:5]]`。另传 `--verbosity-reference-text "输出详尽程度：5"`
可在读取时改为指定文字；这只是文字替换示例，不是 Qwen 的原生控制参数。
源位置、替换记录和摘要随预览返回，不把 verbosity 的 5 当成思考强度。
其它模型、其它表达与数值保持原样；任务引用相关文字时拒绝歧义转换。

需要调整规则时，复制并编辑本目录的 `control-text-deepseek.json`，通过
`--control-text-config scripts/training/control-text-deepseek.json` 加载。顶层 `enabled=false`
关闭全部控制文字适配；规则内的 `enabled=false` 只停用那条。`matches` 修改匹配原文，
`marker` 修改标记，`replacement` 设置目标文字；`null` 保留标记，不能用空串删除。
`matches=[]` 只处理已存在的标记。文件中的两条示例分别处理 DeepSeek 详尽程度和已有思考强度标记。

`--no-control-text` 的优先级最高，即便原命令仍带旧配置参数，也完整保留原控制文字。
这是关闭文字适配，不是关闭思考。使用 JSON 配置时不能再叠加旧版
`--source-control-profile` / `--verbosity-reference-text`；未选新配置的旧调用保持原行为。
配置在加载器创建时冻结，编辑文件只影响下一次加载。快照、摘要及逐条替换记录随预览返回。

`preview_qwen35.py` 依赖已有项目 Python 环境、Transformers 和本地 Qwen3.5 tokenizer/template。它不下载权重、不启动训练、不调用模型 API、不写转换数据集。当前适配范围是文本 SFT 和多轮对话；思考开启时目标轮必须有推理。工具、媒体及不支持的角色不能静默降级。`validate_local.py` 是独立的显式训练入口，其依赖和资源要求单列，不改变预览脚本的行为。

验证应使用真实 tokenizer 检查开关映射、推理／答案监督范围、角色边界和 `-100` 提示掩码，并运行本次训练控制与 DDD 回归。成功预览只证明预处理可运行，不是训练后质量结论。
