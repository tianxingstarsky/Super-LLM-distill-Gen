# 文档内容规则

`ReviewSource.excerpt_position` 为阅读主编提供可见节选的起止字符、页码和行号。只在全文中唯一逐字命中时附带 `source_access.visible_excerpt`，缺失或重复时仍可搜索原文。坐标左闭右开，页码按文本换页符计算。验证见 `tests/test_review_source_lookup.py`。

`equation_layout.py` 从字形位置记录独立式号、上下堆叠和数字计数。差异只能触发核对，不据此更改原式。

`paper_regions.py` 将整页布局和字形框映射为段落、独立公式、表格、图形与其他区域。保留行内公式所属段落，关联换行式号，按原文字形校正边界。代码样式的无编号展示块和校正后完全嵌套的重复段落单独标识。检测分数属于版面定位，不代表内容正确率。

`text_chunks.py` 保留段落、标题、代码围栏和表格边界。`latex.py` 保留公式、宏定义和受保护环境，不编译 TeX，不加载外部文件。`formats.py` 定义本地文本读取支持的格式。

`DocumentSource` 明确区分定位信息、文件名和格式；`CorpusBuildResult` 记录语料与重复统计。领域对象不携带 PDF 页面实例、Docling 模型或数据库连接。

不要随意更改内容哈希、空白归一化和分块边界：它们影响历史检查点及去重。TeX 的代码空白可能改变含义，不能套用普通文本的空白去重身份。

验证：`tests/test_doc2corpus.py`、`tests/test_latex_document.py` 和纯内存语料用例测试。
