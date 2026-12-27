"""Replay the original branch request and layout for saved version 1 recipes.

Keep random draws and prompt text stable so existing model checkpoints match.
Only old recipes use the first-turn formatting in this module.
"""

from collections.abc import Iterator
from dataclasses import asdict
from random import Random

from ...domain.zhouyi import Zhouyi
from ...domain.zhouyi.fiction import SCENES, STYLES, draw_profile
from ..custom_branches import BranchChat

_SYSTEM = """写一小段有来有回的《周易》咨询。q 是来访者本人，a 是懂古文、善于倾听的解读者。像两个人在手机上聊一件具体的小事，短问短答，自然随性。
第一问开头的个人信息、占得的卦和第一答开头的原文都已另行排印。这里只写接下来的对话。q1 直接说事情，a1 抓住爻辞里的一个词或意象，换成生活中的比喻，引出具体建议。后续每一问都带来一点变化，答话也随之调整。
贴近对方说过的事，把象征和现实依据分清。没有确定的预言，不作生辰推断，不另外排卦或引别的经文。只讨论给出的爻辞。最后要有实在的回应。
对话节奏示例（另一个主题）：
q1：读书会只来了三个人，还要继续吗
a1：水要从井里汲上来才解渴。先看看这三个人读完带走了什么，比数椅子更有用。
q2：他们倒是聊得挺开心，但场地贵啊
a2：那值得保留的是一起读书的时间。下次先借个小会议室，或者约在图书馆，省下场租再看看大家愿不愿意固定来。"""


def _intro(profile: dict, rng: Random) -> str:
    return rng.choice(
        (
            "我叫{name}，{birth}生在{birthplace}。人在{location}，现在是{now}。",
            "{now}，{location}。{name}，{birthplace}出生，生辰是{birth}。",
            "我在{location}，看了下时间是{now}。叫我{name}就好，我是{birth}在{birthplace}出生的。",
            "姓名 {name} / 出生 {birth} {birthplace} / 起卦 {now} {location}\n",
            "先把情况说一下，我是{name}，出生地{birthplace}，公历{birth}。问这事的时候在{location}，{now}。",
        )
    ).format(**profile)


def _opening(prefix: str, draw: str, question: str, order: int) -> str:
    # Keep formatting randomization independent of character and hexagram draws.
    if order == 0:
        return prefix + draw + question
    if order == 1:
        return prefix + question + "\n" + draw
    return question + "\n" + prefix.removeprefix("先把情况说一下，") + draw


def applications(book: Zhouyi, seed: int, count: int, chat: BranchChat) -> Iterator[dict]:
    """Version 1 drew two permutations of the hexagrams with distinct moving lines."""
    if not 0 <= count <= min(2 * len(book.gua), len(SCENES)):
        raise ValueError("application_count_out_of_range")
    rng = Random(seed)
    layout = Random(f"zhouyi-layout:{seed}")
    scenes = rng.sample(SCENES, len(SCENES))
    deck = [number for _ in range(2) for number in rng.sample(range(1, 65), 64)]
    moving = {number: rng.sample(range(1, 7), 2) for number in range(1, 65)}
    for index, scene in enumerate(scenes[:count]):
        hexagram = book.get(deck[index])
        position = moving[hexagram.number][index // 64]
        line = hexagram.line(position)
        changed_hexagram = book.changed(hexagram.number, position)
        person = asdict(draw_profile(rng))
        prefix = _intro(person, rng)
        draw = rng.choice(
            (
                "我起到{hexagram}卦，{line_name}动。",
                "这次是{hexagram}卦，只动了{line_name}。",
                "占得{hexagram}，动爻是{line_name}。",
            )
        ).format(hexagram="《否》" if hexagram.name == "否" else hexagram.name, line_name=line.name)
        changed_name = "《否》" if changed_hexagram.name == "否" else changed_hexagram.name
        lead = rng.choice(
            (
                f"《{hexagram.name}》{line.quote}这一爻变后是{changed_name}卦。",
                f"{hexagram.name}之{changed_hexagram.name}。{line.quote}",
                f"单看动爻，《{hexagram.name}》{line.quote}变卦是{changed_name}。",
                f"从{hexagram.name}变到{changed_hexagram.name}，先读《{hexagram.name}》的爻辞。{line.quote}",
            )
        )
        turns = rng.choice((2, 3, 3, 4))
        brief = (
            f"写{turns}轮。事情是{scene}。来访者{rng.choice(STYLES)}。"
            f"这一爻的原文是《{hexagram.name}》{line.quote}。从生活事件开始聊，不用自我介绍。"
        )
        key = f"case-{index + 1:03}"
        messages = chat(key, _SYSTEM, brief, turns)
        messages[0]["content"] = _opening(prefix, draw, messages[0]["content"], layout.randrange(3))
        messages[1]["content"] = lead + messages[1]["content"]
        yield {
            "id": key,
            "branch": "consultation",
            "messages": messages,
            "metadata": {
                "fictional": True,
                "profile": person,
                "scene": scene,
                "hexagram": hexagram.number,
                "position": position,
                "changed": changed_hexagram.number,
                "start": line.start,
                "end": line.end,
            },
        }
