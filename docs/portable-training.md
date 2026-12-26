# 通用训练母包与跨平台转换

按任务名称合并多次运行，保存一次通用母包，按需生成不同平台的副本。导出与转换均在本机完成，不发送模型请求、不上传数据、不启动训练。

## 从界面操作

1. 在「输出打包」选择一个或多个任务名称。同名任务的多次运行自动汇总。可用「任务发布时间」选一天或起止日期，按任务提交时的北京时间归类，包含首尾两天。需要限定到某一次运行时再选「发布批次」。留空表示该项不限。
2. 打开「按数据来源细分」可选具体来源。首次需逐条比对各次运行的入库台账和主文件。同名但内容不同的来源会显示短编号。旧版本缺少台账、原始记录与台账无法对齐时，该次运行的对应类型单列为「未标注来源」。展开「查看合并明细」核对条数。
3. 合并页默认选「通用 JSONL」。点击生成即可下载一份 `records.jsonl`，混合任务按 `type` 和 `source_target` 区分。有图片时下载一个 ZIP，内含这份文件及其引用的原图。需要换平台时可单独保存「通用母包」，其中还有校验清单，可在另一台机器通过「从已有母包转换」离线复用。
4. 对接训练平台时，在「导出格式」中改选目标平台，按需切换「只导出正式答案」「保留全部系统消息」。同类数据跨运行写入同一个文件。不同格式、平台容量限制可能要求分开。展开「转换报告与本地文件」可另存母包。
5. 打开「按行数切分训练文件」，设定每份最多的**转换后训练行数**。百炼、方舟等平台可能将一条多轮对话展开成多行。通用 JSONL 保持每条对话完整。各个 ZIP 分片自带所需图片，请分别解压以免覆盖同名文件。通用母包保持完整。

从任务详情进入或仅有一次运行时，先显示单次归档。点「按任务合并与来源筛选」切换到合并页。单次归档可查看预览、质量报告和人工审核版本。

**只上传对应的训练文件。** 通用母包、转换报告、问题清单，以及含审核证据的完整交付 ZIP 都留在本地。工作流导出读取自动入库的主文件，包括已入库的 B 级样本。单独发布的人工审核版本、排除 B 级的归档和原任务的主文件互不覆盖。部分交付只包含已经提交的批次。

### 两个副本选项

- 默认保留推理。勾选「只导出正式答案」时，只在目标副本中省略独立的推理字段。不会改写答案或用正则删除正文。
- 默认按完整模板识别内部工作原则、对话风格、深度控制及复核提示。系统身份、业务指令和用户引用保持原样。历史数据没有统一的作者标记，若自定义系统消息恰好沿用同一模板，可勾选「保留全部系统消息」。若包含多条或中途插入的系统消息，百炼转换会报告不兼容，不会擅自合并或改写角色。

## 命令行

在项目根目录和已安装依赖的环境中运行。将 `RUN_ID` 换成工作流的完整 ID，将 `training.zip` 换成母包所在路径。浏览器无法读取大文件时可用本地文件路径转换。

```shell
python -m lib.cli training-pack --run-id RUN_ID --out packages
python -m lib.cli training-pack --run-id RUN_A --run-id RUN_B --format jsonl --out packages
python -m lib.cli training-pack --run-id RUN_A --run-id RUN_B --format bailian --rows-per-file 50000 --out packages
python -m lib.cli training-pack --run-id RUN_A --run-id RUN_B --format bailian --bailian-kind text --out packages
python -m lib.cli training-pack --input training.zip --format bailian --bailian-kind vision --out packages
python -m lib.cli training-pack --run-id RUN_ID --format bailian --out packages
python -m lib.cli training-pack --input training.zip --out packages
python -m lib.cli training-pack --input training.zip --answer-only --keep-system --out packages
python -m lib.cli training-pack --input training.zip --format ark --out packages
python -m lib.cli training-pack --input training.zip --format vertex --answer-only --out packages
python -m lib.cli training-pack --input training.zip --format llamafactory --out packages
python -m lib.cli training-pack --input training.zip --format ms-swift --out packages
python -m lib.cli training-pack --input training.zip --format trl --out packages
```

