"""Fixed CLI practice projects. Only the runner materializes these files."""


def _tests(module, function, cases, *, report):
    # unittest's text runner includes elapsed time and absolute traceback paths.
    failures = """
for case, detail in outcome.errors + outcome.failures:
    lines = detail.strip().splitlines()
    message = next((line for line in lines if line.startswith("AssertionError:")), lines[-1])
    print("FAIL", case.id().split(".")[-1], message)
""" if report else ""
    return f'''import unittest
from runpy import run_path


class Checks(unittest.TestCase):
    def setUp(self):
        self.{function} = run_path({module!r})[{function!r}]
{cases}

outcome = unittest.TestResult()
unittest.defaultTestLoader.loadTestsFromTestCase(Checks).run(outcome)
{failures}
print(f"Tests: {{outcome.testsRun}}, failures={{len(outcome.failures)}}, errors={{len(outcome.errors)}}")
raise SystemExit(0 if outcome.testsRun and outcome.wasSuccessful() and not outcome.skipped else 1)
'''


def _project(*, task, module, function, source, tests, verify, comparisons):
    inspect_source = f'''from pathlib import Path

target = Path({module!r})
print(target.name)
for number, line in enumerate(target.read_text(encoding="utf-8").splitlines(), 1):
    print(f"{{number:3}}  {{line}}")
print("test_module.py", {tests!r})
'''
    # The same public inputs go through both revisions, with no expected answer
    # or holdout source in the authoring environment.
    compare = source + f'''
from copy import deepcopy
from runpy import run_path

current = run_path({module!r})[{function!r}]
for args in {comparisons!r}:
    print("input", args)
    print("original", {function}(*deepcopy(args)))
    print("current", current(*deepcopy(args)))
'''
    return {
        "task": task, "module": module,
        "files": {module: source, "inspect_source.py": inspect_source, "compare.py": compare,
                  "test_module.py": _tests(module, function, tests, report=True)},
        "actions": {"inspect": f"查看 {module} 的当前源码、行号与公开测试用例",
                    "test": "运行 unittest 回归测试，通过后附相同输入的改前和改后输出",
                    "compare": "用公开示例分别执行原版和当前版，列出输入和两次输出"},
        "programs": {"inspect": ["inspect_source.py"], "test": ["test_module.py"], "compare": ["compare.py"]},
        "verify": _tests(module, function, verify, report=False),
    }


def _exercise(*, original, patch_a, patch_b, solution, reviewed, **spec):
    project = _project(**spec)
    module = project["module"]
    project["files"]["patch.py"] = f'''from pathlib import Path
import sys

target = Path({module!r})
choices = {{"patch_a": {patch_a!r}, "patch_b": {patch_b!r}}}
if len(sys.argv) != 2 or sys.argv[1] not in choices:
    raise SystemExit(2)
lines = target.read_text(encoding="utf-8").splitlines()
allowed = {{{original!r}, *choices.values()}}
matches = [i for i, line in enumerate(lines) if line.strip() in allowed]
if len(matches) != 1:
    raise SystemExit("Expected exactly one patch location")
index = matches[0]
old = lines[index]
lines[index] = old.replace(old.strip(), choices[sys.argv[1]])
target.write_bytes(("\\n".join(lines) + "\\n").encode("utf-8"))
print(f"{{target.name}}:{{index + 1}}", lines[index].strip())
'''
    for key, expression in (("patch_a", patch_a), ("patch_b", patch_b)):
        project["actions"][key] = f"将 {module} 中的判断行替换为 {expression}"
        project["programs"][key] = ["patch.py", key]
    # Reviewed, fixed outputs. No source is loaded from a transcript.
    project.update(solution=["test", "inspect", solution, "test"], reviewed=reviewed)
    return project


