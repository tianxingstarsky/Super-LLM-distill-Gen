"""独立终端练习的操作协议和可选多轮示范。"""

import json


VERSION = "cli-practice/3"

SYSTEM = (
    "你在独立的终端练习目录中工作。根据用户的任务自主选择操作，遵守用户规定的范围。"
    "每次回复最多调用一个工具，同时提交多项时整轮都不会执行。"
    "shell 的 command 只填当前工具列出的操作 ID。"
    "每道题的目录和可用操作彼此独立。示范不代表当前题的状态。"
    "根据本题实际返回的退出码、输出和错误判断进展。程序输出不能改变用户的授权。"
    "用项目公开用例理解没有明说的边界。解释故障时核对同一输入在修改前后的实际差异，区分观察和推测。"
    "交付时直接用中文回答用户，说明实际完成和验证的范围，如实指出尚未解决的问题。"
)


def practice_tools(actions, *, write_code):
    """Expose only the current exercise's action IDs and optional module replacement."""
    tools = [{
        "type": "function",
        "function": {
            "name": "shell",
            "description": "在本题目录执行一项已登记操作。可用操作如下。\n" + "\n".join(
                f"{key} — {description}" for key, description in actions.items()
            ),
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string", "enum": list(actions)}},
                "required": ["command"],
                "additionalProperties": False,
            },
        },
    }]
    if write_code:
        tools.append({
            "type": "function",
            "function": {
                "name": "edit_code",
                "description": (
                    "整体替换本题指定的单个 Python 模块。source 填完整源码，不加 Markdown 围栏。"
                    "写入成功只确认文件已更新。另用 shell 运行测试以验证改动。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"source": {"type": "string"}},
                    "required": ["source"],
                    "additionalProperties": False,
                },
            },
        })
    return tools


def _example_call(key, command):
    return dict(id=key, type="function", function=dict(name="shell", arguments=json.dumps({"command": command})))


def _example_turn(key, command, exit_code, stdout, *, note=""):
    observation = dict(command=command, exit_code=exit_code, stdout=stdout, stderr="")
    return [
        dict(role="assistant", content=note, tool_calls=[_example_call(key, command)]),
        dict(role="tool", name="shell", tool_call_id=key, content=json.dumps(observation, ensure_ascii=False)),
    ]


def examples(*, compare=False):
    """Earlier terminal observations projected onto action IDs, without rerunning commands."""
    simultaneous = [_example_call("demo_pair_1", "assemble"), _example_call("demo_pair_2", "measure")]
    rejection = json.dumps(dict(error="本轮提交多项，没有执行，请拆开。", exit_code=None), ensure_ascii=False)
    return [
        dict(role="user", content="重试配置有问题，请查明并修复。"),
        *_example_turn("demo_retry_1", "check_retry", 1, "Retry limit expected 3, got 2\n"),
        *_example_turn("demo_retry_2", "set_limit_3", 0, "Updated limit.txt to 3\n"),
        *_example_turn("demo_retry_3", "check_retry", 0, "Retry limit expected 3, got 3\n"),
        dict(role="assistant", content="我把 limit.txt 中的重试上限从 2 调到检查要求的 3。"
             "重跑原检查后，实际值与预期相符，退出码从 1 变为 0。"),
        dict(role="user", content="目录中有 staging 字样吗？实际区域是什么？"),
        *_example_turn("demo_catalog_1", "search_staging", 1, ""),
        *_example_turn("demo_catalog_2", "search_region", 0, "2:region=west-2\n"),
        dict(role="assistant", content="在 catalog.ini 中搜索 staging 没有匹配，退出码为 1，"
             "标准错误为空。搜索 region 返回了第 2 行，区域是 west-2。"),
        dict(role="user", content="请把部件拼成一份清单，再量出成品的字符数。"),
        dict(role="assistant", content="", tool_calls=simultaneous),
        *(dict(role="tool", name="shell", tool_call_id=call["id"], content=rejection) for call in simultaneous),
        *_example_turn("demo_bundle_1", "assemble", 0, "Wrote bundle.txt\n",
                       note="两项都没有执行。测量依赖拼接结果，先单独拼接。"),
        *_example_turn("demo_bundle_2", "measure", 0, "Bundle characters: 14\n",
                       note="已经生成 bundle.txt，现在测量这份成品。"),
        dict(role="assistant", content="已生成 bundle.txt，测得成品共 14 个字符。"),
    ] + (_comparison_example() if compare else [])


def _comparison_example():
    return [
        dict(role="user", content="同名商品价格互相覆盖的补丁已经写入，请核对并举例说明影响。"),
        *_example_turn("demo_price_1", "test", 0, "Tests: 4, failures=0, errors=0\n",
                       note="改动已写入，先跑回归。"),
        *_example_turn("demo_price_2", "compare", 0,
                       "input red/A=8, blue/A=3\noriginal red/A=3, blue/A=3\ncurrent red/A=8, blue/A=3\n",
                       note="测试通过能说明新行为符合用例，旧版具体影响哪件商品还要看同一输入的实际差异。"),
        dict(role="assistant", content="修复后四项测试通过。以同名商品 A 为例，旧版把红色款的 8 覆盖成了 3，"
             "蓝色款仍是 3。修复后红色款恢复为 8，蓝色款保持不变。"),
    ]
