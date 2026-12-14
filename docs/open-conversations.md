# 从核对过的回答扩展开放对话

`python -m lib.cli open-conversations` 适用于助手身份、产品介绍、支持问答以及需要反复练习的沟通场景。先确定值得学习的回复，再让本机模型模拟不同用户的表达。单轮和多轮都按原顺序保留助手原话。本功能只准备直接回答的 SFT 数据，不生成推理，也不启动训练。已有推理、工具消息、文档归因和自由解题请走对应的原工作流。

## 准备底稿

把有权使用的内容保存在本机 UTF-8 JSONL 文件，每行一段对话。以下是虚构示例。

```jsonl
{"seed_id":"hours","category":"service","source":"notice-v2","split":"train","turns":[["书店什么时候开门？","工作日上午九点开门。"],["周末呢？","周末十点开门。"]],"opening_any":["书店","书铺"]}
{"seed_id":"returns","category":"service","source":"returns-v1","split":"holdout","turns":[["没带小票怎么退书？","可以先提供电子订单号核对购买记录。"]]}
```

- `seed_id` 标识一份底稿。围绕同一事件写出的变体应放在同一侧。提前单独编写 `holdout`，它不进入模型请求。程序检查规范化首问、相似首问和跨分区相同回答，无法证明语义完全独立。
- `category` 和 `source` 用于追溯类别和依据版本，写入索引。为身份问答分清助手开发者、上游基座、产品名称和服务主体。容易变动的电话、客户、人数或承诺必须有依据。加入普通话题来检查不必要的自我介绍。
- `turns` 中的每项都是一对用户发言与已核对的助手回答。底稿直接保留，请先检查。需要回答多样性时，为不同场景分别撰写回复。已包含复杂结构的记录会被拒绝，避免静默丢弃字段。
- `opening_any` 可选。只在首问必须指出某个主体时提供若干称呼。改写后一个也没提到就隔离。真实指代可以省略时请留空。

## 使用本地服务

```shell
python -m lib.cli open-conversations --source seeds.jsonl --output runs/originals --variants 0
python -m lib.cli open-conversations --source seeds.jsonl --output runs/expanded --model MODEL_ID --cache runs/receipts --variants 12 --per-answer 6
python -m lib.cli open-conversations --source seeds.jsonl --output runs/rechecked --model MODEL_ID --cache runs/receipts --variants 12 --per-answer 3 --offline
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
