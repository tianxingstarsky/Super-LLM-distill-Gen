# 已记录 Agent 轨迹的流程与 CoT 优化

## 从试错记录派生可核验的文件练习

`lib.contexts.workflows.api.distill_verified_edits` 只操作内存中的文件文本。可处理有完整带行号首读、成功的唯一字面替换和完整末读的 OpenCode 轨迹。文件名只作为键使用。原工具、脚本、测试和写盘命令不会执行。行以 LF 拼接，不推断原始文件字节和末尾换行。

先用 `proposal = distill_verified_edits(unit)` 查看 `plan`。逐次核对原写入和中途读回，再从干净的首读计算独立修改块。后一次写入覆盖的编辑由 `revises` 指向。仅凭覆盖关系不能认定早稿有错。没有完整读回、写入并发顺序不明、目标不唯一或前后矛盾，整组不出样。其他工具保留在原始历史中，不能凭剪枝结果声称完成项目。

宿主用自己可信的行为核验器检查修改前后的特定行为。按验证范围另写练习题和结论，把“哪种情况会错、为什么、怎样避开”写成动作前的解释。例如，下划线使单词边界匹配漏掉带后缀的版本号，按题意应按子串判断。只有看到具体反例才把它当成失败经验。旧结论与旧工具输出都不挪用到新练习。

```python
from lib.contexts.workflows.api import distill_verified_edits

proposal = distill_verified_edits(unit)
if proposal["plan"]["status"] == "matched" and proposal.get("binding"):
    # The trusted host provides this verifier. Never load one from the input.
    evidence = verify_snapshot(proposal["plan"]["files"], proposal["binding"])
    row = distill_verified_edits(unit, lesson=evidence)
    if row["sample"] is not None:
        write_training_example(row["sample"])
```

`lesson` 应由宿主传入。必填 `scope="isolated_file_edits"`、与该次文件和操作相符的 `binding`、`verdict="verified"`、`task`、`prevention`、`answer` 和非空 `checks`。每项包含 `case`、`expected`、`observed`。未验证、任一检查不符或其他版本的凭据均不产生样本。摘要能防串稿，不能替代核验器的可信度或保证测试覆盖。仅导出派生的 `sample`。其中的 `reasoning_content` 是有证据的教学解释，`edit_snapshot` 返回本次内存操作的内容。既有任务原文、原工具收据及默认导出不变。

## 创作和验收分开学

在下方原有接口中，宿主可读取 `configs/visual-studies/studies.json`，按需要选择条目。作者入口 `recorded_agent_optimizer` 可额外传入 `studies=selected` 和 `study_directory=Path("configs/visual-studies")`。仅在绑定本地模型与当前画面的视觉交接时装配图文课。原有轨迹编辑器依旧只交付修改建议和局部推理编辑，不会替用户改写源作品。

验收入口 `guide_rendered_agent` 可传入相同的 `studies=selected` 和来自 [SVG 渲染工具](../../scripts/design/README.md)的 `inspection` 字典。指导员只读每题的 `criterion`。画面测量需同时匹配源码和图片摘要，修改后重新渲染。文字对比提示只用于排查局部风险，不担保主体正确或构图优秀。没有重新渲染、缺少侧视图或未操作交互的部分保留未验证。

## 先核对终端记录

在项目根目录执行下列命令。输入为每行一个标准会话对象的 JSONL，或者单个会话对象的 JSON 文件。命令不启动模型，不运行样本中的代码。省略 `--out` 时逐行写到标准输出，指定文件时只允许新建。

```sh
python -m lib.cli agent-trace --input conversations.jsonl --out audit.jsonl
```

