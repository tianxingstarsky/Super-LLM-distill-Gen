# CLI 代码练习

已有记录交给 `agent-trace` 离线索引。要观察模型动手排错时，使用单独的 `agent-sandbox`。它只接收内置项目名。不能输入外部轨迹中的命令、仓库路径或任意脚本。

## 核对运行环境

在项目根目录运行。没有 `--model` 时只做确定性验收，不请求模型。每次 `--out` 须指向新目录。

```sh
docker pull docker.io/library/python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
python -m lib.cli agent-sandbox --backend linux --task pagination --out .dataforge/check-page
```

| 后端 | 运行位置 | 容许的操作 |
| --- | --- | --- |
| linux | Docker 上的固定 Python 镜像 | 可选模型编写单个模块。容器无宿主目录挂载，禁用外部网络，根文件系统只读，以非 root 身份运行，有临时空间和资源上限。 |
| macos | macOS 的 zsh 和 sandbox-exec | 固定操作。每次开题探测目录外读写和本机网络绑定是否被拒。工具缺失或探测失败时停止。 |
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

## 读取收据

`requests/` 保存模型请求及响应，`trace.jsonl` 是独立任务轨迹，不含示范和隐藏验收。`report.json` 保存动作、源码、摘要、用量与结果。原生推理随原始记录保留。模型报告中的测试结果和工具输出均需独立看待。

- `checks_passed` 要求另起环境复跑公开、隐藏检查，核对退出状态、标准错误和完整测试计数。它只覆盖已有行为用例。
- `tested_final_revision` 表示模型对最终版本运行过成功的公开检查。后续改动不会沿用旧版成绩。
- `answered` 只表示有正式答复。三项齐全才返回 0，缺项返回 1。未启动、配置无效等故障按 CLI 错误处理。结果不会自动成为合格训练样本。
- `semantic_status` 仍为 `not_assessed`。人工核对解释、行为证据和修改范围后再决定是否入库。容器资源限制及行为检查不能证明任意程序的安全性或正确性。
