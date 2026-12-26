"""Two-turn study cards from a local term, definition and example per line."""
from lib.contexts.workflows.application.custom_branches import WorkflowBranch


def generate(source, *, seed, options, chat):
    seen = set()
    for number, line in enumerate(source.splitlines(), 1):
        if not line.strip():
            continue
        fields = tuple(s.strip() for s in line.split("|", 2))
        if len(fields) != 3 or not all(fields):
            raise ValueError("glossary_expected_three_columns")
        if fields in seen:
            continue
        seen.add(fields)
        term, definition, example = fields
        yield {
            "id": f"term-{number}", "branch": "glossary", "metadata": {"line": number},
            "messages": [
                {"role": "user", "content": f"“{term}”是什么意思？"},
                {"role": "assistant", "content": definition},
                {"role": "user", "content": "能举个例子吗？"},
                {"role": "assistant", "content": example},
            ],
        }
        if len(seen) >= options["limit"]:
            return


branch = WorkflowBranch(
    label="术语与例子", description="每行填写 术语 | 定义 | 例子。直接按原文生成两轮对话。",
    generate=generate, options={"limit": 100}, option_labels={"limit": "最多收录多少个词条"},
    option_ranges={"limit": (1, 10000)},
)