| 观察 | 怎么用 |
| --- | --- |
| `indexed` / `no_cli` / `invalid` | 区分识别到终端、无适配的命令和无效记录。无效行带行号，程序处理完整批后返回 2。 |
| `action` / `observation` | 从 0 起的消息位置。并行返回按调用 ID 对齐。`log_lines` 从 1 起指向原日志。 |
| `zero_exit` / `nonzero_exit` | 外层命令的结构化退出状态。比如 `rg` 的 1 可能正是预期的未命中，管道退出 0 不能担保管道上游的测试通过。 |
| `tool_error` / `unknown` / `conflict` | 工具报错、缺少退出状态、回执不一致或无效。先检查原调用与输出，不能把日志文字当退出码。 |
| `same_request_after` | 本次操作前，同一用户轮次已有同工具同参数的返回。检查两次之间的改动、测试选择和执行数量。仅凭命令相同无法确定目录状态或测试范围。 |
| `has_final_response` | 最后的工具观察齐全也可能缺少最终交付。允许索引这种前缀，入库仍要求完整会话。 |
| `reasoning_findings` | 给出可能存在内部指令旁白的消息下标和解释行号，供回查。索引不复制解释原文，也不代表语义评审通过。 |

在 Agent 节点选择“流程与 CoT 优化”后，默认模板 1.5 随任务冻结终端示范。一般编辑最终轮。若保留原推理的任务中，较早轮次命中内部指令旁白检测，默认把这一次编辑用于首个命中轮，只给作者看当时已有的记录。显式指定轮次、补写模式和视觉委派保留各自目标。操作轮的选择不代表已经审过末答，其他命中不会自动重复调用。

作者只能用选中轮次的 `A`（答复）或 `R`（解释）行号提出问题，程序从原文还原引文。固定答复有错时保留待修。原命令、返回、时序和末答均不可修改。局部修改保持原稿可追溯，`eligible` 仅表示可作为候选。

## 代码轨迹与独立视觉指导

在自动工作流中选择 Agent 上下文，导入已有会话或标准的带工具记录 JSONL，在 Agent 节点选“流程与 CoT 优化”。不运行数据集里的代码。推理缺失的处理沿用输入节点选项。常规编辑示范从 1.4 起覆盖保留有效试错、区分代码与画面、局部去重以及发现交付矛盾。示范与协议随任务冻结，早期任务和自定义正文不追加新示范。

工作流按调用 ID 对齐工具和观察，支持并行调用乱序返回。OpenCode 的同路径 edit 与带行号的 read 可额外提供逐行相同的片段位置和末答中对应的行内代码。此证据仅描述本次历史记录。没有命中不表示写入失败，命中也不能代替测试、截图或来源真实性验证。提交工具以外的编辑说明单独保留在原始回执，不进入训练。正文不能代替唯一合法的工具提交，越界建议、过期补丁与不完整响应保留待处理。

已持有完成轨迹和渲染回执的本机宿主可显式调用以下 Python 入口。这里的 `unit` 是工作流中已规范化的会话，`runtime` 为现有 Agent 任务运行时。渲染任务需同时记录最终助手交付文本 UTF-8 字节摘要和 PNG 或 JPEG 文件摘要。使用原任务的同一版成品，不能拿旧图验收新稿。

```python
from lib.bootstrap.agent_optimization import guide_rendered_agent, recorded_agent_optimizer

advice = guide_rendered_agent(
    unit, local_url="http://127.0.0.1:8080", model=model_id,
    runtime_root=runtime_root, output=receipts_dir, directory=render_dir,
    image="render.png", artifact_sha256=inspection["sha256"],
    image_sha256=inspection["png_sha256"], kind="ui",
)
editor = recorded_agent_optimizer(runtime, render_directory=render_dir, image="render.png")
rows = editor.execute(unit, visual_advice=advice)
```

支持 `ui`、`graphic`、`3d`、`character`、`svg_motion` 和 `motion_3d`。本机视觉模型须通过 `/props` 声明看图能力。指导员看原任务的用户要求、所绑定的实际画面和可提取的 SVG 文字元素。修改后重新渲染并传入新摘要，相同输入复用原收据。图片由宿主显式提供，导入文件不能擅自访问本地路径、启用额外调用。声明的摘要只能绑定输入，不能独立证明图片由指定源码渲染而来。

单图不能确认交互、背面、拓扑或动画。指导员报告保留项、可定位缺陷与无法确认项。末轮作者使用同名本机视觉模型，接收建议和同一组图。缺陷留待处理，不自动改写已完成的作品。早期助手轮、新旧稿不匹配及被修改的报告不得使用。常规导入没有图片时不触发视觉指导，控制台尚无单独的渲染附件入口。

