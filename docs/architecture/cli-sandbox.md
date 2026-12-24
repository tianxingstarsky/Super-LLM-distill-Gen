# CLI 代码练习

## 真实仓库长任务

`agent-repository` 让本机模型从一个问题开始，跨文件定位、修改、试跑并提交补丁。当前支持 Python 仓库的 pytest 或 Django 测试。需要下文列出的固定 Docker 镜像、可调用工具的本地模型和与镜像兼容的离线依赖。不要把密钥、线上目录、隐藏用例或参考答案放进基线和依赖目录。仅使用自己准备、核对过的题包，运行记录留在本地。

每个题包包含 `task.json`、干净的仓库子目录及 `overlay/`。以下示例中，`source/` 下有待修复的 `example/` 包和原有测试。`overlay/tests/test_boundary.py` 是独立验收文件，与基线中的文件路径相对齐，可覆盖原测试。补充测试也放在 `overlay/`。依赖目录可以为空。

```json
{
  "package": "example",
  "runner": "pytest",
  "source": "source",
  "problem": "Fix the date range calculation across leap years. Preserve the public API.",
  "public": ["tests/test_dates.py"],
  "holdout": ["tests/test_boundary.py"]
}
```

```sh
python -m lib.cli agent-repository --project cases/calendar --dependencies cases/deps --out .dataforge/repository-trials --model LOCAL_MODEL_ID
```

- 同一依赖环境可重复传入 `--project`，目录名必须互异。Django 使用 `"runner": "django"`，以 `aggregation` 或完整测试类、方法名作标签。可选的 `supplement` 与 `holdout` 使用同种选择器，适合单独验证题面示例。
- 启动时在基线运行各组测试。公开测试必须通过，留出组必须复现断言失败。环境异常或跳过会留下 `baseline_inconclusive`。先用已知修复单独核对题包，参考补丁不要交给作者。
- 作者只接收题面，按需查看基线 Python 文件，改动只覆盖包内已有实现。公开回归按版本缓存。临时 Python 实验在独立容器执行，运行时只有基线、当前编辑、依赖与实验脚本。不能读取宿主目录和留出文件。实验不计入交卷成绩。每题默认 64 次模型请求，`--max-calls` 可在开始前设为 1 至 256，最多 8 个不同实验、16 个不同版本的公开回归。
- `progress.json` 显示最近一次操作。题目目录下的 `author/requests/` 留存请求和响应。`submission.json` 包含提交说明、候选文件和统一差异。未提交或未测试最终版本记为 `incomplete`。交卷后另起容器核验公开、留出和补充测试。超时、跳过、用例减少或缺少收据都不会计作通过。
- 批次 `summary.json` 逐题记录证据和调用量。用相同参数和输出目录恢复，已确认的响应按父记录和请求内容复用。遇到未确认请求、题包变化或依赖变化，排查原目录的收据，另开批次才能从头再测。保持输入目录只读，输出目录放在题包和依赖之外。
- `checks_passed` 只代表所选测试通过，不保证修复覆盖所有语义，也不自动写入训练集。公开基准题保留为评测材料，避免污染后续训练。

### 查看长程执行轨迹

对话长度按用户发言计。用户只提一次要求时，Agent 仍可连续阅读、修改、测试和提交。SFT 的对话轮数设置不限制 Agent 执行，也不截短导入的会话。新任务在本机受控环境启动，直接查看已有轨迹不会重放任何工具。

仓库任务结束后打开题目目录的 `trace.json`。独立练习用 `trace.jsonl`。可用同一条命令离线查看两种文件。

```sh
python -m lib.cli agent-trace --input .dataforge/repository-trials/calendar/trace.json
```

`trajectory` 分列用户发言数、助手回合数、工具请求数和回执数。一次模型响应可以请求多个工具。被拒绝的请求也有错误回执，因此回执数不能当成成功次数。报告中的 `no_cli` 仅表示未识别到终端命令，读文件和编辑等结构化操作仍计入工具请求。

