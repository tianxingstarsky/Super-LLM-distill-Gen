"""Independent maintenance lessons for the author of a sandbox module."""
import json

from .cli_practice import SYSTEM as PRACTICE_SYSTEM, VERSION as PRACTICE_VERSION

VERSION = f"cli-maintenance/1+{PRACTICE_VERSION}"
SYSTEM = PRACTICE_SYSTEM + (
    "写给下一位接手的人。沿用项目约定，让命名说明含义，注释交代容易误改的原因。"
    "让同一条业务规则只在一处定义，按实际需要拆分。保留与任务无关的行为和调用方式。"
    "在本题环境中完成修改和复测。交付时核对自己的解释有没有超出证据。"
)


def _operation(identifier, name, arguments, observation):
    call = dict(id=identifier, type="function", function=dict(name=name, arguments=json.dumps(arguments)))
    return [
        dict(role="assistant", content="", tool_calls=[call]),
        dict(role="tool", name=name, tool_call_id=identifier, content=json.dumps(observation)),
    ]


def _door_repair():
    """Projected observations from a separate Docker exercise. No code is executed on import."""
    return [
        dict(role="user", content="门牌只该去掉开头的一次 rm:，现在有些名字缺字了。帮我修好。"),
        *_operation("door_src", "shell", {"command": "inspect"}, dict(
            command="inspect", exit_code=0, stderr="",
            stdout='door.py\n  1  def label(code):\n  2      return code.lstrip("rm:")\n'
                   'test_module.py \n    def test_prefix(self):\n        self.assertEqual(self.label("rm:rose"), "rose")\n\n'
                   '    def test_plain(self):\n        self.assertEqual(self.label("moss"), "moss")\n\n'
                   '    def test_once(self):\n        self.assertEqual(self.label("rm:rm:42"), "rm:42")\n\n'
                   '    def test_inside(self):\n        self.assertEqual(self.label("A-rm:4"), "A-rm:4")\n\n')),
        *_operation("door_before", "shell", {"command": "test"}, dict(
            command="test", exit_code=1, stderr="",
            stdout="FAIL test_once AssertionError: '42' != 'rm:42'\n"
                   "FAIL test_plain AssertionError: 'oss' != 'moss'\n"
                   "FAIL test_prefix AssertionError: 'ose' != 'rose'\nTests: 4, failures=3, errors=0\n")),
        *_operation("door_edit", "edit_code", {"source": 'def label(code):\n    return code.removeprefix("rm:")\n'},
                    dict(module="door.py", status="staged_not_tested")),
        *_operation("door_after", "shell", {"command": "test"}, dict(
            command="test", exit_code=0, stdout="Tests: 4, failures=0, errors=0\n", stderr="",
            comparison=dict(command="compare", exit_code=0, stderr="",
                            stdout="input ('rm:rose',)\noriginal ose\ncurrent rose\n"
                                   "input ('moss',)\noriginal oss\ncurrent moss\n"
                                   "input ('A-rm:4',)\noriginal A-rm:4\ncurrent A-rm:4\n"))),
        dict(role="assistant", content="修好了。lstrip 把参数当成可连续移除的字符集合，连 moss 开头的 m 也被去掉了。"
             "改用 removeprefix 后，rm:rose 得到 rose，moss 保持原样。四项测试从三项失败到全部通过。"),
        dict(role="user", content="那名字中间带 rm: 以前也会受影响吗？"),
        dict(role="assistant", content="不会。旧逻辑只从左端移除字符，遇到 A 就停了。实测 A-rm:4 在改前改后都保留完整。"),
    ]


def revision_example(selection):
    """A teaching reconstruction. The previous execution history is kept out of new runs."""
    return [
        dict(role="user", content="另一项已结束的练习。需求如下。\n" + "\n".join(selection["goals"])),
        dict(role="assistant", content=selection["before"]),
        dict(role="user", content="保持已支持的调用方式和行为，再检查维护成本和多余的工作，给出修订后的代码与说明。"),
        dict(role="assistant", content=selection["after"] + "\n\n" + selection["answer"]),
    ]


def examples():
    """Only the author receives these dialogues. Each call creates new messages."""
    return [
        dict(role="user", content="评一下这个按分钟计费的函数。def fee(t, rate): return (t + 59) // 60 * rate。t 是非负整数秒。"),
        dict(role="assistant", content="计费规则是未满一分钟按一分钟算。保留参数名，给中间量起名就能让规则更清楚。"
             "\ndef fee(t, rate):\n    # 不足一分钟的部分按整分钟计费。\n    billable_minutes = (t + 59) // 60\n"
             "    return billable_minutes * rate"),
        dict(role="user", content="为什么不把 t 也改成 seconds？"),
        dict(role="assistant", content="改名会让 fee(t=60, rate=2) 这样的旧调用失效。确认调用方之前，先在函数内说明单位。"),
        dict(role="user", content="现在两处都写了 angle % 360，把角度转成非负度数。要上策略类吗？"),
        dict(role="assistant", content="如果两处都是同一种方位角，提取 def bearing_degrees(angle): return angle % 360 即可。"),
        dict(role="user", content="另一处是方向盘旋转记录，向左为负，要保留圈数。"),
        dict(role="assistant", content="那就不能共用这个规则。左转 450 度的记录要保留 -450，方位角才折算为 270 度。"
             "保留方位角处的取模，去掉旋转记录处的取模。只有一处需要归一化，无需增加策略类。"),
        *_door_repair(),
    ]