EXERCISES = {
    "receipts": _project(
        task=(
            "请修复 receipts.py 的 reconcile(events)，复现后再修改并复测。日志是只能遍历一次的可迭代对象，"
            "每项是 (会话, 调用ID, 事件, 返回码)，会话和调用ID都是字符串，事件只有 start 和 end。"
            "每个 start 产生一行 (会话, 调用ID, 状态)，结果是按 start 顺序排列的列表。"
            "只配对同会话同 ID 的后续 end，孤立 end 丢弃。不同调用可并行并乱序完成。"
            "同键未完成又 start，前一行记为 replaced，新的开始等下一次 end。"
            "没有 end 为 pending。end 的返回码严格为内置 int 类型且为 0 时为 ok，非零内置 int 为 failed，"
            "其它值包括布尔值为 unknown。不要更改输入。请简要举例解释乱序场景。"
        ),
        module="receipts.py", function="reconcile",
        comparisons=[([("a", "1", "start", None), ("b", "1", "start", None),
                       ("b", "1", "end", 0), ("a", "1", "end", 7)],)],
        source='''def reconcile(events):
    complete = {}
    for session, key, kind, code in events:
        if kind == "end":
            complete[key] = "ok" if not code else "failed"
    return [(session, key, complete.get(key, "pending"))
            for session, key, kind, code in events if kind == "start"]
''',
        tests='''
    def test_parallel_sessions(self):
        events = [("a","1","start",None), ("b","1","start",None), ("b","1","end",1), ("a","1","end",0)]
        self.assertEqual(self.reconcile(events), [("a","1","ok"), ("b","1","failed")])

    def test_replaced(self):
        events = [("a","1","start",None)] * 2 + [("a","1","end",0)]
        self.assertEqual(self.reconcile(events), [("a","1","replaced"), ("a","1","ok")])

    def test_orphan(self):
        events = iter([("a","1","end",0), ("a","1","start",None)])
        self.assertEqual(self.reconcile(events), [("a","1","pending")])

    def test_unknown(self):
        for code in [True, None, "0"]:
            self.assertEqual(self.reconcile([("b","2","start",None), ("b","2","end",code)]), [("b","2","unknown")])
        from enum import IntEnum
        status = IntEnum("Status", {"DONE": 0})
        self.assertEqual(self.reconcile([("b","2","start",None), ("b","2","end",status.DONE)]), [("b","2","unknown")])
''',
        verify='''
    def test_reuse_and_duplicate_return(self):
        events = [("x","1","start",None), ("x","2","start",None), ("x","2","end",-4),
                  ("x","2","end",0), ("x","2","start",None), ("x","1","end",False)]
        self.assertEqual(self.reconcile(iter(events)), [("x","1","unknown"), ("x","2","failed"), ("x","2","pending")])

    def test_keys_and_order(self):
        events = [("a","bc","start",None), ("ab","c","start",None), ("a","bc","start",None),
                  ("a","bc","end",0.0), ("ab","c","end",0)]
        self.assertEqual(self.reconcile(events), [("a","bc","replaced"), ("ab","c","ok"), ("a","bc","unknown")])
''',
    ),
    "pagination": _exercise(
        task=(
            "列表翻页时，最后一页若只剩一条记录，上一页就看不到“下一页”了。"
            "请定位并修复 pagination.py 的 page(rows, number, size)，运行测试确认。"
            "页码从 1 起，返回二元组（按原顺序截取的本页列表，是否还有下一页的布尔值）。"
            "末页即使刚好满页也没有下一页。空列表或页码超出末页时返回空列表和 False。"
            "不要改动输入列表，页码或页大小小于 1 时仍抛出 ValueError。"
        ),
        module="pagination.py",
        function="page",
        comparisons=[([8, 3], 1, 2), ([8, 3, 5], 1, 2), ([8, 3, 5, 2], 1, 2)],
        source='''def page(rows, number, size):
    if number < 1 or size < 1:
        raise ValueError("page number and size must be positive")
    start = (number - 1) * size
    stop = start + size
    has_more = stop < len(rows) - 1
    return rows[start:stop], has_more
''',
        original="has_more = stop < len(rows) - 1",
        patch_a="has_more = stop <= len(rows)",
        patch_b="has_more = stop < len(rows)",
        solution="patch_b",
        reviewed='''def page(rows, number, size):
    if number < 1 or size < 1:
        raise ValueError("page number and size must be positive")
    start = (number - 1) * size
    stop = start + size
    has_more = stop < len(rows)
    return rows[start:stop], has_more''',
        tests='''
    def test_one_remaining(self):
        self.assertEqual(self.page([8, 3, 5], 1, 2), ([8, 3], True))

    def test_full_last_page(self):
        self.assertEqual(self.page([8, 3, 5, 2], 2, 2), ([5, 2], False))

    def test_empty(self):
        self.assertEqual(self.page([], 1, 2), ([], False))

    def test_invalid_size(self):
        with self.assertRaises(ValueError):
            self.page([8], 1, 0)
''',
        verify='''
    def test_walk(self):
        rows = ["b", "a", "b", "d", "e"]
        for number, expected, more in [(1, ["b", "a"], True), (2, ["b", "d"], True),
                                        (3, ["e"], False), (4, [], False)]:
            answer = self.page(rows, number, 2)
            self.assertEqual(answer, (expected, more))
            self.assertIs(answer[1], more)
        self.assertEqual(rows, ["b", "a", "b", "d", "e"])

    def test_boundaries(self):
        self.assertEqual(self.page([2, 1, 3], 1, 3), ([2, 1, 3], False))
        self.assertEqual(self.page([], 2, 1), ([], False))
        for number, size in [(0, 1), (1, -1)]:
            with self.assertRaises(ValueError):
                self.page([], number, size)
''',
    ),
    "manifest": _exercise(
        task=(
            "导出清单漏掉了行数为零的文件。请定位并修复 manifest.py 的 manifest(entries)，"
            "运行测试确认。输入是文件信息字典组成的列表，每项都有 name 字段，"
            "rows 字段的值为非负整数、None 或该字段缺失。只收录行数已知的文件，"
            "返回由 (name, rows) 二元组组成的列表。保留原顺序和重复文件名，不改动输入。"
        ),
        module="manifest.py",
        function="manifest",
        comparisons=[([{"name": "a", "rows": 0}, {"name": "b", "rows": None},
                       {"name": "c"}, {"name": "d", "rows": 9}],)],
        source='''def manifest(entries):
    files = []
    for item in entries:
        if item.get("rows"):
            files.append((item["name"], item["rows"]))
    return files
''',
        original='if item.get("rows"):',
        patch_a='if item.get("rows") is not None:',
        patch_b='if "rows" in item:',
        solution="patch_a",
        reviewed='''def manifest(entries):
    files = []
    for item in entries:
        rows = item.get("rows")
        if rows is not None:
            files.append((item["name"], rows))
    return files''',
        tests='''
    def test_empty_file(self):
        self.assertEqual(self.manifest([{"name": "a", "rows": 0}]), [("a", 0)])

    def test_unknown_count(self):
        self.assertEqual(self.manifest([{"name": "b", "rows": None}]), [])

    def test_missing_count(self):
        self.assertEqual(self.manifest([{"name": "c"}]), [])

    def test_populated_file(self):
        self.assertEqual(self.manifest([{"name": "d", "rows": 9}]), [("d", 9)])
''',
        verify='''
    def test_mixed_entries(self):
        entries = [{"name": "z.csv", "rows": 17}, {"name": "p.csv"},
                   {"name": "x.csv", "rows": None}, {"name": "z.csv", "rows": 0},
                   {"name": "a.csv", "rows": 4}]
        before = [item.copy() for item in entries]
        self.assertEqual(self.manifest(entries), [("z.csv", 17), ("z.csv", 0), ("a.csv", 4)])
        self.assertEqual(entries, before)

    def test_no_entries(self):
        self.assertEqual(self.manifest([]), [])
''',
    ),
}