### 多视角、时间采样和局部图

把同一件作品的正面与斜视，或同一镜头的一组时刻放进一次请求。宿主将同一个 `frames` 传入 `guide_rendered_agent` 和 `recorded_agent_optimizer`。第一个元素要与单图入口的 `image` 和 `image_sha256` 一致。动画用递增的整数毫秒，首尾像素允许相同。建模用互不重复的 `view` 机位名替代 `time_ms`。局部图可选，每帧的 `detail` 只描述位置，不能把答案或返工结论写进去。

```python
import json
from pathlib import Path

lessons = Path("configs/visual-studies")
catalog = json.loads((lessons / "curriculum.json").read_bytes())
selected = [s for s in catalog if s["kind"] == "motion_3d"]
frames = [
    dict(image=name, image_sha256=digest, artifact_sha256=source_hash, time_ms=ms)
    for ms, name, digest in rendered_samples
]
frames[1]["detail"] = dict(image=detail_name, image_sha256=detail_hash,
                           artifact_sha256=source_hash, region="右侧连接件放大")
advice = guide_rendered_agent(
    unit, local_url=local_url, model=model, runtime_root=root, output=output,
    directory=render_dir, image=frames[0]["image"], image_sha256=frames[0]["image_sha256"],
    artifact_sha256=source_hash, kind="motion_3d", frames=frames, studies=selected,
)
editor = recorded_agent_optimizer(runtime, render_directory=render_dir,
    image=frames[0]["image"], frames=frames, study_directory=lessons, studies=selected)
candidate, receipt = editor.execute(unit, visual_advice=advice)
```

课例的 `followups` 依次展开成作者的问答。不换画面就不重复发图。可选 `source` 用 UTF-8 读取，去 BOM 并统一为 LF 后核对 `source_sha256`，只作为示范文本。验收者只接收 `criterion`，不会看到示范、答案或源码。评测时还要按作品族留出，尤其不能用同一套灯具的建模课测试灯具动画的独立迁移。

对比时先查相同机位的实际像素与局部变化。相机转动会改变脸的投影，活动件超出背板轮廓也不必然穿透。意见与图像或实测矛盾时保留争议，禁止直接把建议当成已验证的修正。收据记录帧序和每张图的摘要，不能证明自选局部来自指定像素区域。没有连续视频时保留对速度和接缝的疑问。

## 使用目的

这条路径编辑已有 Agent 轨迹，不要求本机具备原工具的执行环境。输入必须包含真实记录的用户、助手和工具消息；只有任务描述、尚无助手结果的输入不能伪装为完成轨迹。

新建工作流可显式选择 `agent_trajectory_optimization=True`，冻结 `agent_trajectory_optimization_version=1`。低层创建接口默认关闭，以保留旧调用；旧配方继续原本的工具重放路线。两种用途在 Agent 节点区分，不把旧重放检查当作新编辑路径的前提。

纯 Agent 优化的后续阶段显示“程序一致性核对”，只要求编辑作者模型，不要求单独的评审模型；不会执行的评审设置和绑定不进入新任务。旧重放、未标记配方及混合目标继续使用各自原有的评审合同。

默认每条轨迹最多请求一次编辑作者，处理最终助手的 CoT，并在同次提交中提供整段流程建议。请求使用该轮之前的完整真实历史，不逐个工具步骤请求编辑。其他助手轮推理保持原样。定点处理其他轮次时，只提供该轮当时可见的前缀。保留模式下，即使最终助手没有可编辑推理，编辑器仍可提出流程建议。只有选择补写后才允许为该轮生成解释。

缺失推理继续服从输入节点的选择：保留、补写或排除。只有用户选择补写时才能合成缺失解释，且明确标成补写，不冒充原模型的真实原生推理。已有 CoT 采用可追溯局部修改，原文和完整响应保留。

## 不重放工具的边界

程序保留最终答案、工具定义、调用名、参数、调用 ID、工具返回、消息顺序和其余非推理字段；这些字段不由编辑模型重新输出。提交中的局部修改应用后，再绑定原稿与派生稿摘要。只说“结果相同”的模型判断不能替代程序核对。

