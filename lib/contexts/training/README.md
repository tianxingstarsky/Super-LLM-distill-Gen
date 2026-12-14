# 本地训练验证

## 学术裁图转录训练

先[打包核验过的 PDF 裁图与 LaTeX 正文](../datasets/README.md#学术裁图转-latex)。预检和训练在安装了 [requirements-training.txt](../../../requirements-training.txt) 的独立环境中执行，模型路径指向含视觉处理器、聊天模板和原始权重的本地多模态 Qwen3.5 目录。

```powershell
python -m lib.visual_latex check --release releases/academic-v1 --model models/qwen35
python -m lib.visual_latex train --release releases/academic-v1 --model models/qwen35 --device cpu --threads 3 --output runs/academic-v1
```

第一条命令在 CPU 上逐条编码训练和验证两个分区，不加载模型权重。它列出实际输入、图像、监督 token 数和最大长度。可用 `--max-length` 降低模型上下文上限，超长或识别不到图像时中止。处理器按本地模板关闭思考，输入包含整张图、全部请求及前缀。只对助手答案和结束符计损失。末尾排版换行不计入。

查看 `readability.train` 和 `readability.validation` 可以了解模型收到的图像尺寸。预检从处理器返回的 `image_grid_thw` 读取合并前的网格高、宽，分别乘以 `patch_size`，并核对像素块数与合并后的图像 token 数。报告按宽、高列出 `original_size` 和 `rendered_size`。主要字高按高度缩放比例折算，放大图像不会提高有效字高估计。比如原图高 80 像素，处理后高 64 像素，原来约 30 像素的主要文字只剩约 24 像素。

每个例子的 `processed` 记录来自模型输入张量 `pixel_values`。预检按 Qwen2VLImageProcessor 的实际分块顺序还原 RGB 像素，逆转处理器的通道归一化与数值缩放，再测主要字高、亮度对比和边缘强度。可用 `rgb_sha256` 核对还原图按行排列的 RGB 字节。原图、字高折算和处理后的像素检查必须同时通过。当前仅支持该处理器的单张 RGB 静态图格式，时间维度的重复图块须逐值相同。无法确认图块排列时停止预检。

报告统计每组的 `clear`、`review` 数量和最低有效字高，各保留最多 16 个通过和待复核的例子。按 `line` 查找对应分区的原记录。主要字高小于 10 像素、压缩过窄或其他可读性检查未通过时，`check --model` 和 `train` 返回 `preflight_blocked`，退出码 2，整批停止在加载权重之前。优先从原 PDF 获取细节或分区重新裁切，并核对上下标和表头。典型字高无法保证每个小符号都能识别。

第二条命令显式启动一次 LoRA 训练。CPU 默认使用 float32 和 4 线程，`--bf16` 可降低 CPU 内存占用，速度取决于处理器。使用单张可见 GPU 时改为 `--device cuda` 并去掉 CPU 参数。每个批次处理一张图，默认 `--gradient-accumulation 4`、`--learning-rate 5e-5`。按发布顺序只遍历训练分区一轮。固定基础权重，在视觉特征合并模块和语言线性层训练秩为 8 的 LoRA 适配器。验证图片只用于预检。

输出目录与基础模型、发布目录分开。沿用相同命令可恢复已绑定的检查点或复核已完成的适配器。数据、权重、预处理器或训练配置变动需选择新输出目录。`training-receipt.json` 保存训练步数、损失、文件摘要和输入统计。训练损失不能代替独立论文的自由转录评测。入口为 `lib.bootstrap.visual_latex.visual_latex_sft`，验证见 [test_visual_latex.py](../../../tests/test_visual_latex.py)。

## 文本训练与验证

`df train-sft` 对已核验的 Qwen3.5 文本对话执行原生语言模型全参 SFT。默认仅用本机 tokenizer 预检。`--action run` 执行单轮训练、检查点与模型导出。混合推理模式、输入和恢复命令见 [本地训练说明](../../../docs/local-training-validation.md)。

负责固定数据与模型快照下的原模型、SFT、CPT→SFT 对照，保存预检、训练、生成评测及报告。
它是可选下游能力，不修改来源数据、既有生成任务、缓存或导出合同。

入口 `api.py`；`bootstrap/training_validation.py` 装配文件端口和成熟训练器。
应用层只协调可恢复阶段，领域层约束单次遍历、监督完整性与题目隔离。
Transformers、PEFT、量化及 CUDA 只在可选基础设施执行时加载。
训练依赖单独安装在训练环境，不进入桌面安装包和普通数据读取路径。

目录说明见各层 README，命令入口为 `scripts/training/validate_local.py`。
验证覆盖单次遍历约束、完整推理与 system、结束标记、失败阶段不冒充完成及恢复不重复训练。

`RunGrpoValidation` 提供独立的可选 TRL GRPO 对照：固定可验证任务、原模型评测、
最多一轮的策略优化与同题留出评测。`df train-grpo` / `scripts/training/validate_grpo.py`
显式启动，默认预检；额外依赖见 `requirements-grpo.txt`。数值正确奖励与推理质量分开说明。
当前仅完成单步运行与离线接线验证，32K 端到端尚未完成；不作为稳定训练功能或效果提升宣传。
维护与使用见 [本地 GRPO 验证](../../../docs/local-grpo-validation.md)。
