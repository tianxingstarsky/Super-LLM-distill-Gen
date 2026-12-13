"""Opt-in author demonstrations. Do not put prior results in a judge's context."""

VERSION = "1.0.0"


def visual_memory_dialogue(selection):
    return [
        {"role": "user", "content": "以往的返修中，有哪些可以在新作品上重新核实的方法？"},
        {"role": "assistant", "content": "以下是待验证的经验。旧作品的数值不代表新作品，"
         "我会结合当前委托、源文件、实渲图与实测数据决定是否适用。\n" + selection["text"]},
    ]
