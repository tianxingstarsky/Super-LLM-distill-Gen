# 文档适配器

`paper_reading.py` 在同一 PDF 裁框中组合 PDFium 字符、pdfplumber 文字位置和表格网格，必要时从同一份 PDF 重新渲染。`page_reader` 在一页内复用解析结果，切页或异常退出时释放资源。只提供证据，不调用模型。

`paper_discovery.py` 的 `discover_paper` 使用 PDFium 按 144 DPI 渲染整页，在独立的本地 PP-DocLayoutV3 运行环境中每批最多处理 32 页。传入 `layout_python`、`model_directory` 和 `page_directory`，无需标注框。离线工作进程按页号、尺寸和 PNG 摘要绑定结果。目录内同名图像不一致时停止，防止旧快照串入新任务。页码从 1 开始，`bbox` 为左上角起算的 PDF 点坐标。无可靠坐标的页标为 `unsupported_coordinate_space`，不会写入伪造的整页图。回归见 [test_paper_discovery.py](../../../../tests/test_paper_discovery.py)。

`knowledge_transport.py` 使用 Qdrant 官方客户端和 OpenAI embedding SDK；保留 4 MiB 传输上限、关闭重定向、命名向量及维度校验。原知识库驱动保留连接存储与材料投影，不再手写远端协议。

`native_reader.py` 负责本地 TXT、Markdown、TeX、PDF、DOCX 读取，按格式延迟加载依赖；`corpus_writer.py` 保留 CLI 追加写入 JSONL 的行为。

[docling](docling/README.md) 隔离可选解析 SDK、模型文件、公式识别、阅读顺序、表格和图片子项。不要把 Docling 对象传成应用层的文档合同。

工作流的最终交付另有清单核验，不能把这里的 CLI 追加写入当作工作流发布。解析依赖和权重必须显式配置，导入模块不得自动下载模型。
