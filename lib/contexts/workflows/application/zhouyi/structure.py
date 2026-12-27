"""Single-line changes and comparisons of hexagram structure."""

from random import Random

from ...domain.zhouyi import Hexagram, Yao, Zhouyi
from .records import polarity, position_label, study_record, trigram_pair


def line_change(book: Zhouyi, hexagram: Hexagram, line: Yao, rng: Random) -> dict:
    position = line.position
    other = book.changed(hexagram.number, position)
    changed_line = other.line(position)
    before_name, after_name = f"《{hexagram.name}》", f"《{other.name}》"
    label = position_label(position)
    old_polarity, new_polarity = polarity(hexagram, position), polarity(other, position)
    moving, stable = ("下", "上") if position <= 3 else ("上", "下")
    original_trigram, changed_trigram, fixed_trigram = (
        (hexagram.lower, other.lower, hexagram.upper)
        if position <= 3
        else (hexagram.upper, other.upper, hexagram.lower)
    )
    opening = rng.choice(
        [
            (
                f"{before_name}{line.name}动，之卦是什么？",
                f"{after_name}，{other.symbol}{trigram_pair(other)}。",
            ),
            (
                f"{hexagram.symbol}只变{label}，本卦和变卦分别叫什么？",
                f"本卦是{hexagram.title}，变后是{other.title}。",
            ),
            (
                f"我画的是{trigram_pair(hexagram)}，从下数第{position}爻换个阴阳，得到哪一卦？",
                f"原来是{before_name}，{line.name}由{old_polarity}变{new_polarity}，得到{other.symbol}{after_name}。",
            ),
            (
                f"从{before_name}变成{after_name}只动一爻就够吗？",
                f"够。只要把{line.name}由{old_polarity}改成{new_polarity}，其余五爻不动。",
            ),
            (
                f"想从{before_name}变到{after_name}，要改哪一爻？",
                f"从下往上数的{label}，也就是{before_name}的{line.name}。",
            ),
            (
                f"按《周易》的卦序，第{hexagram.number}卦{line.name}动以后是第几卦？",
                f"{before_name}变成{after_name}，是第{other.number}卦。",
            ),
        ]
    )
    verify = rng.choice(
        [
            (
                f"怎么从上下卦看出是{after_name}？",
                f"{before_name}是{trigram_pair(hexagram)}。{line.name}在{moving}卦，爻由{old_polarity}变{new_polarity}，"
                f"{moving}卦由{original_trigram}变{changed_trigram}，{stable}卦仍是{fixed_trigram}。合起来就是{trigram_pair(other)}的{after_name}。",
            ),
            (
                rng.choice(
                    [
                        f"我自己画一遍，{line.name}动的是内卦还是外卦？另一半留什么？",
                        f"要画成{after_name}，我该重画{before_name}的上半还是下半？",
                        f"{before_name}这里是把{original_trigram}换掉吗？另一半怎么画？",
                    ]
                ),
                f"动{'内' if position <= 3 else '外'}卦。从下数，{label}在{moving}卦的"
                f"{('最下方', '中间', '最上方')[(position - 1) % 3]}，{original_trigram}改成{changed_trigram}。{stable}卦保留{fixed_trigram}。",
            ),
            (
                rng.choice(
                    [
                        f"我把{before_name}的爻画乱了。两个卦都从下往上列一下阴阳吧。",
                        f"从下往上读，变成{after_name}前后六爻分别是什么？",
                        "能按自下而上的顺序，把两卦六爻的阴阳列出来让我核对吗？",
                        f"想对照{hexagram.symbol}和{other.symbol}。初爻开始依次报阴阳就好。",
                    ]
                ),
                f"{before_name}：{'、'.join(polarity(hexagram, rank) for rank in range(1, 7))}。\n"
                f"{after_name}：{'、'.join(polarity(other, rank) for rank in range(1, 7))}。\n"
                f"只有{label}由{old_polarity}变{new_polarity}。",
            ),
            (
                rng.choice(
                    [
                        f"我容易把上下反过来。{before_name}和{after_name}各是什么组合？",
                        f"{line.name}一变，内外卦怎么变？",
                        f"能把{before_name}变之前和之后的上下卦都标出来吗？",
                    ]
                ),
                f"{before_name}是{trigram_pair(hexagram)}，{after_name}是{trigram_pair(other)}。"
                f"换的是{moving}卦，{stable}卦的{fixed_trigram}一直没动。",
            ),
        ]
    )
    turns = [opening, verify]
    if rng.random() < 0.64:
        turns.append(
            rng.choice(
                [
                    (
                        f"变了以后，原来{line.name}的那一位叫什么？原句也给我。",
                        f"{after_name}的{changed_line.name}。\n{changed_line.quote}",
                    ),
                    (
                        f"想把两边{label}的爻辞并排对一下。",
                        f"{before_name}{line.quote}\n{after_name}{changed_line.quote}",
                    ),
                    (
                        f"如果从{after_name}倒着变回去，要动哪一爻？",
                        f"动{changed_line.name}，{label}从{new_polarity}变回{old_polarity}，便是{hexagram.symbol}{before_name}。",
                    ),
                    (f"{after_name}的卦辞呢？只引经文。", other.judgment),
                ]
            )
        )
    return study_record(
        "line_change",
        f"{hexagram.number:02}-{position}",
        turns,
        gua=hexagram.number,
        position=position,
        changed_gua=other.number,
        start=line.start,
        end=line.end,
        changed_start=changed_line.start,
        changed_end=changed_line.end,
    )


def compare(hexagram: Hexagram, other: Hexagram, rng: Random) -> dict:
    left, right = f"《{hexagram.name}》", f"《{other.name}》"
    differing = hexagram.differing_positions(other)
    turns = [
        rng.choice(
            [
                (
                    f"《周易》里{left}和{right}的上下卦怎么区分？",
                    f"{hexagram.symbol}{left}是{trigram_pair(hexagram)}，{other.symbol}{right}是{trigram_pair(other)}。",
                ),
                (
                    f"给{hexagram.symbol}和{other.symbol}标一下卦名和内外卦。",
                    f"{hexagram.symbol}{left}内{hexagram.lower}外{hexagram.upper}，{other.symbol}{right}内{other.lower}外{other.upper}。",
                ),
                (
                    f"{trigram_pair(hexagram)}和{trigram_pair(other)}各是哪一卦？",
                    f"前者是{hexagram.title}，后者是{other.title}。",
                ),
            ]
        ),
        (
            rng.choice(
                [
                    f"从{left}到{right}，逐爻比有几处不同？能指出来吗？",
                    f"如果从{hexagram.symbol}出发，哪些位置得反转阴阳才能变成{other.symbol}？",
                    f"拿{left}作对照，另一个卦哪些爻跟它不一样？",
                    "按爻位比较，阴阳有几处不同？能指出来吗？",
                ]
            ),
            f"共{len(differing)}处。从下往上看，"
            + "、".join(position_label(rank) for rank in differing)
            + "的阴阳不同。",
        ),
    ]
    if rng.random() < 0.5:
        position = rng.choice(differing)
        turns.append(
            (
                f"具体看{position_label(position)}，两边各怎么写？",
                f"{left}{hexagram.line(position).quote}\n{right}{other.line(position).quote}",
            )
        )
    return study_record(
        "structure",
        f"{hexagram.number:02}-{other.number:02}",
        turns,
        gua=hexagram.number,
        compared_gua=other.number,
        differing_positions=differing,
    )
