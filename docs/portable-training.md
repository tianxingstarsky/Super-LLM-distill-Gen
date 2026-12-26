# 通用训练母包与百炼转换

同一份入库结果可以保存一次，换训练平台时只需写新的转换器。当前内置的训练平台目标为**阿里云百炼**。导出与转换均在本机完成，不发送模型请求、不上传数据、不启动训练。

## 从界面操作

1. 在「输出打包」选择工作流。只需要长期保存时，点击「生成通用母包」并下载 ZIP。
2. 准备在百炼训练时，点击「生成百炼训练文件」。软件会先保存母包，再从中转换。展开「转换报告与本地文件」可另存母包。
3. 在另一台安装了数简立方的机器上，选择「从已有母包转换」，导入 ZIP 即可。没有工作流历史也能转换。
4. 在[百炼数据管理](https://bailian.console.aliyun.com/cn-beijing/model/data)按训练场景分别上传输出文件。请先确认所选模型和地域支持对应训练方式。

**只上传对应的训练文件。** 通用母包、转换报告、问题清单，以及含审核证据的完整交付 ZIP 都留在本地。工作流导出读取自动入库的主文件，包括已入库的 B 级样本。单独发布的人工审核版本、排除 B 级的归档和原任务的主文件互不覆盖。部分交付只包含已经提交的批次。

### 两个副本选项

- 默认保留推理。勾选「只导出正式答案」时，只在百炼副本中省略独立的推理字段。不会改写答案或用正则删除正文。
- 默认按完整模板识别内部工作原则、对话风格、深度控制及复核提示。系统身份、业务指令和用户引用保持原样。历史数据没有统一的作者标记，若自定义系统消息恰好沿用同一模板，可勾选「保留全部系统消息」。若包含多条或中途插入的系统消息，百炼转换会报告不兼容，不会擅自合并或改写角色。

## 命令行

在项目根目录和已安装依赖的环境中运行。将 `RUN_ID` 换成工作流的完整 ID，将 `training.zip` 换成母包所在路径。浏览器无法读取大文件时可用本地文件路径转换。

```shell
python -m lib.cli training-pack --run-id RUN_ID --out packages
python -m lib.cli training-pack --run-id RUN_ID --format bailian --out packages
python -m lib.cli training-pack --input training.zip --out packages
python -m lib.cli training-pack --input training.zip --answer-only --keep-system --out packages
```

命令打印 JSON 回执，`directory` 是实际输出目录。默认保存到工作区输出目录的 `training-packages/`，按输入和选项分版本存放。重复请求会核对已生成文件再复用。不同选项分别保存，转换不需要源工作流的目录、数据库或模型。退出码 0 表示本地转换完整，2 表示有排除项或执行失败。退出码 2 且有回执时，可继续使用其中的合格文件，并核查 `issues.jsonl`。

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
- 可选 `metadata` 保存训练控制、原始 CoT 分段长度、RLAIF 评分与反馈等。程序识别出的内部系统消息下标记为 `internal_system_indices`，从 0 开始。不要把整个 metadata 拼进用户消息。通用母包保留这些指令供二次处理，分享前请核查内容。
- 一个任务同时生成多个训练目标时，即使题目相同，也分别保留来源。百炼副本仅在不同来源目标投影出完全相同的训练行时合并，包含不同推导的同题样本不会因题目相同被合并。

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

| 文件 | 处理方式 |
| --- | --- |
| `text.jsonl` | 纯文本 ChatML。每个有推理的助手轮次生成一个截止当前回答的样本，历史保留正式回答，最后一轮始终输出一次。仅最后一条助手消息使用 `<think>\n…\n</think>\n\n答案`。无推理或直答模式整段输出一行。 |
| `vision.zip` | ZIP 根目录放 `data.jsonl` 和图片。消息改为内容数组，图片项仅引用文件名。合规图片保留原字节，超限静态图在副本中等比处理，长边最多 1024 像素。 |
| `tools.zip` | 工具轨迹按视觉理解的数组消息格式打包，保留工具声明、参数和回执 ID。不会执行工具或推测缺失回执。 |
| `dpo.jsonl` | `messages` 加 `chosen`、`rejected` 两个对象。ORPO、明确排序的 RLAIF 可投影为偏好对，训练目标为 DPO。 |
| `cpt.jsonl` | 每行仅有 `text`。 |

转换器按[百炼控制台格式与上传规则](https://help.aliyun.com/zh/model-studio/text-generation-tuning-data-upload-rules)分片。文本 SFT 与 DPO 每片最多 200 MB，CPT 300 MB，图片和工具 ZIP 2 GB。后续分片带编号，图片引用在各片内独立完整。多轮拆分会增加上传行数，具体哪些历史回答参与损失由训练平台决定。

`conversion.json` 记录源条数、转换与排除数量、重复投影、排除的系统消息数，各文件的行数、字节数、图片处理量和校验值。遇到中途工具调用的独立推理、带推理的偏好历史或不明确的思考标签，转换器保留母包，并把无法完整映射的源记录列在 `issues.jsonl` 中。不要把问题清单当作训练文件。本地格式校验不能替代目标模型的上下文长度、数据量、可训练范围和云端校验。
