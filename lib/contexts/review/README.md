# 审核

处理 SFT、CPT、偏好对与 Agent 轨迹的人工审核，以及生成候选的自动评分、修复和复核。审核决定必须绑定候选身份及来源版本，修订发布保留证据，不能覆盖原始生成产物。

公开入口为 [api.py](api.py) 的人工审核应用、`ReviewCandidate`、`ReviewGeneratedCollections` 和 `ExecuteRepairBranch`。组合根位于 `lib/bootstrap/*_reviews.py`、`agent_review.py`、`automatic_review.py`。跨域配置校验从 [contracts.py](contracts.py) 导入。

`ControlTextSuggestionApplication` 另提供同次评审的控制文字匹配建议。建议与评分分开，
只在节点确认保存后采用；装配入口为 `lib/bootstrap/review_control_text.py`。

人工审核与自动评审共享候选身份原则，仍有各自用例。自动循环已经迁入 application；基础设施负责版本化模型协议、来源认证和落盘。旧 `workflow_review_repair.py` 是模块身份别名，不再拥有第二套实现。

### 图文问答评审

新任务启用自动双重核查时，普通图文 SFT 和多轮对话先独立读图，再用一次请求核对推导与逐轮正文。评审的 `checks` 给出各轮推导依据，`answer_check.checks` 单独引用正文编号、图中依据和跨轮依赖。程序分别验证两组证据，绑定当前原图、候选和回执。正文核查缺失时仍需单独读者核实，已有否决不能用格式重试覆盖。旧任务按原配方续跑，DPO 偏好比较和编辑器的评审协议保持独立。

本地 Strata 整段缓冲结构化输出时，联合评审改用实时文本流，收齐后仍按同一份结构校验。工作监看中的长段重复提示只描述最近 12,000 个推理字符中的采样结果，不会终止请求或更改裁决。评审调用次数包含读图和核查，实际返修次数见样本的 `review_repair.attempts`。

在图文工作流的评审节点开启「逐步引导与复核」后，选用本地 Strata Qwen4 做联合评审时可切换「重复惩罚」。新任务默认对最近 512 个 token 使用 1.05，关闭时使用 1.0。若发现连续引用编号或数值受到干扰，可关闭后做同稿对照。参数随任务保存，断点沿用原设置。此项不改变作者、独立读图、DPO 比较或远端模型的采样。

联合评审 v2 的每条正文核查只引用一个实际存在的 `quote` 编号。程序从原稿定位所属轮次，模型仍填写 `depends_on` 说明该判断沿用了哪轮前提。找不到编号、同时提交轮次、遗漏轮次或引用无效依赖都不能据此放行。v1 记录继续校验原来的轮次与引用是否一致。

参阅 [application](application/README.md)、[domain](domain/README.md)、[infrastructure](infrastructure/README.md)。验证应覆盖过期来源、重复提交、审核发布和多轮推理字段保留。
