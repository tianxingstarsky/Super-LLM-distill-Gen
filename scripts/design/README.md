# SVG 和三维作品的离线测量

## 三维零件的遮挡和接合

仅处理本机用 [产品摄影棚](../../configs/visual-studies/radio/render.py) 从本轮零件清单生成的可信场景，不打开下载或导入的 Blender 文件。使用渲染器已有的 Python 和 bpy 环境。将需要测量的零件按清单顺序从 1 编号。下例的组和接合对只适用于对应的清单，返修重排零件后须重新确认编号。

```json
{"groups":{"dial":[4,5,6]},"contacts":{"dial_mount":[4,1]}}
```

```sh
python scripts/design/measure_parts.py --trusted-render view --source design.json --spec groups.json --output measurements.json
```

输出须是新文件。将报告中 `measurements` 与同一轮的 `hero.png`、`front.png` 按此顺序绑定。两个相机按 560 × 440 像素中心发射射线。遮挡率的分母是单独显示该组时能命中的像素数。轴向间距为正表示该轴上有间隙，负值只说明包围盒在该轴上重叠。`surface_hit` 为 1 表示两件网格表面相接或相交，不能区分合理装配和穿插。遮挡、接合与是否符合设计委托应分别判断。

## 静态 SVG

`inspect_svg.cjs` 为 [视觉设计教学配置](../../configs/tutor-design.json) 生成可复核的 PNG 和几何记录。它只读取指定的本地成品，不请求模型、不启动浏览器，也不修改教学收据、选稿或判定。纯文本审查与实际渲染的结论分开保存。

## 使用

使用仓库支持的 Node.js 版本，另需本机可用的 `saxes`、`sharp` 和设计所用字体。通过 `NODE_PATH` 可复用已有模块。若缺少模块，可在独立目录中安装，产品启动和教学流程不依赖它们。

```powershell
npm install --prefix .dataforge/design-tools --no-save saxes@6.0.0 sharp@0.35.6
$env:NODE_PATH = (Resolve-Path .dataforge/design-tools/node_modules).Path
node --test scripts/design/inspect_svg.test.cjs
```

将成品与该题的验收约定配对。示例约定 `.dataforge/sign.json` 只用于一块入口指示牌。

```json
{"width":400,"height":120,"matchViewBox":true,"texts":["东门入口"],"minFontSize":32,"fontFamily":"Microsoft YaHei"}
```

```powershell
node scripts/design/inspect_svg.cjs --input .dataforge/run/sign/outcome.json --field teacher_work --spec .dataforge/sign.json --output .dataforge/sign-proof
```

学生成品用 `--field student_answer`。输入是独立 SVG 文件时省略 `--field`。约定文件和其中每个字段均可省略。每次用新的输出目录，避免混用不同版本的证据。

## 两层的位置与可见性

用同一画布上两个独立图形或组的唯一 id 测量。例如检查帆面和桅杆交叠了多少。先用上面的检查器渲染裸 SVG，再对同一份文件运行

```powershell
node scripts/design/measure_svg.cjs --input .dataforge/sail.svg --body mainSail --detail mast --output .dataforge/sail-pair.json
```

输出的 JSON 可直接用作 `capture_visual_render` 的 `measurements`。省略 `--output` 时只写标准输出。成品和整图 PNG 的 SHA256 均来自检查器的同一渲染路径。前后稿要保留相同的 id、主从关系、画布、字体与渲染环境。

- 分别保留祖先组变换与绘制属性，按不透明投影统计覆盖至少一半的画布内像素。两组 `left/top/right/bottom` 均为左上包含、右下不包含的坐标。若两层互相嵌套、id 缺失或重复、投影无可测像素，工具报错。
- `overlap_pixels` 统计形状交集。`detail_outside_pixels` 统计附属层超出主体形状的部分，除以附属层投影面积得到 `detail_outside_ratio`。桅杆本来就能伸出帆面，是否需要返修取决于设计要求。
- `body_changed_pixels` 和 `detail_changed_pixels` 分别统计移除该层后投影内 RGBA 任一通道变化超过 1 的像素。完全遮挡、同色或透明都可能使这个数字降低。交叠本身无法证明遮挡或设计错误。

