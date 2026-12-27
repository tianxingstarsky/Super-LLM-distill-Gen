# 周易底本与占例条件

从 `lib.contexts.workflows.domain.zhouyi` 导入领域类型和函数。此目录只处理传入的文本和取样参数，不读取文件、不调用模型。

- [source.py](source.py) 按底本顺序解析六十四卦和五篇附文，核对爻位、定位小象、计算单爻变卦。卦序从 1 开始，爻位从下往上数 1 到 6。偏移按传入字符串的字符计算，`source[start:end]` 可直接取回原文。调用方应保留原始换行。
- [fiction.py](fiction.py) 保存虚构人物、时间地点、情境和表达风格。旧任务按索引取样，调整材料顺序会影响回放。
- [consultation.py](consultation.py) 生成出题条件，与人物资料独立抽取卦和动爻。默认 `seed=0`、`index=0`，索引从零开始，可直接恢复指定项。按完整轮次取样时，每 64 项覆盖全部卦，每 384 项覆盖全部卦爻。指定 `hexagram` 或 `position` 可让题目匹配当前选材。

```python
from lib.contexts.workflows.domain.zhouyi import consultation_case, parse_zhouyi

book = parse_zhouyi(source)
case = consultation_case(book, seed=19, index=200, hexagram="乾", position=1)
conditions = case.conditions()
evidence = case.metadata()
assert source[evidence["start"]:evidence["end"]] == evidence["quote"]
```

指导员在拟题前使用 `conditions()`。教师核验和来源记录使用 `metadata()`，其中另含变卦和原文锚点。学生输入不应包含整份对象、核验信息或作者结论。研读和旧任务回放见[应用层](../../application/zhouyi/README.md)。