若导入的窗口从孤立回执开始，报告仍可显示原始消息数量，但标记为 `invalid` 并给出 `issue`。先找回完整会话，核对调用 ID 及实际返回。同一会话的重叠窗口不能按多项任务累计。

在仓库的 `summary.json` 查看 `activity.execution`，在练习的 `report.json` 查看 `execution`。达到 `max_calls` 且未交付时，`stop_reason` 为 `call_limit`。实际请求用量以原始收据为准，恢复时不重复计入已复用的回合。

仓库记录只包含本次作者实际操作、工具清单及回执，排除演示与隐藏验收。若该次续接前稿，`inherited_dialogue_sha256` 标明所依赖的前序对话，原始上下文保存在 `author/requests/`。不要将续接片段当成独立任务。仓库交卷保留真实的 `finish` 调用及其返回，交付文字在 `finish` 的 `answer` 参数中。工具提交成功、独立测试通过和可作为训练正例需要分别核实。

### 保留有效修改，检查原题

新建任务使用 `repository-author/5`。开始前有四轮独立练习，分别讨论默认调用、副作用、退回有效版本和交卷。真实问题仍是最后一条用户消息。恢复时保留原任务的协议和请求，不能中途更换经验。

- 每次编辑保存差异和父版本。用 `history` 找出已测过的版本，用 `restore` 回到指定编号，再保留其中的有效修改。0 代表干净基线。相同代码复用相同版本的检查结果。旧分支仍可查。
- `experiment` 可以先用原题的公开入口复现问题。探索时用 `retain=false`。指定 `retain=true` 时，即使首次执行失败，符合要求的断言脚本也会保留，最多同时保留两份。后续 `test` 按当前代码复跑，不占手动实验次数。脚本超时或失败时无法带着该断言交卷。8 次手动实验用尽时，当前版本若有失败的保留实验，可再试一次修正脚本，仍计入模型调用上限。
- 每轮反馈带当前版本、测试和自检状态。临近交卷时，若已确认退步，程序只可恢复到通过公开测试及全部当前保留断言的非基线版本。恢复不代表验收成功，仍需交卷并通过独立测试。
- 模型若对原要求理解有误，可以用 `retire` 说明原因并撤回自编断言。撤回记录、原脚本和当时状态保存在 `submission.json` 中。不能用它取消项目测试或留出验收。是否主动保留断言、选择哪个历史版本，取决于作者的实际工具调用。
- `submission.json` 同时记录最终版本、完整修订树、公开回归和保留断言的状态。自编断言可能缺项，单看测试总数不能证明原始需求已经覆盖。

### 持续处理仓库任务

为收件箱、题包父目录、离线依赖和输出分别建立互不嵌套的本机目录。先将上文所述的完整题包放入 `cases/projects/calendar/`。模型和 Docker 就绪后，在仓库根目录启动。把 `LOCAL_MODEL_ID` 换成实际提供服务的本地模型名。

```sh
python -m scripts.watch_repository_worker --inbox cases/inbox --projects cases/projects --dependencies cases/deps --out .dataforge/repo-service --model LOCAL_MODEL_ID --watch-seconds 10
```

把 UTF-8 文本写到临时文件，写完再原子改名为收件箱里的新 `.jsonl` 文件。每行只传已经核对的题包目录名。可另加一个记录用的 `id`。不要在投递文件里传绝对路径、命令、模型名或测试内容。

```jsonl
{"project":"calendar"}
```

同一题包重复投递只处理一次，改 `id` 不能重跑。其他题包使用完全相同的题面时也会被拦下。需要重测时另建输出目录。只处理一次用 `python -m lib.cli agent-repository-worker`，传相同参数并去掉 `--watch-seconds`。

**看状态和停机**