命令打印 JSON 回执，`directory` 是实际输出目录。默认保存到工作区输出目录的 `training-packages/`，按输入和选项分版本存放。重复请求会核对已生成文件再复用。不同选项分别保存，转换不需要源工作流的目录、数据库或模型。退出码 0 表示本地转换完整，2 表示有排除项或执行失败。退出码 2 且有回执时，可继续使用其中的合格文件，并核查 `issues.jsonl`。

## 选择目标

| 目标及官方格式 | 可转换内容 | 关键差异 |
| --- | --- | --- |
| 通用 JSONL `jsonl` | 所有入库类型 | 一个文件，可按行切分。多次运行合并或筛选来源后，`metadata.origin` 可追溯原任务 ID、原目标内行号及来源 |
| [百炼](https://help.aliyun.com/zh/model-studio/text-generation-tuning-data-upload-rules) `bailian` | 文本、图文、工具、偏好、CPT | 跨运行合并，按百炼训练类型分别输出，详见下方百炼副本说明 |
| [火山方舟](https://docs.volcengine.com/docs/ark/multimodal-fine-tuning-data-format?lang=zh) `ark` | 文本、图文、工具、偏好、CPT | 逐类输出 JSONL，图片内嵌。使用支持样本级 `thinking` 的模型 |
| [Vertex AI Gemini](https://docs.cloud.google.com/gemini/platform/models/capabilities/tuning/supervised-tuning/prepare-data) `vertex` | 文本和[函数调用 SFT](https://docs.cloud.google.com/gemini/platform/models/capabilities/tuning/function-calling) | 含推理时需明确选择仅答案。此转换器不上传原图，也不生成虚构的[托管图片地址](https://docs.cloud.google.com/gemini/platform/models/capabilities/tuning/image) |
| [LLaMA-Factory](https://github.com/hiyouga/LlamaFactory/blob/v0.9.5/data/README.md) `llamafactory` | 文本、图文、串行工具、偏好、CPT | 目录包含 `dataset_info.json`，对话为 ShareGPT，CPT 使用 Alpaca 列映射 |
| [ModelScope ms-swift](https://github.com/modelscope/ms-swift/blob/v4.6.2/docs/source/Customization/Custom-dataset.md) `ms-swift` | 文本、图文、工具、偏好、CPT | 使用 `messages`，偏好对的负例保留最后一轮完整的 `rejected_response` 消息列表 |
| [Hugging Face TRL](https://huggingface.co/docs/trl/en/dataset_formats) `trl` | 文本、图文、工具、偏好、CPT | 使用 `messages` 或 `prompt/chosen/rejected`。推理放在 `thinking`，请核对聊天模板实际渲染结果 |

### 云平台

方舟文件以 `ark-` 开头。带推理的对话按回答拆分，每行只有末轮可带 `reasoning_content`，历史回答的 `loss_weight` 为 0。工具参数为 JSON 字符串，结果按调用顺序配对。并行结果顺序与调用不符、调用轮有独立推理、偏好对只有一侧带推理等情况会记录到问题清单。偏好数据按 `choices` 的高低分区分正负例，分值表示相对偏好。图片以原字节编码为 Data URI，单图上限 10 MB，宽高比和高宽比均需小于 200。文件在 2 GB 前分片。

Vertex 文件以 `vertex-` 开头，按 1 GB 分片。系统指令进入 `systemInstruction`，对话使用 `contents` 与 `user/model`，并行回执按调用 ID 配对后转成 `functionResponse`。未勾选仅答案时，含独立推理的记录会留在母包和问题清单内。无需对整份数据永久删除推理。控制台允许的模型、地区、训练方式和 token 窗口需要另行确认。

### 本地训练

三个本地目标分别生成独立 ZIP。解压后按任务使用 `text.jsonl`、`vision.jsonl`、`tools.jsonl`、`dpo.jsonl` 或 `cpt.jsonl`。仅生成有数据的文件，原图放在 `images/`。偏好对仅表达排序关系，训练目标由训练器选择。

- **LLaMA-Factory** 将 `dataset_dir` 指向解压目录，选择对应的 `shujian_text`、`shujian_vision`、`shujian_tools`、`shujian_dpo` 或 `shujian_cpt`。如已有自己的注册表，可合并所需条目。带推理的工具调用需要模板支持 `<tool_call>`，多轮推理请检查 `enable_thinking` 和 `preserve_thinking`。ShareGPT 此适配器只接受一次调用紧跟一次回执。
- **ms-swift** 在解压目录下分别用 `swift sft`、`swift rlhf --rlhf_type dpo` 或 `swift pt` 指定对应数据文件。按模型选择工具模板。两种本地框架都通过 `<think>` 包裹已有推理，训练多轮时请检查模板是否保留历史推理。
- **TRL** 在解压目录中用 Datasets 加载。工具参数包含动态 JSON 字段时按 TRL 官方格式使用 `Json()`，避免异构参数被补齐为 null。图文和工具混在同一条时，此适配器报告不兼容。以下示例用 Datasets 5 读取图文数据。

```python
from datasets import Image, List, load_dataset

rows = load_dataset("json", data_files="vision.jsonl", split="train")
rows = rows.cast_column("images", List(Image()))
print(rows[0]["images"][0].size)
```

正式开训前先取一条完成分词，确认系统指令、历史推理、工具回执、监督范围、图片数量和结束标记符合目标模型。训练副本已经转换成功仅表示本地格式检查通过。

## 母包协议 dataforge.training/v1

```text
training-<来源摘要前缀>.zip
├── manifest.json
├── records.jsonl
└── images/
    └── <原始文件 SHA-256>.png
```

`manifest.json` 包含 `schema`、`source_sha256`、按来源目标统计的 `counts`、`partial` 和各文件的 `sha256`。清单用于检测内容变化，不证明外部文件的发布者身份。没有配图时不创建图片目录。只包含训练记录和引用的原图，不含本机路径清单、审核流水或模型配置文件。

`records.jsonl` 每行一个 UTF-8 JSON 对象，保留一段完整对话或一对偏好。每行有稳定的 `id`（来源摘要前 16 位、来源目标和从 1 开始的目标内行号，用斜杠连接）、`type` 和 `source_target`。只读主文件，不重复叠加 TRL、直答及带推理的衍生文件。

| type | source_target | 核心字段 |
| --- | --- | --- |
| `sft` | sft、multiturn、cot、gsm8k、agent | `messages`，可含 `tools`、`images` |
| `preference` | dpo、orpo、rlaif | `messages` 保存共同上下文，`chosen` 和 `rejected` 分别保存回答消息列表 |
| `cpt` | cpt | `text` 保存正文 |

- 消息保留角色与原文。助手的 `content` 存正式回答，`reasoning_content` 存已有推理，缺失时不补写。工具调用、返回与关联 ID 保留在原轮次，工具结构可沿用来源的蛇形或驼峰命名。
- 用户消息内的 `<image>` 与 `images` 中的相对路径按顺序对应。相同图片只存一份，重复使用时仍按次引用。
- 旧任务若只把单张图片转录为文本，重新生成母包时会核对来源、审核台账、首条用户消息中的转录原文及其摘要。核对通过后，导出器会校验任务留存的原图和转录时的缩略图摘要，在首条用户消息前加 `<image>` 并保留原文。此类记录的 `metadata.image_provenance` 标记为 `kind=legacy_transcription`、`visual_reviewed=false`，表示原审核仅接触转录文本。关联证据不足时沿用纯文本，已关联的原图缺失或校验失败时停止打包。已有母包和任务原件保持不变。
- 可选 `metadata` 保存训练控制、原始 CoT 分段长度、RLAIF 评分与反馈等。程序识别出的内部系统消息下标记为 `internal_system_indices`，从 0 开始。不要把整个 metadata 拼进用户消息。通用母包保留这些指令供二次处理，分享前请核查内容。
- 一个任务同时生成多个训练目标时，即使题目相同，也分别保留来源。训练副本仅在不同来源目标投影出完全相同的训练行时合并。只导出答案时，不同推导若对应相同的最终行，跨目标也可能合并。

## 新平台如何读取

下面是最小的二次处理示例，逐条读取，不需要初始化任何生成模型。将打印语句替换为目标训练器的写入函数。整个迭代完成后才会核对记录总数与图片引用集，自定义写入器应先写临时目录，成功后再发布。

```python
from lib.bootstrap.datasets import open_training_bundle
from lib.contexts.datasets.contracts import for_training

with open_training_bundle("training.zip") as bundle:
    for original in bundle.records():
        row = for_training(original, system_policy="exclude_internal")
        print(row["id"], row["type"])
        for name in row.get("images", []):
            image_bytes = bundle.image(name)
            print(name, len(image_bytes))
```

不依赖本项目的工具也能用标准 ZIP 和 JSON 库读取这三个部分。请先核对格式版本和文件摘要，再按目标模型选择分词模板、监督范围和结束标记。多轮拆分前按原对话或来源分训练集和验证集，避免相同前缀落到两边。

## 百炼副本

图文数量偏少时，请先检查任务的「待处理」原因。对话指导员已生成首轮、但评审回执格式异常的普通 SFT 任务，可以在任务详情点「打开评审续跑任务」。首次打开后确认启动，原任务和旧包保留。已通过的首轮可继续生成追问，打包时选续跑任务。若首轮与完整多轮来自同一任务，母包只保留合格的完整对话。百炼保留推理时按回答轮次展开，例如一段两轮均含推理的读图问答占两行，共用一张图片。

在「导出格式」选「阿里云百炼」。默认「全部分开导出」会为每个有数据的类型分别生成文件。只建一个数据集时，可直接选择「文本生成」「图片理解」「工具调用」「DPO」或「CPT」。未选中的记录记为 `skipped`，仅不兼容的记录记为 `excluded`。没有匹配项时不生成空文件。

**文本生成和图片理解要在百炼分开建数据集。** 文本生成上传 `text.jsonl`，图片理解直接上传 `vision.zip`。一段对话中途才出现图片时，展开后的早期纯文本样本进入文本文件，含图样本和此前的完整对话上下文进入图片包。只导出正式答案时保留整段对话，根据整段是否含图归类。

| 文件 | 处理方式 |
| --- | --- |
| `text.jsonl` | 纯文本 ChatML。每个有推理的助手轮次生成一个截止当前回答的样本，历史保留正式回答，最后一轮始终输出一次。仅最后一条助手消息使用 `<think>\n…\n</think>\n\n答案`。无推理或直答模式整段输出一行。 |
| `vision.zip` | ZIP 根目录放 `data.jsonl` 和图片。消息改为内容数组，图片项仅引用文件名。合规图片保留原字节，超限静态图在副本中等比处理，长边最多 1024 像素。 |
| `tools.zip` | 工具轨迹按视觉理解的数组消息格式打包，保留工具声明、参数和回执 ID。不会执行工具或推测缺失回执。 |
| `dpo.jsonl` | `messages` 加 `chosen`、`rejected` 两个对象。ORPO、明确排序的 RLAIF 可投影为偏好对，训练目标为 DPO。 |
| `cpt.jsonl` | 每行仅有 `text`。 |

转换器按[百炼控制台格式与上传规则](https://help.aliyun.com/zh/model-studio/text-generation-tuning-data-upload-rules)分片。文本 SFT 与 DPO 每片最多 200 MB，CPT 300 MB，图片和工具 ZIP 2 GB。后续分片带编号，图片引用在各片内独立完整。多轮拆分会增加上传行数，具体哪些历史回答参与损失由训练平台决定。

`conversion.json` 记录源条数、转换与排除数量、重复投影、排除的系统消息数，各文件的行数、字节数、图片处理量和校验值。遇到中途工具调用的独立推理、带推理的偏好历史或不明确的思考标签，转换器保留母包，并把无法完整映射的源记录列在 `issues.jsonl` 中。不要把问题清单当作训练文件。本地格式校验不能替代目标模型的上下文长度、数据量、可训练范围和云端校验。


## SFT 返修怎样成为 DPO 偏好对

在工作流中同时选 SFT 和 DPO，使用原生推理、自动评审和「优先复用评审失败稿」。勾选「仅复用真实失败稿」可禁用文本合成负例。多轮和图片任务只提取实际返修。未发生修改、修后仍有疑点或只有措辞变化时，允许 SFT 数量高于偏好对数量。

- **看原图**。读图请求只含图像和可选的像素坐标。相同任务内按图片、评审模型角色和读图策略复用读图笔记。标记中心、网格线和彩色参考线位置只辅助估算，轴、单位、图例、刻度和推断范围仍需评审模型核实。旧转录不能充当答案。若两条线的间距小于线宽，先检查是否有数值标注。仅靠像素重叠无法断定谁更高。
- **对齐轮次**。分开核查推理和正式回答，防止正确的推理掩盖交付给用户的错误读数。修正前一轮后，复查后面依赖这次读数的回答。偏好对截到发生错误的那轮，双方必须共享完全相同的输入和原图。如果修订也改变了前序回答，旧的后续回答不再是同题负例。
- **验证改进**。新建的 SFT 返修与 DPO 联动任务在同一次匿名比较中提交评分和修复依据。评审明确选中修订稿，核对旧稿缺陷、修正原句、原始依据、前后轮次和新增断言。仅换措辞、问题未解决、引入新错或证据不足时不配对。B 级带保留意见的回答不作为正例。
- **按改进项配对**。正确性、依据、推理或指令遵循中，经核实的主改进项须至少提高 2 分。五项评分均不得下降，安全性仍参与质量检查。不能拿多项各提高 1 分凑够差值。例如两份回答都选对档位，但旧稿读错了图上的数，依据评分从 3 升至 5 分且其他检查通过，就可以配对。若同一批还生成 RLAIF，其准则和主分数使用对应维度。
- **回查**。查看任务记录中的 `preference.dimension` 和 `preference_assessment.repair_check`。引文缺失时，可以只补选已有原句编号，保留原评分。原始提交、核查依据和引文定位只留在审计中，不进入 DPO 训练正文。旧版冻结任务和合成对照仍按原规则评审，重启不会改变旧结果。
- **导出**。母包保留原图与偏好消息。TRL 的图文对写入 `vision_dpo.jsonl`，纯文字对单独导出。百炼的图片理解 SFT 与文本 DPO 是两类数据，转换器会列出不支持的图文偏好对，不会去掉图片冒充文本。请同时检查转换报告和排除清单。

### 可选的图表刻度校准

需要自动复算图表位置时，可在应用的 Python 环境中安装 RapidOCR 并一次性准备其默认模型。

```sh
python -m pip install -r requirements-chart-ocr.txt
python -c "from rapidocr import download_models; download_models()"
```

程序只在发现带网格和明显彩色标记的候选图时尝试识别数字刻度。对齐成功后，读图记录中的 `landmarks[].axis_ocr` 保存纵轴标注、横轴标签和按线性纵轴估算的值。原始像素坐标单独保存在任务的几何测量检查点。色块若没有对应横轴标签，不参与这组估算。图例、单位、轴类型仍须用原图判断。两个刻度只能确定一条候选直线，不能证明纵轴是线性的。

没有安装 OCR、缺少本地模型或刻度对不上时，保留原图评审，不自动下载权重。评审意见同时要求通过与返修时，原评审在同一对话中澄清一次。无法定位的修改意见只允许补选原句，不能改动原评分。仍有冲突的记录保留待处理。
