"""Close reading of a line and its own 小象."""

import re
from random import Random

from ...domain.zhouyi import Hexagram, Yao
from .records import Turn, polarity, position_label, study_record, trigram_pair


def _parallel(hexagram: Hexagram, line: Yao, rng: Random) -> Turn:
    position = line.position
    other = hexagram.lines[(position + 2) % 6]
    upper = position > 3
    here, there = ("上", "下") if upper else ("下", "上")
    slot = ("最下面", "中间", "最上面")[(position - 1) % 3]
    return rng.choice(
        [
            (
                f"{line.name}在{here}卦，{there}卦同一位置怎么写？",
                f"在{there}卦的{slot}，对应{position_label(other.position)}。\n{other.quote}",
            ),
            (
                f"把{line.name}和{other.name}按自下而上的顺序排一下，原话都留着。",
                "\n".join(
                    candidate.quote
                    for candidate in sorted((line, other), key=lambda candidate: candidate.position)
                ),
            ),
            (
                f"跟{other.name}比，{line.name}的阴阳一样吗？",
                f"{line.name}是{polarity(hexagram, position)}爻，{other.name}是{polarity(hexagram, other.position)}爻，"
                + (
                    "两爻相同。"
                    if polarity(hexagram, position) == polarity(hexagram, other.position)
                    else "一阴一阳。"
                ),
            ),
        ]
    )


def close_reading(hexagram: Hexagram, line: Yao, rng: Random) -> dict:
    xiang, start, end = hexagram.xiang(line.position)
    position, name = line.position, line.name
    title = f"《{hexagram.name}》"
    first_name, second_name = rng.sample((name, hexagram.lines[position % 6].name), 2)
    read_line = rng.choice(
        [
            (f"{title}{name}原文怎么说？", line.quote),
            (f"{title}从下往上数，{position_label(position)}是哪句？", line.quote),
            (
                f"“{line.text}”在{title}里是{first_name}还是{second_name}？",
                f"是自下而上的{position_label(position)}。\n{line.quote}",
            ),
            (
                f"{hexagram.symbol} 的{position_label(position)}我没记全，能帮我对一下吗？",
                f"这是{hexagram.title}的{name}。\n{line.quote}",
            ),
            (f"我在读{title}。{name}只要爻辞，别带《象》。", line.quote),
        ]
    )
    read_xiang = rng.choice(
        [
            (f"《象》怎么说{name}？", xiang),
            (
                rng.choice(["这句对应的小象呢？", f"想看{title}{name}的小象。", f"{name}在《象》里怎么讲？"]),
                xiang,
            ),
            (f"再把{title}这一爻的《象》补上，按原字。", xiang),
            (f"想对着读。{name}的爻辞和小象能分开列吗？", f"{line.quote}\n小象：{xiang}"),
        ]
    )
    options = [
        [read_line, read_xiang],
        [
            (f"{title}小象里的“{xiang}”对应哪一爻？", f"对应{name}，从下数是{position_label(position)}。"),
            (
                rng.choice(
                    [
                        f"那{name}本身是怎么写的？",
                        f"给一下{title}的{position_label(position)}原文。",
                        "那经文原句呢？",
                        f"{name}的爻辞也贴一下吧。",
                        f"接着查{title}{name}，只看爻辞。",
                    ]
                ),
                line.quote,
            ),
        ],
        [
            (
                f"《周易》里{title}的{name}在上卦还是下卦？",
                f"{trigram_pair(hexagram)}，{name}是从下数的{position_label(position)}，在{'下' if position <= 3 else '上'}卦。",
            ),
            (f"那把{name}的经文和小象分开给我看。", f"{line.quote}\n小象：{xiang}"),
        ],
    ]
    # A partial quotation is a useful cue only when it identifies one line.
    first = re.split(r"[，。、；]", line.text, maxsplit=1)[0]
    if (
        2 <= len(first) < len(line.text) - 1
        and sum(first in candidate.text for candidate in hexagram.lines) == 1
    ):
        options.append([(f"{title}里有一句“{first}”，后面忘了。整爻怎么背？", line.quote), read_xiang])
    turns = rng.choice(options)
    if rng.random() < 0.5:
        turns.append(_parallel(hexagram, line, rng))
    if rng.random() < 0.24:
        neighbor = hexagram.lines[position] if position < 6 else hexagram.lines[-2]
        direction = "上一爻" if position == 6 else "下一爻"
        turns.append(
            (
                f"再看{name}的{direction}，爻辞和小象都要。",
                f"{neighbor.quote}\n小象：{hexagram.xiang(neighbor.position)[0]}",
            )
        )
    return study_record(
        "close_reading",
        f"{hexagram.number:02}-{position}",
        turns,
        gua=hexagram.number,
        position=position,
        start=line.start,
        end=line.end,
        xiang_start=start,
        xiang_end=end,
    )