- `heartbeat.json` 每 30 秒更新进程状态。`current.json` 记录当前阶段，题目目录 `jobs/<key>/control/progress.json` 记录最近一次工具操作。心跳只能说明进程还活着。长模型请求中要结合服务端状态判断进展。
- `accepted.jsonl` 的 `submission` 指向本题通过独立验收的整份补丁。`quarantine.jsonl` 给出未通过原因。各次尝试的代码和收据保存在 `jobs/<key>/` 下的独立目录。候选经验的 `trial/` 只供对照。这些是评测产物，不会合入代码、推送仓库或自动训练。
- 每题结算更新 SQLite 和 `last-completed.json`。队列清空、暂停和停止时重建索引及 `summary.json`。总调用量包含主任务、候选对照和可核实的经验提炼。`elapsed_seconds` 是累计模型耗时，未确认消耗以收据为准。
- 在输出目录新建空文件 `stop.request`。当前请求完成后会在下次派发前停下。移走标志，用相同命令恢复。已确认请求从收据恢复，发出后无确认的请求隔离处理。运行中保持模型、输入、预算与经验设置不变。
- 本地模型、Docker 暂时不可用或磁盘余量低于 `--min-free-mib`（默认 1024）时暂停派发，间隔最长 120 秒自动重试。磁盘仍需给单次请求和临时容器留出空间。异常退出由启动器退避重启。参数错误、目录冲突或已有实例时直接退出。需要跨重启运行时，在宿主进程管理器内托管上面的命令，工作目录设为项目根目录，并配置模型与 Docker 自启。命令本身不会修改系统启动项。

**经验何时生效**

- 默认每积累 3 道不同题的已确认失败，用同一台本机模型和 Google ReasoningBank 合并提炼一次。可重复传 `--history` 导入以往单题目录，先核对输入、补丁、测试和对话。旧版 v4 只接受独立测试确认的失败。缺少证据的历史不要传入。设置 `--evolve-after 0` 可关闭提炼。
- 提炼只用工具行为和实际结果，不向下一题转发源码、旧推理或留出用例。解题保留原上下文和输出上限。提炼的输出额外限制在上下文的一半以内，给多题记录预留输入空间。提炼中断且无可验证的候选收据时标为 `blocked`，不自动重发。
- 有候选时，在后续不同题上用相同题包、配置和调用上限对照。每题最多多跑一份候选，`--max-calls` 对每个版本分别生效。主版本证据不足时跳过对照。对照失败不会替换主版本的结果。
- 默认需要 3 道配对题，可通过 `--trial-size` 调整，最低 2 道。有新增通过、没有丢失交卷或任何组失败数上升，且证据齐全时，才给本队列后续任务启用新经验。平局保留旧版。查看 `summary.json` 中的 `evolution` 获取候选、父版和逐题决定。每个队列使用独立经验库，其他工作流不受影响。

### 用 MaTTS 比较同一道题的多次尝试

日常无人值守建议新建队列并使用 `--matts adaptive`。模式、提示词摘要和每次尝试的调用上限在队列创建时冻结。既有队列省略该参数可以原样恢复。

```sh
python -m scripts.watch_repository_worker --inbox cases/inbox --projects cases/projects --dependencies cases/deps --out .dataforge/repo-adaptive --model LOCAL_MODEL_ID --watch-seconds 15 --matts adaptive
```

| 模式 | 首稿之后做什么 | 每题最多几次作者尝试 |
| --- | --- | --- |
| `off`（默认） | 保留原流程 | 1 |
| `adaptive` | 首稿通过即结束。有可判定的失败时优先接着已有修改复核，没有补丁时独立重试 | 2 |
| `parallel` | 从相同原始代码出发，另起独立会话从调用者角度排查 | 2 |
| `sequential` | 有改动时沿用原对话、修订稿和有效断言，在新副本上复核 | 2 |
| `both` | 各做一次独立探索和原稿复核。复核者看不到另一条探索路径 | 3 |

每次作者尝试都可多次调用模型，受各自的 `--max-calls` 限制。独立路径在单槽本机引擎上依次执行。复核副本的修订 0 是原稿，公开测试和保留的断言必须重跑。原题与先前工具回应完整保留，作者拿不到隐藏用例或验收报告。首稿通过则优先交付，其他情况按独立探索、原稿复核的顺序取第一份完整通过的补丁。严禁混合不同补丁的测试结果。

