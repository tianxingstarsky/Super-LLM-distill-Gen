# 论文裁图、双稿核对与 LaTeX 训练

用论文里的一个公式、一个完整表格或一段正文作为一个识别单元。先从 PDF 独立提取文字和位置，再给本机视觉模型一张不带答案的原图。第二次请求把同一张图、视觉初稿和程序稿交给模型核对。这样可以回看一次修整究竟补回了什么。

## 先看清，再识别

在项目环境安装 `requirements.txt`，启动支持图片的本地聊天服务。准备 UTF-8 的 `papers/regions.jsonl`，每行一个对象。PDF、裁图路径相对于清单，页码从 1 开始，矩形为 PDF 左上角起算的点坐标。一个表尽量包含完整表头和行列。跨行公式必须包含前后两行。

```json
{"id":"a-1","paper_id":"paper-a","pdf":"a.pdf","page":2,"bbox":[80,120,250,162],"image":"a-1.png","kind":"equation","split":"train","title":"Paper A","license":"CC BY 4.0","url":"https://example.org/a.pdf"}
```

```powershell
python -m lib.paper_recognition read --input papers/regions.jsonl --model $env:VISION_MODEL --output runs/paired
```

- `kind` 取 `equation`、`table` 或 `paragraph`。同一文件中的 `latex` 以及其他标注不会进入当前题请求。结构提示默认开启。用 `--vision-only` 只产出视觉稿。用 `--direct` 对照无示范、不开思考的直接识别。每个实验使用独立输出目录，同一目录只复用请求一致的收据。
- `--max-image-pixels` 控制发包前的像素上限，默认 2,097,152。视觉服务还有独立的单图预算。加大发包像素不一定能增加模型看见的细节。
- 主字太小、模糊、低对比度或空白会触发复核。存在可用文字层时尝试从原 PDF 在同一矩形重新渲染一次。仍不可读的区域记作 `requires_better_image`，不发识别请求。此时应找更清楚的扫描件，或缩小范围后重做，避免剪掉相关上下标、单位和注释。
- PDF 的原始字符顺序、保留列位的文本、可提取的表格网格与公式标记一并作为对照。字符层可能有编码问题。缺文字层、模型未能判定、输出截断或结构冲突时保留已有稿件待复核。没有发现这些问题也只记为 `unverified`。
- 每个区域目录内有 `reading.json`、`01-teacher.json` 和实际发生核对时的 `recheck/01-teacher.json`。分别查看 `draft.program`、`draft.visual_draft`、`draft.transcript`、`draft.readability`。调用与耗时按原始收据统计，恢复不产生相同的二次消费。收据包含图像和模型原始输出，仅本地留存。

## 按本机 Strata 的视觉预算检查 Qwen4

清单中的图片默认已经裁好。若手头只有整页图，给该行加上 `"image_scope":"page"`，仍须提供原 PDF、页码和目标矩形。整页图须与 PDF 同页、同方向、无额外裁边。一个矩形对应一个识别任务，位置可以来自已有版面解析。整页模式需要启用程序提取，不与 `--direct` 或 `--vision-only` 合用。

程序先估算整页缩放后目标区域的字高、边缘与对比度，再从原 PDF 单独渲染矩形，把单图预算留给这一处。已有裁图在缩放后不可读时也会尝试重渲染。复查仍不清晰就保留失败依据，跳过识别。扫描图缺失的笔画不能靠放大恢复。跨行公式保留整行关系，过密表格可按行组重新选框并保留表头。

本机 Qwen4 自动读取当前端口对应的 Strata 视觉子进程参数。若进程尚未拉起或权限不足，核对实际配置后可显式传入 `--strata-vision-tokens 300`。数值仅用于镜像当前配置，不会调高引擎限额。未识别且未指定时只有客户端清晰度指标。旧收据按原配置重放，更换视觉配置请另用输出目录。

