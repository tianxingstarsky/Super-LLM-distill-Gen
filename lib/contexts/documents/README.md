# 文档处理

负责保留文档内容和结构，输出语料记录与来源证据。它不决定 SFT 的问答方式，也不负责数据集评分。

入口为 [api.py](api.py) 的 `PrepareDocumentCorpus`；纯分块与 TeX 合同经 `contracts.py` 共享。旧 `lib/doc2corpus.py` 仍可用。

`ReviewSource(text)` 仅在传入的单篇正文内查证。用 `search(query, mode="keyword")` 按短语定位，或用 `mode="rag"` 复用知识库分词，按查询词覆盖率加权的二值 TF-IDF 余弦相似度查找段落。索引只存在于当前对象的内存中，无需模型或工作区知识库。相似度只供定位，不能证明结论。

用 `read(start, length)` 查看邻文，`start` 为从零起算的 Unicode 字符偏移，`end` 不含右端。页按换页符分隔，全文行号按 `source_lines` 计算，均从 1 起算。回归见 [test_review_source_lookup.py](../../../tests/test_review_source_lookup.py)。

整篇论文的自动选区由组合根接入 [discover_paper](infrastructure/paper_discovery.py)，按物理页输出待识别区域，保留识别范围外的图形、页码、重复项和未定位页。各区域的清晰度与训练适用性由下游单独核对。

- [domain](domain/README.md)：文本规范化、结构分块、TeX 保留与语料结果。
- [application](application/README.md)：协调文本读取、分块与跨文档去重。
- [infrastructure](infrastructure/README.md)：本地格式读取、文件输出及可选 Docling 实现。

资料库缓存、工作流来源快照和多模态服务调用尚未全部迁入本域。旧路径继续转发到同一份解析实现，缓存版本与解析策略标识保持原样。
