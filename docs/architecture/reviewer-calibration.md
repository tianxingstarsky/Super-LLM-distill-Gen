# 数学评审的多轮校准与同题对照

这里的学习发生在推理上下文中。模型权重保持不变。适用于本地单作者、编号推导、纯文字数学评审。教师返修与作者侧经验沿用[原路径](../../lib/contexts/workflows/README.md#证据核查与返修验收)。

## 从实际分歧学习

先按原题重新核查分歧。保留最早有问题的原句、可复算的证据和证据的适用范围。仅凭分数差不能确认哪方出错。把已核查的情况写进本地 `findings.json`。外层每组是一次对话，一组内允许对比多个例子。

```json
[
  [{"case_id":"CASE_A","kind":"miss","evidence":"给出题目允许且违反原断言的取值，并注明最早出现该断言的位置。"}],
  [{"case_id":"CASE_B","kind":"disputed","evidence":"记录两种读法及各自的依据，说明哪些前提无法从原稿得到。"}]
]
```

示例中的说明要换成实际证据。漏检选 `miss`，误判选 `false_alarm`，位置缺失或错误选 `location`，证据或判定口径有争议选 `disputed`。即使首错位置正确，评语自身也会引入新的错误。此时选 `review_error`，说明哪段指控成立、哪段补充推断不成立，模型会针对评语复盘。

每个题号必须唯一对应已完成的盲测收据。如果该批次已经用过笔记，必须用 `--parent` 指向当时的版本。下方使用占位符 `MODEL_ID`、`LOCAL_URL`、`SPLIT_DIR` 和 `NOTE_FILE`，分别表示同一模型、本地服务、ProcessBench 四份源文件所在目录和显式选中的笔记文件。

```sh
python -m lib.tutor_calibration coach --run .dataforge/previous --rounds findings.json --model MODEL_ID --local-url LOCAL_URL --output .dataforge/study
```

可重复提供 `--run`。程序逐题回放核验原稿与评语，把每轮的正式回复作为下一轮的上下文，最后另做一次归纳。原始请求、原生推理、原文和父收据单独保留。三组分歧需要四次模型请求。中断后用相同配置和目录继续，已确认的请求直接复用。出错未确认的请求不会自动重发。

打开命令返回的摘要文件，检查 `note`。若有题面、答案、题号、预设裁决、无依据的经验或强制套路，先保留版本，不用于新题。可把具体问题写进 `mentor.txt`，单独修订一次。

```sh
python -m lib.tutor_calibration refine --parent NOTE_FILE --feedback mentor.txt --model MODEL_ID --local-url LOCAL_URL --output .dataforge/reconsider
```

修订只带旧笔记与本次反馈。之后遇到新证据，使用 `coach --parent NOTE_FILE` 在新目录开下一组，避免整个历史反复进入新请求。选择何时压缩由调用方决定。笔记文件名绑定内容摘要，保留同目录的对话记录。每次创建新批次前检查笔记及其直接来源，使用时将笔记冻结在任务清单中。旧批次不会跟随候选更新。提示词由 `review-calibration/1` 和 `numbered-reading/1` 分开持有。

## 在没见过的题上验证

```sh
python -m lib.tutor_calibration sample --source SPLIT_DIR --seed 20261219 --per-group 2 --exclude .dataforge/past/blind.jsonl --output .dataforge/holdout
python -m lib.tutor_dialogue --model MODEL_ID --local-url LOCAL_URL --task-profile configs/tutor-math-en.json --evidence-review --focused-steps --input .dataforge/holdout/blind.jsonl --output .dataforge/control
python -m lib.tutor_dialogue --model MODEL_ID --local-url LOCAL_URL --task-profile configs/tutor-math-en.json --evidence-review --review-memory NOTE_FILE --input .dataforge/holdout/blind.jsonl --output .dataforge/trial
python -m lib.tutor_calibration benchmark --control .dataforge/control --run .dataforge/trial --labels .dataforge/holdout/labels.json --output .dataforge/paired.json
```

- 重复传入 `--exclude` 排除其他历史输入。按题号与去空白、Unicode 规范化、忽略大小写的题面查重。题数不够时报错。该检查不能排除语义改写或模型预训练见过的题。
- 两组使用同一套独立阅读任务，避免编辑示例把模型引向返工。试验组额外收到一组历史问答，内容为归纳请求和选中的笔记。证据、原文、标签和前一题的预测均不作为下一题的示例。历史题面再次命中笔记来源时拒绝派发。补核仍共用每题两次的上限。
- 审查退出码 2 可能表示正确指出错稿。确认所有题目已有收据再评分。计分前核验两组的输入和配置是否一致，除开始时间和笔记外，清单不允许有差异。输出列出 `gained`、`lost`、`net_exact`、`correct_kept_delta` 和逐题变化。位置错、漏报、未决均不算命中。原标签争议在旁注解释，不修改分母。
- 如果笔记不能提升同题表现，可保留为待验证候选，下一批只用 `--focused-steps`。没有按时间自动上线的最新笔记。调教、实测与实际采用是三个独立事件。

## 单题持续评审

编号稿可选 `--review-session`。这个开关包含 `--evidence-review` 和 `--focused-steps`，单独给审查员提供只读的核查工具。作者的工具配置保持不变。上文的取样、评分命令仍可使用，两组启动命令一起换成下方写法。两个输出目录都应为这次试验新建。

```sh
python -m lib.tutor_dialogue --task-profile configs/tutor-math-en.json --review-session --input .dataforge/holdout/blind.jsonl --output .dataforge/session-control --model MODEL_ID --local-url LOCAL_URL
python -m lib.tutor_dialogue --task-profile configs/tutor-math-en.json --review-session --review-memory NOTE_FILE --input .dataforge/holdout/blind.jsonl --output .dataforge/session-trial --model MODEL_ID --local-url LOCAL_URL
```

主审可以直接裁决。需要新证据时，`calculate` 在本地复算表达式，`probe_step` 在单独的模型上下文复读指定段及其前文。复读者只收到题面、编号前缀与主审写出的疑问，看不到后文、标签、先前对话或经验笔记。疑问可能带有主审的倾向，复读结果也可能算错。两者都只作证据返回原会话，主审决定是否追问。此模式不允许改稿，也不同时开启固定的 `--verify-prefix`。

- `--max-calls` 每题默认 5，可设 2 到 10。主审、独立读者、续审和既有冲突补核共享总次数。请求复读时要为主审留一次回复。纯计算不消耗模型调用，读取计算结果后续答会消耗一次。
- 同题相同参数复用回执。一轮全是重复请求时收起工具，让主审报告判断。若证据冲突仍未解决，保留未决。判断错稿时以 `review_rejected` 结束，不占用剩余次数重写原稿。
- 原始请求与回复逐次保存。会话发生两轮或更多工具调用且累计推理达到 48,000 字符时，下一请求只回带最近一次工具调用的推理。题面、原稿、公开交流、工具结果与本地原始记录全部保留。该阈值按字符计，不保证任意输入都能放进模型窗口。
- 中断后给出原目录、输入与模型配置继续。已确认的收据重建同一题的工作状态。新题另开干净会话。要排查重复请求、超限与未决，看单题收据和 `outcome.json` 的 `observations`、`reviews`。不要将含原文的本地目录一并上传。
- 复用 [Codex CLI 的任务循环思路](https://github.com/openai/codex/blob/main/codex-rs/core/src/session/turn.rs)及[跨会话记忆整理方式](https://github.com/openai/codex/blob/main/codex-rs/memories/README.md)。本地实现仍由现有入口调度，无需安装其他客户端。

## 评语自身有没有引入错误

首错定位和评语中的新增断言分开计分。同一份评语可能定位正确，却给出错误的替代修法。以下两步只回放收据，无需启动模型。第一次导出的表不带公开标签，仍可看到两组身份和评语原文。

```sh
python -m lib.tutor_calibration feedback --control .dataforge/control --run .dataforge/trial --output .dataforge/comments.json
python -m lib.tutor_calibration feedback --control .dataforge/control --run .dataforge/trial --assessments .dataforge/checked.json --output .dataforge/feedback-scores.json
```

将表复制为 `checked.json`，只填每题 `control` 和 `trial` 下的 `assessment`。未读保留 `null`。已查且未发现问题时写出复算依据并使用空的 `findings`。例如，原题问 4 是否为素数，评语解释时又把 2 判作合数，可以这样记。

```json
{
  "check": "4 = 2 × 2，评语对 4 的判断成立。",
  "findings": [{
    "quote": "Two is composite.",
    "kind": "logic",
    "impact": "material",
    "evidence": "2 恰有 1、2 两个正因子。若把这句写入修订稿，会错误排除唯一的偶素数。"
  }]
}
```

- 将可单独核对的断言定位到原文。按 `calculation` 计算、`logic` 推断、`conditions` 条件、`attribution` 归属、`counterexample` 反例分类。同一根因在一份评语中重复出现只记一次。引用原稿错误加以反驳不计入。
- `material` 会误导修订，`minor` 是可证伪的局部错误，两者计入错误数。有不同合理解释或证据不足用 `disputed` 单列。单纯不同意公开标签或个别语气差异不作为错误。
- `errors` 统计断言，`affected` 列出至少一个确认错误的题号。`cleared`、`introduced`、`persistent` 仅在两边已核查的题上比较有无确认错误。两边都有问题时，具体错误可能不同。程序核对原文、证据字段和收据，语义判断仍由核查者负责。
- 同一题有了新证据，可以保留旧表、另存新版再评分。每侧的 `coaching_candidates` 仅汇集已确认的原句与证据，可按同类失误跨题分组，按上文的轮次数组交给 `coach`。选用对应的原批次和父笔记，勿将两组的同一题重复喂入。评分不会自动调用模型、启用笔记或改变旧任务。

## 从同题评语积累下一版经验

原任务继续生成 `tutor-feedback/1` 表的 `comment`。新会话使用 `tutor-feedback/2`，每侧 `turns` 按调用顺序保存 `call`、`role` 和 `text`。用原批次重新导出对应版本即可，无需转换或重写旧表。若同一句出现在多次回复，在该条 `finding` 中填入整数 `call` 指明来源。归属不唯一时程序要求核对，不能将读者的假设自动算到主审头上。新表的 `by_role` 单列主审、前文复读和冲突补核的确认错误数。

会话模式的核查表包含主审、独立读者与冲突补核的公开文字，按调用顺序排列。逐句确认有问题的原话和依据后，可以直接交给下方命令。此前若用过 `NOTE_FILE`，这里选择同一个文件作为父版本。

```sh
python -m lib.tutor_calibration coach --control .dataforge/session-control --run .dataforge/session-trial --assessments .dataforge/checked.json --parent NOTE_FILE --output .dataforge/next-study --model MODEL_ID --local-url LOCAL_URL
```

命令重新认证两组任务、评语、收据和原句。两侧都有问题时，对应的评语和核查证据分别保留，合并为一道练习。未核查和有争议的断言不能单独触发调教。若某条评语还含有争议句，整份评语作为待核原文保留，只有确认项进入导师的证据。没有确认错误时不请求模型。当前一组对照会合并成一次复盘、一次提炼。整批题面加入排除集，下一批用 `--review-memory` 明确选择候选文件，复测前不自动推广。

借鉴 [Codex 的上下文压缩](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs)对摘要与会话历史的区分。本地调用保留原始收据，沿用本地模型和槽位调度，不要求额外的云端会话。评分遵循 [ProcessBench 首错题意](https://github.com/QwenLM/ProcessBench/blob/main/code/templates/critique_template.txt)，小样本精确一致数不能等同于全榜分数。