- `draft.readability.initial.strata` 与 `final.strata` 分别记录处理前后按服务端算法重建的视觉输入。`canvas` 包含补边，`content` 排除补边，`size` 是待识别区域，`glyph_height` 是估计字高。计算依据为 [Strata 图像预处理](https://github.com/Niko1221/Strata/blob/84b1e8307f5447a2f4a86113b9dedf1556db9506/terminal/tools/vision/own/image_prep.cpp#L41-L60)和[缩放实现](https://github.com/Niko1221/Strata/blob/84b1e8307f5447a2f4a86113b9dedf1556db9506/terminal/tools/vision/own/image_resize.cpp#L143-L213)。
- `draft.readability.encoder` 只读与发包图像摘要匹配的本机 SVE1 缓存头。`matched` 表示实测网格与预测一致，不证明转录正确。缓存缺失或来源不唯一时记 `unobserved`，无法声称实测。网格冲突或缓存结构无效会转入 `requires_correction`。
- 简单表格的两稿都漏掉列声明，且行数与各行列数完全一致时，程序只补排版声明。`draft.model_transcript` 保留核对稿原文，`draft.format_repair` 记录修整版本。含跨行、跨列或嵌套结构的表格不会自动补列。

## 从核验过的双稿制作训练集

对照原图逐项检查，确认数学关系、公式编号、表头、单位、空格与阅读顺序。按原始清单顺序将通过的条目写入 `runs/approved.json`。每条的 `run` 是相对于该文件的目录，`sha256` 取自 `reading.json` 顶层，`evidence` 记录能复查的实际依据。只列出明确核验通过的记录，至少覆盖分属训练和验证的两篇论文。

```json
[{"run":"paired","id":"a-1","sha256":"<reading-sha256>","outcome":"success","evidence":"已对照原图核实上下标、范数阶数和式号。"}]
```

```powershell
python -m lib.visual_latex build --input papers/regions.jsonl --assessments runs/approved.json --output releases/academic
```

打包重新核对两次调用、论文和原图摘要、坐标和修整稿身份，使用真正送去识别的图和已确认的终稿。原始核对材料仅存入审计记录。若使用人工核验的原始标注，可省略 `--assessments`，详见[数据格式](../lib/contexts/datasets/README.md)。打包不运行任何转录内容。编译外部 LaTeX 时另用无网络、无文件访问的隔离环境。

在安装了 `requirements-training.txt` 的独立训练环境中，用目标模型的真实视觉处理器做[预检和一次 LoRA 训练](../lib/contexts/training/README.md)。检查原图、处理后估算的字高以及从实际视觉张量恢复的像素。图像通过筛查不保证每个小数点都正确。

```powershell
python -m lib.visual_latex check --release releases/academic --model models/qwen35
python -m lib.visual_latex train --release releases/academic --model models/qwen35 --device cpu --threads 3 --output runs/adapter
```

## 用正反记录提炼候选经验

在本机配置项目已有的 Google ReasoningBank 运行环境。选取同一张裁图、不同实验的真实成功和失败收据，在对照清单中分别记录 `success` 和 `failure`，结构同上。用不同论文的同类裁图检验候选经验。也可以用 `--examples` 提供经核验的其他训练论文示范。两者均需单独指定。

```powershell
python -m lib.paper_recognition learn --assessments runs/contrast.json --library runs/bank --model $env:VISION_MODEL
python -m lib.paper_recognition read --input papers/holdout.jsonl --library runs/bank --memory-id $env:EDITION --model $env:VISION_MODEL --output runs/transfer
```

知识应用与资料阅读可在 `learn` 命令上加 `--answers`。对照清单每条采用 `file`、`sha256`、`outcome` 和 `evidence`，指向同一问题、相同资料范围和任务合同的原生 SFT 记录，摘要按文件字节计算。只传递可见问题、回答和判据用于提炼，原推理留在收据中。本次提炼不等于采用或训练。其他教师任务的同题对照见[工作流用法](../lib/contexts/workflows/README.md)。

相关回归见 `tests/test_paper_recognition.py`、`tests/test_visual_readability.py` 和 `tests/test_visual_latex.py`。