# State the declared input domain in the standalone question, even for short bug reports.
EXERCISES["manifest"]["input_contract"] = (
    "清单条目均有 name。rows 为非负整数、None 或缺失。"
)

# A public module contract is available to either author through inspection.
# Examples alone cannot specify the lifetime of a reused call identifier.
EXERCISES["receipts"]["contract"] = (
    "reconcile(events) 的公开约定：输入只保证能遍历一次，每项是 (会话, 调用 ID, 事件, 返回码)。"
    "每个 start 在输出中占一行 (会话, 调用 ID, 状态)，顺序按开始时间。"
    "同一会话同一 ID 同时只能有一次未结束的调用。新 start 取代尚未结束的调用，旧行标 replaced。"
    "end 仅对当时未结束的同键调用生效，已结束的行不再改变。没有对应 end 的行保持 pending。"
    "end 返回码是内置 int 时，零表示 ok，其余表示 failed。其他类型均为 unknown。"
)


# Keep future requests out of the initial project's files, tool schemas and
# messages. Comparisons use only the old calling convention on both revisions.
_MAINTENANCE = {
    "pagination": dict(
        task=(
            "翻页过程中列表末尾还会追加数据，用户希望这次浏览只看到开始时已有的行。"
            "给 page 加可选参数 snapshot_size，传入后只对前这么多行分页，返回的内容和是否有下一页都按这个范围算。"
            "它可以大于当前行数，不能为负，负数请抛 ValueError。默认 None 保持原行为，不改动原列表。请验证。"
        ),
        function="page",
        comparisons=[([1, 2, 3], 1, 2), ([1, 2, 3], 2, 2)],
        tests='''
    def test_new_rows_excluded(self):
        self.assertEqual(self.page([1, 2, 3, 4], 2, 2, snapshot_size=3), ([3], False))

    def test_snapshot_ends_on_full_page(self):
        self.assertEqual(self.page([1, 2, 3], 1, 2, snapshot_size=2), ([1, 2], False))

    def test_live_mode(self):
        self.assertEqual(self.page([1, 2, 3], 1, 2), ([1, 2], True))

    def test_negative_snapshot(self):
        with self.assertRaises(ValueError):
            self.page([1], 1, 1, snapshot_size=-1)
''',
        verify='''
    def test_snapshot_during_append(self):
        rows = ["x", "x", "y"]
        self.assertEqual(self.page(rows, 1, 2, snapshot_size=3), (["x", "x"], True))
        rows.extend(["z", "w"])
        self.assertEqual(self.page(rows, 2, 2, snapshot_size=3), (["y"], False))
        self.assertEqual(self.page(rows, 3, 2, snapshot_size=3), ([], False))
        self.assertEqual(rows, ["x", "x", "y", "z", "w"])

    def test_snapshot_bounds(self):
        self.assertEqual(self.page([7], 1, 1, snapshot_size=0), ([], False))
        self.assertEqual(self.page([7], 1, 1, snapshot_size=9), ([7], False))
''',
    ),
    "manifest": dict(
        task=(
            "清单里有些文件分批写入，同一个名字出现多次。给 manifest 增加 combine=False。"
            "开启时同名文件的已知行数相加，每个名字只返回一条，按第一次出现已知行数的顺序排列。"
            "零行也算已知，缺失或为 None 的记录忽略。默认仍逐条输出，不能修改输入。请验证。"
        ),
        function="manifest",
        comparisons=[([{"name": "a", "rows": 0}, {"name": "b"}, {"name": "a", "rows": 4}],)],
        tests='''
    def test_combine_non_adjacent(self):
        entries = [{"name": name, "rows": count} for name, count in [("b", 2), ("a", 4), ("b", 3)]]
        self.assertEqual(self.manifest(entries, combine=True), [("b", 5), ("a", 4)])

    def test_keep_zero(self):
        self.assertEqual(self.manifest([{"name": "a", "rows": 0}], combine=True), [("a", 0)])

    def test_skip_unknown(self):
        self.assertEqual(self.manifest([{"name": "a"}, {"name": "b", "rows": None}], combine=True), [])

    def test_default_keeps_duplicates(self):
        self.assertEqual(self.manifest([{"name": "a", "rows": 3}] * 2), [("a", 3), ("a", 3)])
''',
        verify='''
    def test_order_by_first_known_count(self):
        entries = [{"name": "a"}, {"name": "z", "rows": 0}, {"name": "a", "rows": 3},
                   {"name": "z", "rows": None}, {"name": "z", "rows": 4}]
        before = [item.copy() for item in entries]
        self.assertEqual(self.manifest(entries, combine=True), [("z", 4), ("a", 3)])
        self.assertEqual(entries, before)

    def test_modes_are_independent(self):
        rows = [{"name": "B", "rows": 0}, {"name": "b", "rows": 6}, {"name": "B", "rows": 1}]
        self.assertEqual(self.manifest(rows, combine=True), [("B", 1), ("b", 6)])
        self.assertEqual(self.manifest(rows, combine=False), [("B", 0), ("b", 6), ("B", 1)])
''',
    ),
    "receipts": dict(
        task=(
            "有些工具用非零返回码表示成功。给 reconcile 加一个可选参数 success_codes，"
            "传入一组整数后，只把其中的码视为 ok，其余整数为 failed。空集合表示没有成功码。"
            "省略时仍然只有 0 成功。非内置 int 的返回码仍为 unknown。别改动会话配对和单遍输入的处理，请验证。"
        ),
        function="reconcile",
        comparisons=[([("a", "1", "start", None), ("b", "1", "start", None),
                       ("b", "1", "end", 2), ("a", "1", "end", 0)],)],
        tests='''
    def test_accept_multiple_codes(self):
        events = [("a", "1", "start", None), ("a", "1", "end", 2)]
        self.assertEqual(self.reconcile(events, success_codes={0, 2}), [("a", "1", "ok")])

    def test_custom_codes_replace_default(self):
        events = [("a", "1", "start", None), ("a", "1", "end", 0)]
        self.assertEqual(self.reconcile(events, success_codes={2}), [("a", "1", "failed")])

    def test_bool_is_not_an_exit_code(self):
        events = [("a", "1", "start", None), ("a", "1", "end", True)]
        self.assertEqual(self.reconcile(events, success_codes={1}), [("a", "1", "unknown")])

    def test_default_codes(self):
        events = [("a", "1", "start", None), ("a", "1", "end", 2)]
        self.assertEqual(self.reconcile(events), [("a", "1", "failed")])
''',
        verify='''
    def test_replaced_and_interleaved(self):
        events = [("x", "k", "start", None), ("y", "k", "start", None), ("x", "k", "start", None),
                  ("x", "k", "end", -1), ("y", "k", "end", 0), ("x", "k", "start", None)]
        self.assertEqual(self.reconcile(iter(events), success_codes={-1}),
                         [("x", "k", "replaced"), ("y", "k", "failed"), ("x", "k", "ok"), ("x", "k", "pending")])

    def test_empty_policy_and_invalid_code(self):
        events = [("a", "1", "start", None), ("a", "1", "end", 0),
                  ("a", "2", "start", None), ("a", "2", "end", 0.0)]
        self.assertEqual(self.reconcile(events, success_codes=set()), [("a", "1", "failed"), ("a", "2", "unknown")])
''',
    ),
}


def maintenance_project(task, source):
    """Build a fresh Linux-only extension project from a previously checked submission."""
    return _project(module=EXERCISES[task]["module"], source=source, **_MAINTENANCE[task])
