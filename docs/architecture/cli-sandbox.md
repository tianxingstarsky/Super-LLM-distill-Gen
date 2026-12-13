# CLI 代码练习

已有记录交给 `agent-trace` 离线索引。要观察模型动手排错时，使用单独的 `agent-sandbox`。它只接收内置项目名。不能输入外部轨迹中的命令、仓库路径或任意脚本。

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

替换 `LOCAL_MODEL_ID` 为本机服务实际模型名。默认连接回环地址的 8080 端口，只支持兼容本地教学工具协议的服务。默认请求 262144 上下文和 250000 输出容量，按本机容量调整 `--context-tokens` 与 `--max-tokens`。默认最多十次调用，含交付。可用 `--max-calls` 调整，用 `--no-coaching` 关闭多轮示范。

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
