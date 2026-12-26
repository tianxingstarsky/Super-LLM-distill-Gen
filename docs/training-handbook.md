# 从真实会话到模型训练

数简立方负责整理记录、保留证据和导出数据。**选好目标模型后，在独立训练脚本里决定模型看见什么、哪些内容参与损失、如何训练和评测。** 更换模型时可以重新读取同一份记录，按目标模型的模板转换。

第一次试用建议取一段普通问答、一段工具查询、一段失败后恢复的会话。先看脚本实际送入模型的文本和标签，再扩大批量。以下示例以文本模型为主。

从「输出打包」生成[通用训练母包或指定平台的训练文件](portable-training.md)。母包保存原记录，平台副本单独处理推理、角色和图片。当前可选择百炼、火山方舟、Vertex AI、LLaMA-Factory、ms-swift 和 TRL。

## 1. 从 DeepSeek Harness 取出完整会话

在「自动工作流」选择「Agent 上下文」和「DSH 会话库」，上传原始 `.jsonl` 或 `.jsonl.zstd` 会话，预览后确认。SQLite 搜索索引缺少完整历史。入口不可用时查看[独立导入组件说明](../plugins/dsh-dataforge/README.md#import-dsh-conversation-storage)。

也可以在已装好依赖的 `plugins/dsh-dataforge` 目录中执行以下命令。把输入文件名换成实际会话，两个输出文件均需使用新名称。

```sh
node import-conversations.mjs --input session.v4.jsonl.zstd --output conversation.jsonl --report import-report.json
```

这个命令只还原记录，不调用模型或重新执行工具。保存原始会话、导入报告和标准化记录。外部脚本可读取 `conversation.jsonl` 的 `messages` 与 `tools`，将 `import_metadata` 留作审计。也可以继续在工作流中筛选、编辑并打包。

| 会话状态 | 训练前怎样处理 |
| --- | --- |
| 请求、工具定义、调用及回执完整，结果有证据且符合任务要求 | 复用已有对话，无需再请模型重写。仍要检查目标模型模板和监督范围 |
| 缺失推理，正式回答正确 | 可保留原样做直答。若使用「仅补缺失推理」，分开标识并复核合成解释。需要原生推理时选择「排除缺失记录」 |
| 调用失败后助手改正 | 保留真实错误回执，检查恢复动作。选择性监督正确动作，避免奖励前面的错误 |
| 同一会话分叉，多个请求记录重复前缀 | 按父会话归组，训练时避免反复监督继承的前缀。切勿将不同分支的结果接到一起 |
| 出现上下文压缩替换 | 查看 `surface_replacements_preserved_in_audit`。还原的完整对话与当时模型实际看到的历史可能不同。无法还原某步依据时，先排除该步 |
| 缺工具定义、调用未闭合、回执错配或末答缺失 | 回到来源补全。不要凭助手正文补造回执，也不要把检索片段当成完整任务 |

先确认数据使用权限。对案号、个人资料、密钥等敏感信息做一致性处理，避免同一对象在问题、工具参数、回执和回答中变成不同对象。单独保管原始日志。

## 2. 选择训练文件

新建任务的 SFT 对话上限可选 1～10 轮，任务完成时可以提前结束。按用户发言统计轮数，助手连续查询多个工具仍可属于同一轮。导入的完整历史保留原有轮次。**只读明确选中的训练文件**，不要把整个导出目录的 JSONL 全部拼接。

| 目标 | 文件 | 选择方法 |
| --- | --- | --- |
| 继续预训练 CPT | `cpt.jsonl` | 读取 `text`。通常监督正文，按目标模型处理文档边界和填充 |
| 对话 SFT | `sft.jsonl`、`multiturn.jsonl` | 读取 `messages`。自适应生成每段只交付一次。旧版双目标任务可能在两份文件里包含同一首轮，合并时需去重或屏蔽重复监督 |
| 双模式 SFT | `*.with-reasoning.jsonl`、`*.answer-only.jsonl` | 启用配对导出时可见。两个视图共享答案，算一个来源。分配对应的思考开关，不把主文件当第三份样本 |
| 工具轨迹 | `agent.jsonl` | 核对 `messages`、实际工具定义 `tools` 及关联证据。`agent.negative.jsonl` 单独处理 |
| 偏好学习 | `dpo.jsonl`、`orpo.jsonl` | 读取 `prompt`、`chosen` 和 `rejected`。不要把两边都当作正例放进 SFT |

查看 `quality.json` 的 `targets` 和对应的 `*.records.json`，核对未完成、待复核、已入选及其原因。若选用 `trl_*.jsonl`，先看 `trainer_exports` 中对应目标的 `status`。只有非空且全部入选记录都能转换时才生成该目标的 TRL 文件。遇到 `incompatible` 时检查 `summary.reasons` 和 `failures`，原生训练文件仍可用来定位问题。

「流程与 CoT 优化」保留工具记录和最终答案，可编辑末轮推理。该路径的 `eligible` 代表记录保持一致，未证明工具已重放或答案正确。「工具重放验证」仅覆盖支持的环境和工具。对无法重放的真实操作，依据原始日志、结果和交付物判断，单独统计未验证样本。禁止为了验收再次发送邮件、写入案卷或执行其他有副作用的历史操作。

[长程 Agent 任务](architecture/cli-sandbox.md#查看长程执行轨迹)按模型调用次数控制执行。查看 `trace.json` 或 `trace.jsonl` 时，分别统计用户轮数、助手回合、工具请求和回执。一个用户请求可以引出几十次调用。用完整轨迹跟踪任务，再在训练脚本里选择需要监督的动作。

## 3. 决定模型看什么、学什么

以下是虚构的只读查询示例。这里的一条记录包含两个助手目标。部署时由运行环境执行查询并写入回执。

```json
{
  "tools": [
    {"type":"function","function":{"name":"read_page","description":"读取指定页","parameters":{"type":"object","properties":{"page":{"type":"integer"}},"required":["page"]}}}
  ],
  "messages": [
    {"role":"system","content":"可只读查询当前文档。"},
    {"role":"user","content":"第 3 页上登记的是哪一天？"},
    {"role":"assistant","tool_calls":[{"id":"call_1","type":"function","function":{"name":"read_page","arguments":{"page":3}}}]},
    {"role":"tool","tool_call_id":"call_1","content":"第 3 页，登记日期为 4 月 12 日。"},
    {"role":"assistant","content":"登记日期是 4 月 12 日。"}
  ]
}
```

| 位置 | 模型作为上下文可见 | 本例 SFT 监督目标 |
| --- | --- | --- |
| 系统要求、开发者要求、工具定义、用户请求 | 是 | 否 |
| 助手选择 `read_page` 与参数 | 是 | 是，包含必要的调用格式和本轮结束标记 |
| 工具回执 | 仅在调用之后 | 否 |
| 助手根据回执回答 | 是 | 是，包含结束标记 |
| 填充、审查备注、导入报告 | 填充按注意力掩码忽略，审计信息不进入对话 | 否 |

在常见因果语言模型训练中，`labels = -100` 表示该位置不直接计入交叉熵。工具回执仍应能被后续回答读到，不要同时把它的注意力掩码清零。通过因果掩码或逐轮截取前缀，保证模型预测工具调用时看不到后来的回执。**屏蔽回执损失不能保证模型永远不编造结果。** 运行时仍应在产生完整调用后结束该次生成，由执行器写入真实结果并匹配 ID。助手正文里的“已执行”不构成执行证据。

## 4. 在独立脚本中适配目标模型

需要混合不同篇幅的推理时，可在读取时[按每轮最终推理的字数分档](training-reasoning-control.md#按每轮最终推理的字数分档)。有题图的样本使用[图文处理器](../scripts/training/README.md#教学工作流的单轮终稿)，保留图像作为输入。仅在解析中出现的答案图不能作为题图提供给模型。

1. 固定模型、分词器和聊天模板版本。把角色、工具、推理字段逐项映射。DSH 导入保留 `reasoning_content`，项目的 TRL 转换使用 `thinking`。检查模板是否实际渲染该字段。对不支持的 `developer` 角色或并行调用 ID，先解决映射，不能悄悄丢弃。见[思考强度转换](training-reasoning-control.md)。
2. 处理工具参数。DSH 原始调用的参数可以是 JSON 字符串，示例采用 Transformers 期望的对象。按目标模板解析一次，核对参数类型、工具名称和每条回执的归属。见 [Transformers 工具调用](https://huggingface.co/docs/transformers/en/chat_extras)。
3. 使用[模型聊天模板](https://huggingface.co/docs/transformers/en/chat_templating)生成训练序列，完整对话通常使用 `add_generation_prompt=False`。核对特殊 token 没有重复插入，工具定义没有被漏掉。未经适配的纯文本训练器可能直接忽略结构化字段。
4. 对会话式 SFT，可用 [TRL SFTTrainer](https://huggingface.co/docs/trl/en/sft_trainer) 的 `assistant_only_loss=True`。模板需要能输出助手生成区域，检查实际生效的 `{% generation %}` 与 `{% endgeneration %}`。若只训练部分助手动作，还需在脚本中按选定回合设置标签。先检查未拼接样本，再检查批处理或拼接后的实际输入。
5. 单条记录超出上下文时，先确认用户指令、必要证据、工具边界和最终回答能否同时保留。可按完整任务切分或使用更长上下文。无法保留依赖时单独隔离，不把截断的答案当成已完成任务。

以下函数用于检查**训练器已经整理好的单条 SFT 样本**。传入一维 `input_ids`、尚未右移的 `labels` 和当前分词器。在受控环境查看解码文本，避免把敏感样本写入公共日志。

```python
from itertools import groupby

def inspect_sft_row(tokenizer, input_ids, labels):
    ids, targets = list(map(int, input_ids)), list(map(int, labels))
    if len(ids) != len(targets) or not any(v != -100 for v in targets[1:]):
        raise ValueError("Missing or misaligned targets")
    for supervised, group in groupby(zip(ids, targets), key=lambda pair: pair[1] != -100):
        part = list(group)
        if supervised and any(token != label for token, label in part):
            raise ValueError("Expected unshifted causal SFT labels")
        text = tokenizer.decode([token for token, _ in part], skip_special_tokens=False)
        print("TARGET" if supervised else "CONTEXT", repr(text))
```

对照上面的查询示例，`TARGET` 应包含工具名、参数与最终回答。回执原文只能出现在 `CONTEXT`。如果只看见最后一句，模型没有学到调用动作。如果模型还要预测回执，先检查模板与数据整理器。仓库现有的 [Qwen3.5 本地训练验证](local-training-validation.md) 会拒绝工具记录并报告 `qwen35_tool_training_not_supported`，工具适配需由外部脚本完成。

## 5. 用偏好对纠正行为

从同一份请求、相同权限和已见回执处切开。让两个候选回答面对完全相同的证据。假设工具返回“第 3 页不存在”，可将说明缺页并询问页码的回答作为优选，将声称已查到日期的回答作为负例。若允许重新检索，另一种有效工具路径同样可能正确。

项目现有 TRL 偏好导出要求两个分支都有不同的最终助手正文。只比较下一次工具调用、尚无最终回答的偏好对需另行转换。对含工具的分支，检查[外部 DPO 训练器](https://huggingface.co/docs/trl/en/dpo_trainer)实际比较的 token 范围。优先将共同回执放在共享前缀里，避免把外部环境的不同输出计为模型偏好。

## 6. 训练与验收

- **先划分再扩写。** 同案、同文档、同一会话分支和对应的推理版与直答版放在同一分组。保留未见案件、未见工具和不同表达的测试题。先测原模型，固定采样设置、可用工具、超时和上下文条件。
- **先小批再扩量。** 用一个小批次核查模板、标签、有效监督 token 数、显存和生成终止。正式试验可先训练一轮，保留原权重和断点。记录数据摘要、训练脚本版本、模型版本、随机种子、学习率、有效批量及实际训练步数。单独记录被截断和被排除的样本。
- **用同题对照验收。** 逐题看原模型与新模型谁改对了、谁改错了。分别统计回答正确率、用户约束满足率、工具执行成功率、整体任务完成率、无证据却声称成功的次数、未完成率和耗时。保留分母，单列不可验证的结果。比较直答与思考模式时分别出表。
- **检查模型是否读取回执。** 对同一查询在受控环境中替换返回日期，再分别返回空结果、超时和权限不足。预期回答随证据改变。若始终回答同一日期，回查数据重复、回执可见性、监督范围和运行时工具实现。即使训练损失下降，也要以未见任务的实际表现决定是否采用新权重。
