# 数据集

从双稿核对结果打包时使用 `build --assessments`，训练记录只投影对应收据中的实际图像与终稿。详见[论文识别与发布](../../../docs/academic-transcription.md)。

## 学术裁图转 LaTeX

用主环境中的 Pillow、NumPy 和 pypdfium2 打包经过核对的 PDF 局部图。下面的路径都是示例。

```powershell
python -m lib.visual_latex build --input papers/regions.jsonl --output releases/academic-v1
python -m lib.visual_latex check --release releases/academic-v1
```

`regions.jsonl` 采用 UTF-8，每行一个对象。下面一行只展示格式，实际构建至少需要两篇论文，分别用于训练和验证。

```json
{"id":"a-01","paper_id":"a","title":"Example A","url":"https://example.org/paper-a.pdf","license":"CC BY 4.0","pdf":"a.pdf","image":"crops/a-01.png","page":1,"bbox":[80,120,250,162],"kind":"equation","latex":"\\[x^2+y^2=z^2\\tag{1}\\]","verified":true,"split":"train"}
```

- `pdf` 与 `image` 指向清单所在目录内的文件，支持单帧 PNG 或 JPEG。页码从 1 开始，`bbox` 为 PDF 左上角起算的点坐标 `[x0, y0, x1, y1]`。裁图按等比例缩放，宽高允许 2 像素舍入误差。
- `kind` 取 `equation`、`table` 或 `paragraph`。公式使用 `\[...\]` 及可见编号，表格保留 `tabular`，原文段落使用行内数学。保留能独立核实的可见片段，不补写不可见的前后文。
- 每条记录必须由核验者对照原图与参考正文后明确标注 `verified: true`，并记录真实来源与许可。导入会核对字段、页码、坐标、图片和 LaTeX 结构。核验结论来自输入，程序无法仅靠格式确认抄录准确性和授权范围。
- `build` 在打包前检查原图的主要字高、对比度和边缘强度。即使已标为核验通过，估计字高不足 10 像素、文字过少或无法可靠测量、模糊或对比度过低时也会指出问题并停止发布。可从原 PDF 重新渲染或缩小裁切范围，重新核验图片与正文。不带 `--model` 的 `check` 只检查发布版本与证据一致性，处理器对细节的影响需通过[图文预检](../training/README.md#学术裁图转录训练)查看。
- `split` 取 `train` 或 `validation`。同一论文只能属于一组，论文标识、归一化标题、URL 和 PDF 摘要须一致。重复的裁图像素、区域或样本 ID 会中止发布。已有版本不覆盖。

如果同目录有 `verification.json`，其 `source_hashes` 必须给出区域清单、`papers.jsonl`、`images.jsonl` 三份文件的 SHA-256。论文表以 `paper_id` 关联，需提供相同的 `pdf`、`title`、`url`、`license`、`split` 及 PDF 的 `sha256`。裁图表按 `id` 关联，包含 `image`、`page`、`bbox` 和原图 `sha256`。有署名和渲染参数时，审计记录还保留作者、期刊、年份、出处链接、许可链接、变更说明、渲染器和 DPI。没有这份核验清单时，打包以当前输入作为版本基线。

输出格式为 `visual-latex/1`。两份分区 JSONL 只包含 `messages` 和指向 `images/` 的单元素 `images`。用户请求与图片共同输入，助手给出 LaTeX 正文。来源、页码、坐标、参考文本、文件和像素摘要放入 `audit.jsonl`，各分区统计与三份 JSONL 摘要放入 `manifest.json`。原 PDF 留在来源目录。独立搬移整个发布目录后可重新检查并进行[本地模型预检与训练](../training/README.md#学术裁图转录训练)。

组合根为 [visual_latex.py](../../bootstrap/visual_latex.py)，核验与防串组回归见 [test_visual_latex.py](../../../tests/test_visual_latex.py)。

## 数据集应用入口

[通用训练母包与跨平台转换](../../../docs/portable-training.md) 由 `DatasetApplication.prepare_training_package` 统一提供。`TRAINING_PLATFORMS` 列出可用的目标。新训练平台可独立读取 `open_training_bundle`，无需接触生成器或运行目录。

负责训练记录投影、版本预览、分布统计、完整性核验、格式转换和交付。生成过程的临时输出不等同于已经发布的数据集。

入口是 [api.py](api.py) 的 `DatasetApplication` 与 `AssetCatalogApplication`；纯投影、资产和交付合同经 `contracts.py` 共享。组合根为 `lib/bootstrap/datasets.py` 与 `lib/bootstrap/asset_catalog.py`。

查看 [application](application/README.md)、[domain](domain/README.md)、[infrastructure](infrastructure/README.md)。数据读取路径必须在没有生成引擎和模型 SDK 时仍可使用。

验证：`tests/test_sample_statistics.py`、`tests/test_package_contents.py`、`tests/test_verified_preview.py`、`tests/test_asset_catalog.py`、`ui_tests/test_asset_catalog_page.py` 以及架构隔离测试。