发生同题探索时查看 `jobs/<key>/selection.json`。它记录每次结果、选用的目录与对照是否有足够证据。`summary.json` 的 `exploration` 只统计实际展开的题，分别列出首稿通过、补救成功和仍未完成的题数。总用量包含未选中的尝试。用隐藏验收选出的结果应单列，不能当首稿准确率。

同题至少有两份不同且验证完整的交卷时，队列将公开工具动作、修订关系和各组实际结果交给 [Google ReasoningBank 的 MaTTS 提炼入口](https://github.com/google-research/reasoning-bank/blob/ed80611788292ea739f1effd31f16c53823b8a0d/WebArena/induce_scaling.py)。这组记录可单独提炼一次，无需凑齐不同题数。同向结果不能证明某种做法更优，允许没有新经验。单题尝试不足时，已核实的首稿失败仍能进入普通失败批次。

已有记录可在启动时加 `--contrast-history runs/task/control runs/task/independent runs/task/refine`。每组提供至少两份完整目录，接续稿须附带父稿。作者无需重复推理，提炼会使用本机模型。问题、题包、测试基线、父稿和收据必须匹配。已学习的题不能再给同一队列的候选经验计分。

存在待验证经验时，新题只进行原经验和候选经验各一次的配对测试，暂停额外探索。采用条件见上文。该实现借鉴 [MaTTS 论文第 3.3 节](https://arxiv.org/html/2509.25140v2)，按仓库可执行的测试结果选择交付，顺序复核和同题对照共享经验提炼入口。经验只影响后续作者上下文，参数训练需要另行启动。

### 从历史尝试中选用经验

在任务完成后，用本机模型从同题的一次或多次尝试提炼候选。按顺序重复传入 `--attempt`。先独立核实结论，再填写依据。没有结论时保留原记录，暂不学习。不要把解法、具体隐藏条件或私有原文放进依据。

```sh
python -m lib.cli agent-repository-learn --attempt .dataforge/repository-trials/calendar --library .dataforge/repository-lessons --model LOCAL_MODEL_ID --outcome failure --evidence "The default entry point still failed although a custom option and the public tests passed."
```

程序核对本地对话收据，按时间提取工具名称、部分执行状态和交付信息，保留原收据摘要。代码、旧推理、工具输出原文和独立测试文件不会自动复制进学习请求。Google ReasoningBank 根据这份记录和操作者的依据生成候选。模型可能建议不更新。学习过程不改变权重，不自动启用候选，也不改变运行中任务。

检查输出的条目，选择可以迁移的内容，给**新批次**指定同一经验库和版本。编号从 1 开始。可以传入 `--lesson VERSION_ID:1,3`，也可以重复传入不同版本。与原题绑定的补丁或具体答案不要选。省略 `--lesson` 时只使用内置练习。

```sh
python -m lib.cli agent-repository --project cases/calendar --dependencies cases/deps --out .dataforge/repository-next --model LOCAL_MODEL_ID --library .dataforge/repository-lessons --lesson VERSION_ID:1
```

每份选中的版本形成一轮实践问答。行为摘要和所选经验进入作者的上下文。用 `inputs.json` 核对采用的版本与条目，用 `author/requests/01-assistant.json` 查看实际消息。恢复时传入相同参数。用旧题对照时，要另选未见任务才能判断迁移效果。

已有记录交给 `agent-trace` 离线索引。要观察模型动手排错时，使用单独的 `agent-sandbox`。它只接收内置项目名。不能输入外部轨迹中的命令、仓库路径或任意脚本。

新任务的仓库作者协议 v3 会留出最后一次交付机会。还剩一次调用时，程序在容器内运行尚未检查的改动。当前版本通过公开回归后，最后一次调用只允许提交说明。未通过或没有提交仍保留候选补丁，所有独立验收保持不变。恢复 v1、v2 任务仍使用启动时的协议。

### 上游补丁改写了原测试时

对带测试补丁的历史 Python 题目，在 `task.json` 用一个 `patched_pytest` 字段代替 `public` 和 `holdout`。提供完整的补丁后用例列表，如 `["tests/test_dates.py::test_range", "tests/test_dates.py::test_leap"]`。支持模块函数和类方法。上游仅列出函数名时，先核对所在文件，确保对应唯一。

程序比较基线和补丁后的测试函数语法树。相同的函数可供作者公开回归，新增及改写的函数只在交卷后按补丁版本执行。最终验收仍覆盖完整列表。找不到函数、列表重复或没有可用的稳定回归时停止。只看用例名称可能要求作者同时满足互相矛盾的新旧断言。语法树比较无法发现夹具、辅助函数或依赖变化带来的语义差异，仍要用原版与已知修复做预检。手工指定的两组用例继续按原选择执行。

系统还会找出补丁中新增或改写、却未列入选择器的 `test_*` 函数与方法。它们单列在 `additional`，不改变题库留出组的分母。已由 `supplement` 整文件或按名称覆盖的用例不会重复派发。额外组有失败或无法确认时，整题不能记为全部通过。这一机制不能发现测试文件本身没有覆盖的需求。

## 无人值守的代码样本队列

`agent-produce` 从本地文件接收任务，独立核对代码，按证据修订，最后分流到单问代码 SFT 或隔离清单。输入可以是已有的代码问答、带代码块的 Agent 记录、内置新任务或已经完成的接手实验。使用下文的 Linux Docker 镜像，确认 Ruff 在 PATH 上，并启动支持强制工具提交的本机模型服务。不要把投递目录开放为公共文件上传服务。

先创建收件目录。下面的命令每十秒查看一次新文件，不会在空闲时发送模型请求。删除 `--watch-seconds 10` 可只消费一次。把 `LOCAL_MODEL_ID` 换成正在运行的本机模型名。

```sh
python -m lib.cli agent-produce --input .dataforge/agent-inbox --out .dataforge/agent-library --model LOCAL_MODEL_ID --watch-seconds 10
```

### 如何投递

每个文件使用 UTF-8，每行一个 JSON 对象。先在收件目录写完临时文件，关闭后再改名为新的 `.jsonl` 文件。无需提交审批。也可以把 `--input` 直接指向一份已完成的 JSONL 文件。输入与输出使用不同目录。

```jsonl
{"task":"manifest","request":"怎么把零行的文件给丢了？修一下清单。"}
{"request":"写一个函数 stable(items)，对字符串列表按首次出现的顺序去重。","source":"def stable(items):\n    return sorted(set(items))","answer":"排序并去重。","probe":{"function":"stable","public":[{"args":[["b","a","b"]],"expected":["b","a"]}],"hidden":[{"args":[[]],"expected":[]},{"args":[["D","c","D"]],"expected":["D","c"]}]}}
```

- `task` 可选 `pagination`、`manifest` 或 `receipts`。只运行一位有示范的作者与独立接手者，不购买对照实验。每位作者的调用上限默认 10 次。原任务或接手未交付、未复测或未通过行为检查时，该题隔离。
- 复用已有成果时，在启动命令中显式指定 `--runs .dataforge` 等可信父目录。以 `{"run":"page-trial","arm":"coached"}` 选择该目录下已完成的 `agent-maintain` 结果。默认组为 `coached`。不接受嵌套路径。
- 自带纯函数稿可给 `request`、`source`、可选的 `answer`，或给标准 `messages` 记录，最后助手答复须含唯一的 Python 或 py 围栏代码块。两种都需要 `probe`。系统不会执行聊天里的工具指令。多次用户原话按顺序拼成一问，适合需求可以直接合并的记录。依赖缺失文件、隐含授权或外部状态的项目不适合此通道。
- `probe` 用真实预期值核对单个 Python 纯函数。每组 1–64 条不同的输入，`args` 为列表，可附 `kwargs`。只支持标准 JSON 返回值，不修改入参，不依赖导入、外部进程或多文件工程。源码最多 16 KiB。公开与隐藏输入分容器执行，预期结果留在宿主比对。审查员可见公开用例，拿不到隐藏输入或预期结果。没有适用验收条件的样本直接隔离。

### 自动修订与放行

Ruff 只对副本排版。代码还要通过用例、静态检查和签名保护。内置题额外跑原任务、新需求以及固定大输入，要求结果正确、峰值额外分配低于 200,000 B。这个上限只用于输入至少五万项、返回至多百项的三个特定负载，不能用来衡量任意项目。

每版由独立会话作一次结构化决定。合并接手任务时重新对照用户最初的源码，整合交付说明。若修订引入新的公开回归，程序允许再针对新失败修正一次，最多审查三个不同阶段。隐藏项失败不能单独触发反复试探。没有完整证据、未修复或被否决都进入隔离，不能回退发布旧稿。

### 看进度与恢复

| 文件 | 用途 |
| --- | --- |
| `current.json` | 当前任务键、等待、暂停或停止状态 |
| `summary.json` | 上一次汇总的入库、隔离、待办与已结算调用用量。含同批旧收据，重复运行不重复计数。未确认调用的 token 数未知 |
| `accepted.jsonl` | 只含一问一答的 SFT。工具动作与推理原文保留在本机记录，不伪造修订后的执行轨迹 |
| `quarantine.jsonl` | 未放行条目的键与原因码，如 `functional_checks`、`missing_verifiable_cases` |
| `jobs/<key>/` | 输入版本、各稿检查、审查决定、实际请求和用量。原始记录可能含敏感信息，不要公开该目录 |
| `queue.sqlite3` | 每条独立结算。重复投递按规范内容去重，忽略外层 id。相同问题只发一份。JSONL 从该库重建 |

常驻时，模型服务或容器暂时不可用会暂停并逐步退避，最长间隔 120 秒。已发出但响应状态不明的请求标为 `unconfirmed_request`，不盲目重发。重新执行同一命令可以恢复中断批次，旧输入文件仍在时不会重复出库。修改模型、协议或任务版本须换新输出目录。同一队列只允许一个消费者。

在输出目录新建空文件 `stop.request`，程序将在当前条目结算后停止。重启前移走该标记。进程退出或机器重启后，需要重新启动命令或自行交给进程管理器。此命令不会安装系统服务、训练模型、修改外部仓库或授予云端编辑权限。

## 将多轮任务整理成一问

把已有的标准 Agent 轨迹交给 `agent-brief`，先生成一句可独立交给新会话的候选请求。原文件不改动。

```sh
python -m lib.cli agent-brief --input conversations.jsonl --line 8 --turns 2 --model LOCAL_MODEL_ID --out .dataforge/proposal
```

`--line` 从 1 开始。示例只向本机模型提供前两次用户发言。省略 `--turns` 会提供全部用户原话。如果后面有用户根据结果作出的决定，应用这个参数把决定留在原记录。只取一次发言时直接复制，不需要模型。旧助手回复、推理、系统消息、工具定义和回执均不参与改写。用户发言中自己提及的旧结果仍需检查。

`brief.json` 记录候选请求、来源摘要、纳入和排除的消息下标（从 0 开始）。多轮合并只调用一次模型，发包与响应保存在 `requests/`。输出仅供检查和设计新任务，永远不授予原会话权限。检查有没有偷带结果、提前同意额外操作或丢失条件。涉及后续授权时可以停在请求确认，或另做明确预授权的模拟题，分别统计。

在内置工程上试一问时，选与已核对的请求对应的项目。下面的测试不给模型完整题面、历史解法或多轮示范。

```sh
python -m lib.cli agent-sandbox --backend linux --task pagination --model LOCAL_MODEL_ID --write-code --no-coaching --request "分页有时候会漏掉最后一页，帮我修好，跑一下测试。" --out .dataforge/one-question
```

一次用户发言可以产生多次自主工具调用。查看源码时会附公开用例。公开测试通过后，工具会用相同输入分别执行原版和当前版，方便核实解释。隐藏用例只在结束后运行。试验只在匹配的内置工程中执行，历史轨迹不会自动转成可执行的环境。

## 核对运行环境

在项目根目录运行。没有 `--model` 时只做确定性验收，不请求模型。每次 `--out` 须指向新目录。

```sh
docker pull docker.io/library/python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
python -m lib.cli agent-sandbox --backend linux --task pagination --out .dataforge/check-page
```

| 后端 | 运行位置 | 容许的操作 |
| --- | --- | --- |
| linux | Docker 上的固定 Python 镜像 | 可选模型编写单个模块。容器无宿主目录挂载，禁用外部网络，根文件系统只读，以非 root 身份运行，有临时空间和资源上限。 |
| macos | 仅供本地实验，尚未通过验收 | 固定操作。工具缺失或探测失败时停止。GitHub 托管任务不运行此后端。 |
| powershell | Windows PowerShell | 临时目录、精简环境和固定操作。没有 OS 级隔离，不接受模型源码。 |

在对应操作系统上选择匹配的后端。不支持时不会回退到宿主执行。macOS 和 Windows 无需拉取镜像。Docker 任务不自动下载镜像。跨平台检查可使用 [专用工作流](../../ci/cli-sandbox.md)。只使用已审阅的内置源码，不传本地记录或模型凭据。

`pagination` 检查分页边界，`manifest` 核对零行与未知行数。自检先复现故障、应用一个错误补丁并验证它确实失败，再验收标准补丁与固定的 Qwen4 输出。比较不同机器的 `reviewed_source_sha256` 可核对是否执行了相同源码。自检结果不计入自主解题率。

## 用本机模型做题

```sh
python -m lib.cli agent-sandbox --backend linux --task receipts --model LOCAL_MODEL_ID --write-code --out .dataforge/run-receipts
python -m lib.cli agent-trace --input .dataforge/run-receipts/trace.jsonl
```

替换 `LOCAL_MODEL_ID` 为本机服务实际模型名。默认连接回环地址的 8080 端口，只支持兼容本地教学工具协议的服务。默认请求 262144 上下文和 250000 输出容量，按本机容量调整 `--context-tokens` 与 `--max-tokens`。练习、接手及代码生产每个独立会话默认最多十次调用，含交付。可用 `--max-calls` 调整为 1 至 256，用 `--no-coaching` 关闭多轮示范。

- 不加 `--write-code` 时，模型在已登记动作中自主选择，可查看源码、选择候选补丁并运行检查。此模式适配前两题。
- 加入该选项时只在 Linux 容器执行，移除候选补丁。模型提交完整目标模块，下一次测试用全新容器载入。不会将模型代码作为宿主程序运行。
- `receipts` 为仅限自主编写的工具回执配对题，涉及乱序、跨会话、复用 ID、单遍输入和严格退出码类型。公开检查通过时向作者附上同一乱序输入的改前和改后输出。隐藏验收不会回传给作者。

## 让新的会话接手代码

先准备上文的 Linux 镜像、本地模型服务和可写的输出父目录。在同一个项目上比较两种写法，建议先用短问题。

```sh
python -m lib.cli agent-maintain --task pagination --request "分页有时候会漏掉最后一页，帮我修好，跑一下测试。" --model LOCAL_MODEL_ID --out .dataforge/page-trial
```

两组作者使用同一模型、系统要求和工具。`control` 没有示范，`coached` 增加跨题多轮示范。每位作者只收到一次实际请求，可以自己查代码、写文件、复测和交付。两组都能看到公开测试后的修改对照与可用的 Ruff 建议。

首个任务交付并通过公开、隐藏检查后，另开会话给一个新需求。接手者能看到交付代码，拿不到前面的对话、示范或隐藏测试。最后在容器里重新跑原需求和新需求。一次完整对比最多四个会话，`--max-calls` 按会话计数，默认每个会话 10 次。不会训练模型。

| 内置工程 | 初始故障 | 接手需求 | 额外负载 |
| --- | --- | --- | --- |
| `pagination` | 漏判末页 | 追加数据时保持分页快照 | 从百万行快照取 25 行 |
| `manifest` | 漏掉空文件 | 可选按名称合并 | 五万条归为一百个名称 |
| `receipts` | 并发回执配错 | 可配置成功码 | 五万条无起点的结束事件后再正常配对 |

每组结束后查看 `comparison.json`，再看组内 `author/` 和 `handover/` 的收据。作者未完成时该组没有接手成绩。两组都完成、复测、兼容旧调用、通过新增用例且负载输出正确时命令返回 0。

- `change` 记录增删行数、顶层函数与公开签名变化。签名新增可选参数时，结合旧用例判断兼容性。改动少也可能引入整表复制。
- `original_regression.profile.measurement` 用 Python 的 tracemalloc 记录函数调用期间的峰值分配，另记耗时和输出核对。输入准备、容器启动和进程总内存不计入该峰值。缺测或输出不符时检查同级的 `record`。
- 可选工具 Ruff 须在 PATH 上可用。缺少时报 `unavailable`。格式和静态检查只给建议，不自动改代码。即便行为用例都通过，仍要读交付说明与关键实现。

## 自选修订和跨题示范

选择已经完成的组生成独立副本。默认选 `coached`，可用 `--arm control` 选择对照组。导出与复验须指向同一批、同一组。

```sh
python -m lib.cli agent-refine --run .dataforge/page-trial --arm coached --out .dataforge/page-edit
```

本地目录只含任务与测量说明 `TASK.md`、模块文本、`answer.md` 和绑定原稿的 `binding.json`。不打包旧推理、隐藏测试、运行目录或请求凭据。用户原话和模型交付物仍可能包含敏感信息。仅在用户明确授权并检查内容后，才把这个副本交给所选编辑者（例如 Codex）。命令本身不会上传或调用编辑者。

只改模块的 `.py.txt` 和 `answer.md`，保存为 UTF-8。说明应区分实际运行过的检查与预期结果。用下面的命令独立验收。

```sh
python -m lib.cli agent-refine --run .dataforge/page-trial --candidate .dataforge/page-edit --out .dataforge/page-verified
```

验收重跑原需求、新需求和负载，保留父稿与修订稿。核对 `verification.json` 中的行为结果、峰值、接口和修改范围。绑定不符时找回正确的原批次和组，不要手改摘要。复验通过也保持 `adopted=false`。摘要用于发现文件错配，不证明文件来自可信方。

确认代码、解释和性能确有示范价值后，可以显式选用这次修订，给另一道题的示范组作者看修改前后。只选用自己审阅过的本地目录。

```sh
python -m lib.cli agent-maintain --task receipts --model LOCAL_MODEL_ID --approved-example .dataforge/page-verified --out .dataforge/receipt-trial
```

同题、验收未完成、内容与记录不符的示范会被拒绝。不会自动覆盖原稿、更新全局经验或把结果写进训练集。当前接手与修订仅支持表中的单模块练习。

## 读取收据

`requests/` 保存模型请求及响应，`trace.jsonl` 是独立任务轨迹，不含示范和隐藏验收。`report.json` 保存动作、源码、摘要、用量与结果。原生推理随原始记录保留。模型报告中的测试结果和工具输出均需独立看待。

- `checks_passed` 要求另起环境复跑公开、隐藏检查，核对退出状态、标准错误和完整测试计数。它只覆盖已有行为用例。
- `tested_final_revision` 表示模型对最终版本运行过成功的公开检查。后续改动不会沿用旧版成绩。
- `answered` 只表示有正式答复。三项齐全才返回 0，缺项返回 1。未启动、配置无效等故障按 CLI 错误处理。结果不会自动成为合格训练样本。
- `semantic_status` 仍为 `not_assessed`。人工核对解释、行为证据和修改范围后再决定是否入库。容器资源限制及行为检查不能证明任意程序的安全性或正确性。