## 几何题分层

按[先画图再证明](../../lib/contexts/workflows/README.md#先画图再证明)运行。绘图模型提交同一份 SVG，`given` 保留题设，`aux` 表示构造。渲染器比较隐藏辅助层前后的像素并记录两个版本的摘要。它不验证几何定理或判断这条辅助线一定有用。

`render_geometry.cjs` 可加 `--case CASE_ID` 只生成一道题的图。输出目录必须全新。退出码 2 表示有题被跳过，查看对应题号和原因。有可继续的题时，`solve.jsonl` 仅包含作图审查通过且成功渲染的题。解答前程序重新核对父批次、模型、原题、SVG 及两张图。

若作图时同时返回了解答，保留完整原始收据，只将唯一完整的 SVG 元素用于渲染及下轮作答。此时 `inspection.json` 中的 `geometry.fragment` 记录其在原文中的 UTF-8 字节区间（左闭右开），`sha256` 绑定该片段。多幅图会被拒绝。SVG 自带的构造说明仍属于作者的猜想。普通设计验收继续只接收裸 SVG。

## 范围与判断

- 仅接受带 SVG 命名空间和整像素尺寸的单个静态 SVG，允许基本图形、路径、分组、文字和属性式排版。脚本、事件、外部资源、样式表、引用和不支持的 XML 标记不会交给渲染器。只将白名单重建的内容传给本机 `sharp` 内的 librsvg。源文件上限为 256 KiB，画布最长边 4096 像素、面积不超过 500 万像素，最多 1024 个元素、24 层、48 个 `text` 元素。此工具不提供处理任意不可信文件的进程隔离。
- `render.png` 为原尺寸栅格图。`inspection.json` 的 `sha256` 对应成品正文的 UTF-8 字节，`png_sha256` 对应 PNG 文件原始字节。报告还记录渲染器版本、画布、各条文案与可见像素、矩形原始属性和组变换。边界框按左、上、右、下记录，右边和下边不包含在内。
- 每条文字分别在透明底上独立绘制，并从原图移除后重绘。只统计该文字覆盖范围内，移除前后至少一个 RGBA 通道变化超过 1 的像素，排除同色抗锯齿的舍入差。零可见像素报错。独绘时不透明度至少一半的像素记作 `corePixels`，其中未见变化的数量记作 `hiddenCorePixels`。仍有可见文字但此比例超过 10% 时，提示人工核查遮挡或同色缺字。无法恢复画布外的字形。
- 每条文案的 `contrast` 比较原图与移除该文案后的实际背景。用不透明字形蒙版选取覆盖约 90% 以上的可见像素，避开抗锯齿边缘。计算颜色时仍保留字的透明度、其他图层和遮挡。两张图上都不透明的样点计入 `sampledPixels`，逐点计算线性 sRGB 相对亮度加 0.05 后的亮暗比。`meanRatio` 为均值，低于 2 的样点计入 `weakPixels`，其占比超过 10% 时给出 `Low text contrast` 警告。背景横跨明暗区域时，即便均值较高，也要检查局部淡字。
- 有透明背景的样点计入 `unknownPixels`。存在未知背景或没有可测样点时，可见文案会提示 `Incomplete text contrast`。没有可测样点时均值为 `null`。这些经验阈值只帮助定位风险，不改变原有退出码，也不代表通过了无障碍验收。
- `texts` 逐项匹配 `text` 元素内去除首尾空白后的文案与出现次数，顺序不限。`matchViewBox` 要求 `0 0 宽 高`。`minFontSize` 和 `fontFamily` 检查文字或其父组声明的像素字号与首选字体。子元素覆盖、缩放、字体回退及实际字形需查看实图。文字框相交或触边只记警告。
- 退出码 0 表示已执行的检查未发现硬性问题，2 表示已生成实图且有核对项未满足，1 表示输入不支持或执行失败。仍须看实图检查视觉层级、清晰度和题意。图表的数值映射、标签归属与比例根据各题原始数据单独核对。渲染成功不能作为入库依据。

定向验证用上方 `node --test` 命令。它按配置中的原题分别检查标志源码、指示牌图层和图表比例，也检查文案、字号、尺寸、对比风险与不支持的输入。