流程建议与实际已执行轨迹分开保存。新增工具、改参数、删步、重排及依赖不明的修改不能直接冒充已经执行的训练动作；需要进一步确认的建议单独标记。已记录工具结果也不能挪到更早的 CoT 中充当当时已知事实。

结果与证据链保留不证明源答案本身正确。源结果未知就继续未知；格式、编辑一致性、原工具执行证据和语义质量是不同状态。发现源答案问题时保存问题，不为了配合它硬编推理。

## Google 经验接线

复用已安装的 [Google ReasoningBank](https://github.com/google-research/reasoning-bank) 原版提炼、检索与既有个人版本库，不增加另一套 Agent 调度引擎。

经验作用于真正发出 CoT 编辑请求的作者 system。采用版本随任务冻结，实际检索文字随请求检查点保存；恢复不重新读取“最新采用版”，也不因保存候选经验就热改正在执行的任务。继续复用现有 `reasoning` 角色，避免破坏旧的六角色快照。

学习材料保留原始助手行动与其后真实发生的工具观察、后续用户反馈。初始任务和后来的工具结果分开，不把未来观察打包成原用户一开始就知道的信息。未确认的结果和模型评语保留各自证据等级；不会因为编辑完成就自动记为成功经验。

提炼与采用沿用现有显式操作，不为每条样本自动增加学习或评审调用，也不自动无限返工。原版接入与安装见 [Google 接入说明](google-reasoning-bank-integration.md)。

任务结果未知的新观察可以先免费预览，再由操作者明确标注原任务达成或未达成；也可以保持未知或取消。预览立即释放认领，学习时重新核对同一记录及摘要，避免关闭页面后留下无法领取的观察。人工判断进入本次学习回执，不改写原观察，也不冒充工具执行验证；有明确既有评审结果的记录仍沿用原一键入口。

## 维护入口

- `workflows/application/optimize_recorded_agent.py::OptimizeRecordedAgent`：一次有检查点的编辑、派生记录与观察归档。
- `workflows/domain/agent_trajectory_optimization.py`：源协议、可编辑字段、局部补丁和结果一致性合同。
- `workflows/infrastructure/agent_optimization_adapter.py`、`bootstrap/agent_optimization.py`：固定经验版本、原版检索、实际 system 和既有模型请求设施。
- `prompts/workflow_agent_trajectory_optimization.py`：本功能独立提示词；聚合注册表不持有第二份正文。
- `presentation/streamlit/workflow_agent_settings.py`：原 Agent 节点内的模式、模型与提示词入口，不新开页面。

## 官方样本

本次每家取 10 条，原始数据、许可证、固定版本、采样位置和 SHA256 保存在本机已忽略的 `.dataforge/agent-data-evolution-20261103/sources/`，不把这些运行数据提交到代码仓库。

| 来源 | 固定版本 | 实际材料 | 用途边界 |
| --- | --- | --- | --- |
| [NVIDIA Nemotron-SFT-Agentic-v4](https://huggingface.co/datasets/nvidia/Nemotron-SFT-Agentic-v4) | `a4593a26ea83a700035bbe0ec1edc9ef3810669d` | tool_calling 5 条、knowledge_agent 5 条；共 116 个工具调用及对应返回、74 个含推理的助手轮 | 已有轨迹的编辑素材；没有因下载或末尾有答复就补记质量通过 |
| [Xiaomi MiMo-V2.6-RL-oss](https://huggingface.co/datasets/XiaomiMiMo/MiMo-V2.6-RL-oss) | `e8e81e4945270b6212204bad99de1e598f7fb077` | code 子集前 10 条任务，含环境及测试元数据，没有助手、CoT 和执行观察 | 后续 Agent 任务素材，不能直接作为已执行轨迹优化 |

NVIDIA 使用 OpenMDW-1.1，并保留其 Persona CC-BY-4.0 归属说明；小米使用 Apache-2.0。原始字段未裁剪，没有执行数据里的命令、补丁或外部工具。

旧来源／重放入口的离线诊断单独保留：不支持本机工具、空 system 占位、长度限制等结果不能被写成这些公开数据的语义错误，也不作为新优化路径的合格率。

## 初次离线验证范围

NVIDIA 10 条原始轨迹通过新来源合同；不改稿提交保持全部消息和工具证据，越权改变最终答案及引用未来观察的提交均被拒绝。小米 10 条正确识别为任务输入。两家原始文件摘要保持不变。

相关工作流、界面、Google 经验与 DDD 回归已完成；旧调用的提示词兼容性失败已经修复并复核。实际桌面页面确认了 Agent 节点的模式和作者配置入口。初次验证未调用付费模型、未执行样本工具；后续真实模型运行见下节。浏览器完整导入至导出未完成，不能声称已经通过真实端到端验收。

## NVIDIA 10 条真实编辑实测

2026-11-03 使用 `deepseek-flash`（官方版本 DeepSeek-V4.1-Flash-1017），通过生产 `OptimizeRecordedAgent`、冻结经验适配器、检查点和共享模型传输执行，每条一个编辑请求。不执行原记录中的工具，不增加独立模型评审。

前 5 条编辑最终回答中的已有 CoT。后 5 条的最终回答没有 CoT，因此显式选择各自最后一个已有推理的助手轮；未补造缺失的原生推理，也未将后续工具结果提供给早先的助手轮。原有 74 个含推理助手轮全部保留。

| 实测项 | 结果 |
| --- | --- |
| 优化请求 | 10 次，每条一次 |
| 优化耗时合计 | 225.797 秒 |
| 原最终答案、工具记录及定义 | 10/10 保持一致 |
| 被程序接纳的局部编辑 | 9 条，不代表质量评审通过 |
| 原答案疑点 | 01、03、04、05；作者提出，未独立核实，仍待处理 |
| 未采用补丁 | 08：模型把原文双换行合并为空格，精确原文匹配拒绝；原稿和完整响应保留，没有模糊替换或购买重试 |
| 优化实际 tokens | 输入 198,538，输出 40,610；输入中缓存命中 11,520 |
| 优化费用折算 | ¥0.3496884 |

另外一次准备请求误用了开放需求规划入口，已停止；其输入 3,278、输出 384 tokens 单独归档并计入总计。因此本次实际模型调用合计 11 次。准备请求缺少缓存细分，按官方价格区间折算后，本次总费用约 ¥0.351290–0.354502；没有把未知缓存用量补成零。

费用依据各次实际返回用量与[官方人民币价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)计算。请求发生在该日北京时间空闲时段：每百万 tokens 缓存命中输入 ¥0.02、未命中输入 ¥1、输出 ¥4。此数值是计费折算，不是账户账单实扣凭证；部署配置里的旧美元估价未作为本次最终费用。

10 份实际 HTTP JSON 正文均核对过模型名、唯一编辑提交工具与完整因果前缀，不保存认证头。原始文件摘要未变。完整前后 CoT、问题和固定答案、未执行流程建议、编辑器自身原生推理、真实请求响应及逐条用量保存在已忽略的 `live10/` 运行材料中。

本次启用了冻结初始经验基线，但没有已采用的 `reasoning` 经验版本，检索回执为 `no_adopted_edition`。没有额外购买提炼，也没有证明 Google 经验进化带来质量提升。观察结果继续保留未知状态，不把一致性认证当成功学习标签。

## 不执行工具的开源路线

- [Google ReasoningBank 的记录提炼](https://github.com/google-research/reasoning-bank/blob/main/WebArena/induce_memory.py)读取已有轨迹和结果信号，再请求模型归纳经验，提炼阶段不执行环境工具。
- [Agent Workflow Memory 的离线归纳](https://github.com/zorazrw/agent-workflow-memory/blob/main/mind2web/offline_induction.py)从已有记录提取可复用工作流。它仍需模型推断，得到的是流程建议，不是新的已执行证据。

工具模拟是另一类材料，不能冒充原记录。尤其不能把缓存未命中后会回源真实服务的入口当成“绝不调用工具”。需要改变原工具参数、顺序或实际动作时，应另行选择模拟或重放验证；相同的最终文字不能单独证明新路径正确。

## 子智能体数据的当前支持范围

DSH 导入器可以导入一个完整的子会话，保存 `parent_session`、委派深度、继承前缀和消息来源等审计信息。子会话中已经记录的推理、调用和返回可以作为单会话处理。

当前不会自动加载或关联其他父子会话、兄弟智能体与并行分支。生产来源投影和优化器仍使用平面消息历史，没有将这些父子审计字段组成协作图；Agent 训练导出是 `messages` 与可选 `tools`，不包含结构化父子图。因此只能称为部分支持，不能声称已完整支持多 Agent 协作轨迹优化。父会话如果只有子智能体的总结，不能凭空还原子智能体的内部过程。

## 视觉返修的证据与试用

宿主用[测量工具](../../scripts/design/README.md)分别检查两份原稿，选择需要保持的部件和要修的关系。比如帆船的桅杆可以伸出帆面，但杆脚必须落在船身上。把杆脚所在横坐标代入甲板上沿求高度，结合叠放顺序和局部实图判断。记录交叠面积时，说明它是单独投影的相交像素，还是渲染后仍可见的像素。两种量不能混用。

在每个版本的隔离目录内保存 UTF-8 正文、真实请求收据、渲染图与测量文件。下面的宿主示例使用 SVG 的 `measure_svg.cjs` 输出。清单中的源文件和渲染摘要来自该次可信渲染，不从待处理的 Agent 会话取路径或摘要。

```python
import json
from pathlib import Path

from lib.bootstrap.agent_optimization import visual_revision_learning
from lib.contexts.workflows.infrastructure.visual_revision import capture_visual_render

def snapshot(folder, manifest, brief):
    readings = json.loads((folder / "pair.json").read_bytes())
    return capture_visual_render(
        folder, "design.svg", brief=brief, kind="graphic",
        artifact_sha256=manifest["artifact_sha256"],
        renderer_sha256=manifest["renderer_sha256"],
        author_receipt_sha256=manifest["author_receipt_sha256"],
        views=[dict(image="view/render.png", image_sha256=manifest["png_sha256"],
                    artifact_sha256=manifest["artifact_sha256"])],
        measurements=readings,
    )

def observe_pair(before, after, feedback, evidence, decision, model):
    learner = visual_revision_learning(
        Path("local-library"), Path.cwd(), "graphic", model=model,
        local_url="http://127.0.0.1:8080/v1", context_tokens=262144, max_tokens=250000,
    )
    observation = learner.observe(before, after, feedback=feedback,
                                  evidence=evidence, decision=decision)
    return learner, observation["id"]
```

- 给 `guide_rendered_agent` 传 `render_snapshot` 时，审查员收到当前稿的实测值、测量方法和对应图片。编辑器收到的 `visual_advice` 仍须与原始轨迹和图片对应。静态图用一张全图，三维用有名称的多视图，动画用按时间递增的帧。保持任务、渲染器、分辨率、相机、测量方法和指标定义一致。三维的 `measurements` 取自测量文件的同名字段，对比前需核对零件身份。
- `improved` 和 `regressed` 都可以提供经验。写明数值、保持项和剩余风险。不明确时传 `uncertain`。画面像素不变时也只存档。宿主负责确认真实部件对应和评价依据，文件摘要不能证明审美或因果。
- 已配置本机 Google ReasoningBank 后，显式调用 `edition = learner.propose(observation_id, parent_id=parent_id)` 进行提炼。首版父编号用 `None`。同一观察完成后重用已有结果。提炼可能返回 `no_update`，此时不选条目。核对 `edition["upstream_memory_items"]` 中的适用条件后，用 `learner.select(edition["id"], items=[1])` 选择从 1 编号的条目。
- 把选择结果交给 `recorded_agent_optimizer` 的 `visual_memory`，同时提供该稿图像、对应视觉意见及按需选择的[示范](../../configs/visual-studies/README.md)。经验只交给同一媒介的作者。它不会自动替换通用提示词，也不会改写旧轨迹。下一稿重新渲染和测量，形成新的观察。是否采用仍由宿主判断。
