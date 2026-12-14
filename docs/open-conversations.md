# 开放式问答

## 从工作流生成新对话

进入 **数据生成 → 自动生成 → 开放问答与需求**。选择 SFT 或多轮对话，按原有节点选择模型和评审方式。需要同时生产偏好数据时，可以勾选相应目标。

| 输入 | 示例 |
| --- | --- |
| 对话目标 | 有人随口问书店何时开门，有人要写活动通知，也有人临时改了到访日期。 |
| 已确认事实 | 书店工作日上午九点开门，周末上午十点。节假日安排尚未公布。 |

事实栏只需要可确认的要点。身份任务要分清开发方、基础模型发布方、产品和可作出的承诺。留空时沿用原来的开放需求流程。填写后，规划和指导员用这些事实选题，回答者结合用户当前发言、语气与真实历史作答。后续追问不接收额外的事实清单，评审按相同事实核对。假设场景不能替代真实用户约束。

节点提示词、原生推理、导出和人工复核仍使用原工作流的设置。事实保存在本机草稿和任务快照中，并会发送给相应节点的模型。事实清单不会自动写入训练消息，回复中仍可能引用相关事实。复制任务时可修改事实，已开始的任务保留原版本。不同事实版本的任务请分别返工。

抽检时对照同一事实下不同口吻和用途的回答，特别检查多轮改口、错误前提、对未知事项的断言和无关话题里的宣传。只问名字时重复同一个专名是合理的。回答文本不同也不能单独证明训练后能够泛化。

## 用本地模型回答已有问题

将已核实事实保存为 UTF-8 的 `facts.txt`，用户发言保存为 `questions.jsonl`。每行一段对话，只含唯一编号和按顺序排列的用户发言。独立留验问题请另存，不能混入输入。

```jsonl
{"seed_id":"weekday","questions":["明早几点开门？","我说的是周日。"]}
{"seed_id":"announcement","questions":["请替书店写一份面向读者的营业时间通知。"]}
```

```sh
python -m lib.cli open-conversations --source questions.jsonl --facts facts.txt --model MODEL_ID --output runs/fresh --cache runs/receipts
```

默认一次处理一段对话。需要合批时加 `--batch-size 8`，只有适合共享请求的输入才应放在同一批。每轮只给出各自已生成的历史和当轮问题。末轮结束后统一核对，编号混乱、缺少决定和不合格项留在本机待查。默认每组完整回答仅保留一次，可用 `--per-answer` 调整。该限制只用于此命令，不强制工作流把必须准确重复的专名换一种写法。

`train.jsonl` 是直接回答候选，`train_index.jsonl` 保存每轮和核对请求的编号与收据键，`discarded.jsonl` 保留未采用项。事实快照与收据均留在本机。修改事实、历史或提示会使对应旧缓存失效。加 `--offline` 回放必须完全匹配的收据。这里不启动训练。

## 兼容已有固定回答的底稿

仅在原文确需逐字保留时显式选择 `--keep-answers`。此模式只变换用户问法。

把有权使用的内容保存在本机 UTF-8 JSONL 文件，每行一段对话。以下是虚构示例。

```jsonl
{"seed_id":"hours","category":"service","source":"notice-v2","split":"train","turns":[["书店什么时候开门？","工作日上午九点开门。"],["周末呢？","周末十点开门。"]],"opening_any":["书店","书铺"]}
{"seed_id":"returns","category":"service","source":"returns-v1","split":"holdout","turns":[["没带小票怎么退书？","可以先提供电子订单号核对购买记录。"]]}
```

- `seed_id` 标识一份底稿。围绕同一事件写出的变体应放在同一侧。提前单独编写 `holdout`，它不进入模型请求。程序检查规范化首问、相似首问和跨分区相同回答，无法证明语义完全独立。
- `category` 和 `source` 用于追溯类别和依据版本，写入索引。为身份问答分清助手开发者、上游基座、产品名称和服务主体。容易变动的电话、客户、人数或承诺必须有依据。加入普通话题来检查不必要的自我介绍。
- `turns` 中的每项都是一对用户发言与已核对的助手回答。底稿直接保留，请先检查。已包含复杂结构的记录会被拒绝，避免静默丢弃字段。
- `opening_any` 可选。只在首问必须指出某个主体时提供若干称呼。改写后一个也没提到就隔离。真实指代可以省略时请留空。

## 使用本地服务

```shell
python -m lib.cli open-conversations --keep-answers --source seeds.jsonl --output runs/originals --variants 0
python -m lib.cli open-conversations --keep-answers --source seeds.jsonl --output runs/expanded --model MODEL_ID --cache runs/receipts --variants 12 --per-answer 6
python -m lib.cli open-conversations --keep-answers --source seeds.jsonl --output runs/rechecked --model MODEL_ID --cache runs/receipts --variants 12 --per-answer 3 --offline
```

第一条只整理底稿。扩写使用本机 llama.cpp 兼容服务，默认地址为 `http://127.0.0.1:8080`。用 `--url` 指定其他回环端口，`--model` 填入该服务实际加载的模型标识。沿用本机调度器和容量检查，每槽至少 90,000 上下文，单次输出上限 32,768。扩写使用直接回答模式。

每份需要扩写的训练底稿发出一次用户模拟请求，轮数和角色合格的问法合并做一次配对核对。没有可核对的问法就跳过这次请求。助手答复取自底稿，模型无权改写。缺失、冲突的核对结果不会计作通过。单次最多请求 64 组，实际数量取决于核对、首问去重和完整回答组出现次数上限。多个底稿共享相同回答组时也共用上限。它对每一轮中的通用套话没有单独限频。

## 检查和修订

- `train.jsonl` 和 `holdout.jsonl` 只含对话及训练控制。不要把留验集混入训练。项目的 Qwen3.5 读取示例可用 `--effort-mapping scripts/training/qwen35-low-off.json` 将这类 `low` 记录映射为直接回答。默认五档全开，详见[训练加载示例](../scripts/training/README.md)。
- 同行号的 `*_index.jsonl` 提供来源、底稿和样本摘要。判断 `aligned` 仅表示模型接受了问答配对，不能证明底稿正确。自检使用同一模型，仍要抽查错配、额外要求、主体混淆与语言切换。
- `summary.json` 分开记录底稿、扩写、排除、实际调用与缓存回放。`batches.jsonl` 可追到每份请求。`discarded.jsonl` 保留可配对但未采用的候选。错误轮数等无法组装的原文保存在本地收据里。
- 若某个改写不合适，把对应 `sample_id` 单独写一行到文本文件，以 `--exclude exclude.txt --offline` 重新输出到新目录。底稿有误时直接改源文件。请求内容变更后，缺少新收据的离线运行会停止，去掉 `--offline` 可补齐。中断后沿用相同缓存恢复。收据和底稿含原文，留在私有目录。
- 训练时从同一扩写池选择一版。不要拼接不同上限下的输出。按独立场景和回答统计覆盖，额外用新问法、错误前提、无关话题检查模型是否学会恰当地应用身份。

入口是 `lib/bootstrap/open_conversation.py`，工作流域负责筛选和交付，提示词归 `lib/prompts/open_conversation.py`。行为验证见 `tests/test_open_conversation.py`。
