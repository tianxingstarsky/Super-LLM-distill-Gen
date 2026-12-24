# 配置与模板

多轮示范的默认套件是 [normal-qwen4-35ba3b.yaml](normal-qwen4-35ba3b.yaml)。按[调校流程](../docs/context-tuning.md)复制、修改并校验整套配置。新建工作流会根据节点和目标选择对应练习。本地教师可用 `--task-profile "@math"` 等名称选取套件内的课例。下文的独立 JSON 入口仍可使用。

[qwen4-law.yaml](qwen4-law.yaml) 专用于法律文书阅读。它给出题、写稿、独立读卷、对照校订和多轮追问提供不同练习。[启用与复核方法](../docs/context-tuning.md#法律文书阅读)。

纯文字数学可选[中文开场](tutor-math.json)或[英文开场](tutor-math-en.json)。按题目与对话的主要语言选一套，让解题者从实际交流中学习表达方式。审查者单独核对题意、推导和结果。`teacher_context` 为 `conversation/1` 时，只用 `teacher` 作为解题开场，适用于工具列表为空的任务。首次可用内置对话，后续用 `--prefix` 加载同一配置下的真实已通过解答。切换语言时另建一组练习，已有批次仍使用原配置和课例。经验另行选用。

数学配置 1.12 让教师按提问者的困惑选择解法。首稿根据原题选取可迁移的思路，返修还会参考当次反馈。审查员看完整交付稿，核实影响事实的断言。合理省略、等价表达和反证都可能成立。

新批次可以直接使用内置经验。若换成自己的历史课例，尽量选择证明结构不同、能独立读懂的解答。相同的标题、验算段和对勾容易被后续回答模仿。已有前缀绑定原配置，升级时保留旧批次，把新版课例写入新文件。

- `context_policy.mode` 选择 `adaptive/1` 后，`example_groups` 限制内置例题的组数。默认最多两组，同题正反例一起选取。没有相关题就留空。设为 0 可关闭内置示范，显式加载的历史和本题对话不受影响。省略整个策略时保留旧配置的示范顺序和数量。
- `context_policy.example_intro` 将作者示范单列在开场中。数学配置的每个 `revision.examples` 条目都有 `takeaway`，只向教师提供适用思路。编辑时把题号、具体数值和旧结论留在原例中，避免把练习误作用户的上一个问题。自定义配置省略某条经验时，该条仍按原例展示，首稿只看到问题和成品。只在可信的配置中填写这些内容。
- `result_binding` 设为 `declared/1` 时，数值题可按用户要求用明确的末行答案代替方框。训练准入仍需要独立参考值。没有唯一数值的解释题和反例题可供阅读，单独走相应任务的验收。

- `solution_check` 为 `literal-math/2` 时，程序仅复算能明确解释的公开算式及表格合计。发现矛盾就把原式与两边的值交给同一次审查。对于引述旧错误的回答，还要核对前稿及纠正依据。符号推导、取值范围和附加验证是否用了原条件，仍由审查员判断。
- `review_index` 可选择附上带行号的强调段落。数学配置默认只交付一次完整原稿。单稿可直接给出有依据的决定，多稿须指明候选。缺少必要条件的数值题可用 `HOLD_SOURCE` 标为 `incomplete_source`。若题目本来就问是否可能，完整的无解证明可以放行。
- `source_review` 选用 `question/2` 时，若评语照搬了历史示范的完整题干且本题和候选稿中都没有它，标记 `invalid_review`，原因记录为 `different_exercise`。保留原稿，单独核查评语归属。它只能识别原文串题，不能保证识别所有改写。
- `review_passed` 只说明正式解答通过审查。构建数值题训练集时另用[训练样本投影](../lib/contexts/workflows/README.md#数值题入库)核对收据、独立参考值和监督范围。原生推理中的试探保留，审查员没有逐句证明这些推理。

从仓库根目录在两个不同题目的 JSONL 文件上试用，每行包含 `case_id` 和 `question`。把模型名替换为本机接口提供的名称。

```sh
python -m lib.tutor_dialogue --input practice.jsonl --output practice-run --model LOCAL_MODEL --task-profile configs/tutor-math.json --teacher-drafts 1 --agent-environment text --next-prefix practice-lessons.json
python -m lib.tutor_dialogue --input next.jsonl --output next-run --model LOCAL_MODEL --task-profile configs/tutor-math.json --teacher-drafts 1 --agent-environment text --prefix practice-lessons.json
```

检查第一份记录的 `01-teacher.json` 可见实际发出的上下文。通过审查的解答可进入后续课例。需要示范纠错时，用 `lib.tutor_lessons` 的 `--select` 与 `--reviews` 选择已核对的记录，审查历史只给审查员。课例与权重训练数据分别管理。

如果解题者在推理中照读了开场，下一题可以接着这段交流自然提问。单教师模式下，调用方先按任务要求核对答案，再准备下一题的上下文。

```python
from pathlib import Path
from lib.bootstrap.tutor_dialogue import prepare_tutor_continuation

follow_up = Path("next-exercise.json")
plan = prepare_tutor_continuation("practice-run", follow_up, case_id="exercise-1")
prefix = follow_up if plan["next_prefix_sha256"] else None
```

把 `exercise-1` 换成已审核题目的编号。每次使用独立的输出路径。有新上下文时，下一次 `tutor_dialogue` 用它作 `prefix`，只传新题。没有新上下文时沿用原来的课例。该操作只回放已有收据，不调用模型。它按实际指令中的完整长分句识别原文复述，排除题目本身的要求，无法可靠识别所有意译。一般的措辞斟酌、检查和反思照常保留。只有推理复述且正式解答未检出复述时才追加一组问答。新课例不带旧推理或评语，原始记录保持完整。能用于下一题的解答仍需单独判断是否适合入训。

要对原题做第二次局部整理，可以从同一份收据生成只读预览。

```python
from lib.bootstrap.tutor_dialogue import preview_tutor_reasoning_edit

copy = preview_tutor_reasoning_edit("practice-run", case_id="exercise-1")
if copy["status"] == "preview":
    print(copy["patch"]["edits"])
    print(copy["derived_reasoning"])
```

预览只省去能与开场逐字对应、明确引述指令的独立语句。原稿、题目与正式回答保持原样。遇到公式夹杂、定位不唯一或复述残留时会保留原稿。`check_final_answer` 表示应先核对正式答案。局部检查只能发现部分错误。采用前仍需确认新稿连贯、关键论证完整、已知疑点得到处理。预览不触发训练或模型调用。

[视觉指导课例](visual-studies/README.md)提供可编辑 SVG、实渲图、构图讲解和独立的观察要点。可按任务选用。

同一份问题在有工具和纯文字环境中作答，使用 [tutor-adaptive.json](tutor-adaptive.json)。[运行方式及逐题权限](../lib/contexts/workflows/README.md#同题适配不同的-agent-环境)。

本地教学可选 `tutor-code.json`、`tutor-design.json`、`tutor-olympiad.json`。几何题可先用 `tutor-geometry-draw.json` 画分层草图，再用 `tutor-geometry-proof.json` 证明。见[图题、代码、设计与验收](../lib/contexts/workflows/README.md#看图验收和返工)。

需要[同一道题再写一版](../lib/contexts/workflows/README.md#同一道题再写一版)时，用 `python -m lib.tutor_geometry` 选择已通过的首解。它沿用原教师，用 `tutor-geometry-draw.json` 配合 `tutor-geometry-illustrated.json` 作图并讲解，或用 `tutor-geometry-chat.json` 写无需辅助图的聊天解答。普通任务不会额外作图。

`tutor-notice.json` 是本地多轮教学的通知整理示例。复制后可以独立设置起草、交付、审查、示范和工具权限。见[切换任务类型](../lib/contexts/workflows/README.md#切换任务类型)。

保存模型连接模板、生成偏好、训练风格和命令管线配置。`recipes/` 为配方模板，`pipelines/` 为 CLI 管线定义。

本地密钥配置与公共模板必须区分；不要把 `backends.local.yaml` 等本地秘密加入版本控制。修改默认值不能重写已创建任务的配方快照。

字段含义与校验属于领域规则，读取和保存属于适配器。新字段需要明确默认值、历史配置兼容和用户在哪个节点操作。

`guided-tutor-scope.example.jsonl` 是可直接交给 `lib.guided_answers --input` 的两道公开对照题。题设相同，分别询问已测子集及整个库存，金标和演算只供私下核验。教师经验对照与封存题的运行方法见[功能说明](../docs/architecture/agent-features.md#教师经验的同题对照)。

### 已核验算术步骤

本机师生推理服务就绪后，可用下面的命令运行丝带题。学生首答通过时会直接收为独立样本。

```powershell
python -m lib.guided_answers --protocol-version 4.10.0 --input configs/guided-calculation-plan.example.jsonl --verified-step-receipts configs/guided-calculation-plan.receipts.json --output .dataforge/ribbon-tutoring --student-url $env:STUDENT_URL --student-model $env:STUDENT_MODEL --coach-url $env:COACH_URL --coach-model $env:COACH_MODEL
```

这份公开示例的签发依据可以独立复算。将原有丝带按米编号为 1 到 18，剪下的三条分别覆盖 1–2、3–4、5–6，共 6 米，剩余 7–18，共 12 米。因此源算式中的减数表示全部已剪长度，两个数量的单位均为米。登记的收据绑定这道题、来源、标准解及两步的含义和依赖。自行引入新数据时，核验者需先检查题义、对象、单位、前置条件、是否泄漏后续结论及完整答案，再用 `calculation_plan_digest(source, steps)` 计算摘要并交给操作者加入信任清单。

步骤按依赖顺序排列。`question_span` 是原题中的依据，`equation_span` 是来源解中一条完整 `<<算式=数值>>` 注解的内部字符区间，均从零开始、右端不含。`inputs` 按算式叶子顺序绑定原题数值的位置、引用的上游 `step_id`，或明确的常量 `days_per_week`、`items_per_dozen`。例如原题的 “one-quarter” 可直接绑定四分之一，显式加 `"interpretation":"denominator"` 则取分母 4。每步还要标注所求数量 `quantity` 和单位 `unit`。最后一步代表题目所求，所有已登记步骤都必须参与它。发布时学生可看到本步算式、量、单位及题面的逐字依据，预期结果和后续步骤留在核验侧。

当前支持精确数值的四则运算及其括号组合。中文题面可定位阿拉伯数字，额外支持的文字数词限于一组英文常用数词与分数。题义所需的单位换算和量的对应关系要由核验者明确表示。涉及不等式、近似估计或开放证明的题继续使用常规披露流程。

### 从原文引文批量准备计划

已有求解器可以调用 `lib.contexts.workflows.api.prepare_calculation_plan_candidate(source, annotations)`，或按[带引文的示例](guided-calculation-author.example.jsonl)逐行导出。保留来源的原题、独立数值键与标准解文字；对 GSM8K 一类来源，`source_reasoning` 应保留原解的 `<<…>>`。求解器提供每一步的量、单位、题面引文与运算数来源。字段 `question_quote` 接受逐字短句，或 `{"text":"50","within":"each have 50 stamps"}` 这样的局部定位。上游引用前面成果用 `{"step_id":"cut"}`。步骤与标注一一对应时按原顺序取式；要使用特定注解可显式给 `equation`，其内容必须对应原文中的完整算式。

```powershell
python -m lib.guided_plan_candidates --input configs/guided-calculation-author.example.jsonl --output .dataforge/ribbon-candidates
```

输出新目录中的 `candidates.jsonl` 可交给来源核验方逐题签发。`unresolved.jsonl` 按输入行号、题号记录缺失、重名、歧义或验算失败。只要有未解决的记录，命令返回 1；同批其他已成功定位的候选会保存。候选准备不会创建信任清单。运行披露时仍须通过 `--verified-step-receipts` 提供与候选逐题对应的独立签发结果。
