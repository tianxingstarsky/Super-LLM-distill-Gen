# 数据集用例

`training_delivery.convert_training_rows` 从注册表选择平台转换器，逐条应用系统消息与推理选项，记录不兼容的源行，并通过注入的索引合并不同训练目标产生的完全相同行。调用方负责写入、完整性校验与发布。

`visual_latex.py` 的 `visual_latex_examples` 逐条核验转录记录，使用注入的裁图存储函数，分离模型输入与审计字段。[输入和发布格式](../README.md#学术裁图转-latex)

`service.py` 面向页面提供预览、分布统计、文件和发布操作；`ports.py` 是它消费的存储端口；`trainer_export.py` 协调训练格式转换。

调用 `DatasetApplication.export_without_grade_b(run_id)` 可按需导出训练 ZIP。每个目标按最终
`eligible` 记录的 `review_repair.grade` 排除 B，保留未评级记录。返回本机路径、大小、摘要和各目标的
`counts`、`excluded_counts`，同一候选的 SFT 和 CoT 各计入对应目标。小包可用
`download_without_grade_b(run_id, receipt["sha256"])` 下载。完整包仍用 `bundle(run_id)`。

`training_views.py` 复用原生、TRL 和成对回答的投影合同，将各文件的实际训练行与审核记录逐一对应。
成对版只对照接受指导评审的子集。验证见 `tests/test_filtered_training_archive.py`。

用例不启动生成，不直接打开 ZIP、SQLite 或模型服务。跨域读取业务含义通过公开合同，具体版本和文件的读取通过注入端口。

`tutor_release.py` 的 `release_examples` 逐条对照教学交付和独立验收记录。默认每道题只能发布一次。工作流明确提供 `geometry_pair` 和 `geometry_variant` 时，同一配对的原题、题号、题图和分区必须一致，图文版与文字版各可发布一次，也可分别暂缓。两版都保留原题及原题图，在提问末尾追加相应的作答要求。文字版无需额外作图，原题本身有图片时仍是读图任务。验证见 `tests/test_tutor_dialogue.py`。

`asset_catalog.py` / `asset_catalog_ports.py` 提供资料与交付目录和高级运行记录目录。默认目录在存储遍历前排除中间记录，仍保留数量上限、文件版本核验及直接下载限制。旧模块只转发，历史文件与任务格式不变。组合根为 `bootstrap/asset_catalog.py`；回归见 `test_asset_catalog.py`。

预览数量限制在用例入口落实，适配器仍需核验源版本。增加导出类型时先修改领域格式规则，再接转换与发布，不能仅增加一个下载按钮。

`training_loader.py` 的 `iter_training_examples` 惰性消费单份规范记录，经现有
`to_trl_sft` 每条校验和规范化一次，再为每个助手轮生成独立监督视图，保留目标轮的
`thinking` 推理。显式非 eligible 记录拒绝加载；没有训练控制时仅允许调用方明确
指定 `default_effort` 形成只读视图，不猜测教师 effort 或旧解释深度的对应关系。
`TrainingTurnEncoder` 接收截至目标轮的消息深拷贝、已验证的 effort 和完整工具定义；
具体模型编码由注入实现负责，不支持的工具必须明确拒绝。来源记录与消息索引仅放在
返回例的 metadata，不进入模型输入。用例不写数据集、不改变现有 TRL 导出或任务缓存。
显式传入 `length_bands` 时逐轮按最终推理字数选档，直答向编码器传 `None`，原档位保留在 `recorded_effort`。参见[训练控制](../../../../docs/training-reasoning-control.md)。
验证覆盖惰性消费、每个助手轮的推理监督、输入不变、控制缺失与冲突，以及 DDD 边界。

成对标记由普通导出采用；训练加载器仅复用 TRL 的字段规范化，不预先标记，让编码器的显式
关闭或目标替换设置仍能生效。每个目标助手轮优先传递消息自身的冻结控制文字配置，缺省才
取记录配置，防止多个节点的规则混用；已有的源记录和全部推理不改写。
