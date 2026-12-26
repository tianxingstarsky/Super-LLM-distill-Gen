"""Grounded study dialogues for the received Zhouyi. No oracle or interpretive claims."""
from __future__ import annotations

from hashlib import sha256
from random import Random
import re

from ..domain.zhouyi import Hexagram, Zhouyi


def _record(branch, key, turns, **metadata):
    messages = [{"role": role, "content": content} for pair in turns
                for role, content in zip(("user", "assistant"), pair, strict=True)]
    return {"id": f"zhouyi-{branch}-{key}", "branch": branch,
            "messages": messages, "metadata": metadata}


def _recitation(book, chapter, index, rng):
    # Include the book title once. Concatenating these final answers in order
    # must reproduce the complete source, including spaces and line endings.
    text = (book.preamble if index == 1 else "") + chapter.text
    title = chapter.title
    if isinstance(chapter, Hexagram):
        line = rng.choice(chapter.lines)
        opening = rng.choice([
            (f"《周易》里“{line.quote}”出自哪一卦？", f"出自{title}。"),
            (f"我抄到{chapter.lower}下{chapter.upper}上，这是哪一卦？",
             f"是{chapter.symbol}，篇名为{title}。"),
            (f"《周易》第{index}卦叫什么？卦辞也带上。",
             f"{title}。卦辞是“{chapter.judgment}”"),
            (f"查一下{chapter.symbol}在《周易》里的篇名和位置。", f"{title}，排第{index}。"),
        ])
    else:
        cue = chapter.text.splitlines()[1].split("。")[0]
        opening = (f"《周易》哪一篇开头是“{cue}”？", f"是{title}。")
    request = rng.choice([
        f"把{title}整篇背一遍，连篇名一起。",
        f"我想通读{title}，只贴原文，篇名也留着。",
        "这篇从标题起完整抄给我，保留原来的字形和标点。",
        f"接下来默写{title}全文。不要另加注解。",
        "整篇呢？从篇名开始，照录就好。",
        f"做个背诵底本，给我带篇名的{title}全文。",
    ])
    if index == 1 and book.preamble:
        request = "把卷首书名和乾卦全章一起背出来，连经带传，照原文就好。"
    return _record("recitation", f"{index:02}", [opening, (request, text)],
                   chapter=title, chapter_index=index, start=chapter.end - len(text), end=chapter.end,
                   sha256=sha256(text.encode("utf-8")).hexdigest())


def _xiang(gua, line):
    """Locate the line's own 小象 in this edition, which prints 乾's as one paragraph."""
    if gua.number == 1:
        paragraph = gua.text.split("《象》曰：", 1)[1].splitlines()[0]
        sentences = re.findall(r"[^。]+。", paragraph)
        if len(sentences) != 8:  # 大象, six lines, 用九
            raise ValueError("unexpected_qian_xiang")
        body = sentences[line.position]
        start = gua.start + gua.text.index(body, gua.text.index("《象》曰："))
    else:
        match = re.compile(r"\s*《象》曰：([^\r\n]+)").match(gua.text, line.end - gua.start)
        if not match:
            raise ValueError(f"missing_xiang:{gua.name}:{line.name}")
        body = match[1]
        start = gua.start + match.start(1)
    return body, start, start + len(body)


def _position(n):
    return f"第{'一二三四五六'[n - 1]}爻"


def _pair(gua):
    return f"{gua.lower}下{gua.upper}上"


def _polarity(gua, n):
    return "阳" if gua.polarities[n - 1] == "九" else "阴"


def _parallel(gua, line, rng):
    n = line.position
    other = gua.lines[(n + 2) % 6]
    upper = n > 3
    here, there = ("上", "下") if upper else ("下", "上")
    slot = ("最下面", "中间", "最上面")[(n - 1) % 3]
    return rng.choice([
        (f"{line.name}在{here}卦，{there}卦同一位置怎么写？",
         f"在{there}卦的{slot}，对应{_position(other.position)}。\n{other.quote}"),
        (f"把{line.name}和{other.name}按自下而上的顺序排一下，原话都留着。",
         "\n".join(l.quote for l in sorted((line, other), key=lambda l: l.position))),
        (f"跟{other.name}比，{line.name}的阴阳一样吗？",
         f"{line.name}是{_polarity(gua, n)}爻，{other.name}是{_polarity(gua, other.position)}爻，"
         + ("两爻相同。" if _polarity(gua, n) == _polarity(gua, other.position) else "一阴一阳。")),
    ])


def _close_reading(gua, line, rng):
    x, start, end = _xiang(gua, line)
    n, name = line.position, line.name
    ref = f"《{gua.name}》"
    a, b = rng.sample((name, gua.lines[n % 6].name), 2)
    read = rng.choice([
        (f"{ref}{name}原文怎么说？", line.quote),
        (f"{ref}从下往上数，{_position(n)}是哪句？", line.quote),
        (f"“{line.text}”在{ref}里是{a}还是{b}？",
         f"是自下而上的{_position(n)}。\n{line.quote}"),
        (f"{gua.symbol} 的{_position(n)}我没记全，能帮我对一下吗？",
         f"这是{gua.title}的{name}。\n{line.quote}"),
        (f"我在读{ref}。{name}只要爻辞，别带《象》。", line.quote),
    ])
    explain = rng.choice([
        (f"《象》怎么说{name}？", x),
        (rng.choice(["这句对应的小象呢？", f"想看{ref}{name}的小象。", f"{name}在《象》里怎么讲？"]), x),
        (f"再把{ref}这一爻的《象》补上，按原字。", x),
        (f"想对着读。{name}的爻辞和小象能分开列吗？", f"{line.quote}\n小象：{x}"),
    ])
    options = [
        [read, explain],
        [(f"{ref}小象里的“{x}”对应哪一爻？", f"对应{name}，从下数是{_position(n)}。"),
         (rng.choice([f"那{name}本身是怎么写的？", f"给一下{ref}的{_position(n)}原文。",
                      "那经文原句呢？", f"{name}的爻辞也贴一下吧。", f"接着查{ref}{name}，只看爻辞。"]), line.quote)],
        [(f"《周易》里{ref}的{name}在上卦还是下卦？",
          f"{_pair(gua)}，{name}是从下数的{_position(n)}，在{'下' if n <= 3 else '上'}卦。"),
         (f"那把{name}的经文和小象分开给我看。", f"{line.quote}\n小象：{x}")],
    ]
    # A partial quotation is a useful cue only when it identifies one line.
    first = re.split(r"[，。、；]", line.text, 1)[0]
    if 2 <= len(first) < len(line.text) - 1 and sum(first in l.text for l in gua.lines) == 1:
        options.append([(f"{ref}里有一句“{first}”，后面忘了。整爻怎么背？", line.quote), explain])
    turns = rng.choice(options)
    if rng.random() < 0.5:
        turns.append(_parallel(gua, line, rng))
    if rng.random() < 0.24:
        neighbor = gua.lines[n] if n < 6 else gua.lines[-2]
        direction = "上一爻" if n == 6 else "下一爻"
        turns.append((f"再看{name}的{direction}，爻辞和小象都要。",
                      f"{neighbor.quote}\n小象：{_xiang(gua, neighbor)[0]}"))
    return _record("close_reading", f"{gua.number:02}-{n}", turns,
                   gua=gua.number, position=n, start=line.start, end=line.end,
                   xiang_start=start, xiang_end=end)


def _change(book, gua, line, rng):
    n = line.position
    other = book.changed(gua.number, n)
    after = other.lines[n - 1]
    before_name, after_name = f"《{gua.name}》", f"《{other.name}》"
    position = _position(n)
    before, now = _polarity(gua, n), _polarity(other, n)
    moving, stable = ("下", "上") if n <= 3 else ("上", "下")
    old, new, fixed = ((gua.lower, other.lower, gua.upper) if n <= 3 else (gua.upper, other.upper, gua.lower))
    opening = rng.choice([
        (f"{before_name}{line.name}动，之卦是什么？", f"{after_name}，{other.symbol}{_pair(other)}。"),
        (f"{gua.symbol}只变{position}，本卦和变卦分别叫什么？",
         f"本卦是{gua.title}，变后是{other.title}。"),
        (f"我画的是{_pair(gua)}，从下数第{n}爻换个阴阳，得到哪一卦？",
         f"原来是{before_name}，{line.name}由{before}变{now}，得到{other.symbol}{after_name}。"),
        (f"从{before_name}变成{after_name}只动一爻就够吗？",
         f"够。只要把{line.name}由{before}改成{now}，其余五爻不动。"),
        (f"想从{before_name}变到{after_name}，要改哪一爻？",
         f"从下往上数的{position}，也就是{before_name}的{line.name}。"),
        (f"按《周易》的卦序，第{gua.number}卦{line.name}动以后是第几卦？",
         f"{before_name}变成{after_name}，是第{other.number}卦。"),
    ])
    verify = rng.choice([
        (f"怎么从上下卦看出是{after_name}？",
         f"{before_name}是{_pair(gua)}。{line.name}在{moving}卦，爻由{before}变{now}，"
         f"{moving}卦由{old}变{new}，{stable}卦仍是{fixed}。合起来就是{_pair(other)}的{after_name}。"),
        (rng.choice([f"我自己画一遍，{line.name}动的是内卦还是外卦？另一半留什么？",
                     f"要画成{after_name}，我该重画{before_name}的上半还是下半？",
                     f"{before_name}这里是把{old}换掉吗？另一半怎么画？"]),
         f"动{'内' if n <= 3 else '外'}卦。从下数，{position}在{moving}卦的"
         f"{('最下方', '中间', '最上方')[(n - 1) % 3]}，{old}改成{new}。{stable}卦保留{fixed}。"),
        (rng.choice([f"我把{before_name}的爻画乱了。两个卦都从下往上列一下阴阳吧。",
                     f"从下往上读，变成{after_name}前后六爻分别是什么？",
                     "能按自下而上的顺序，把两卦六爻的阴阳列出来让我核对吗？",
                     f"想对照{gua.symbol}和{other.symbol}。初爻开始依次报阴阳就好。"]),
         f"{before_name}：{'、'.join(_polarity(gua, i) for i in range(1, 7))}。\n"
         f"{after_name}：{'、'.join(_polarity(other, i) for i in range(1, 7))}。\n"
         f"只有{position}由{before}变{now}。"),
        (rng.choice([f"我容易把上下反过来。{before_name}和{after_name}各是什么组合？",
                     f"{line.name}一变，内外卦怎么变？",
                     f"能把{before_name}变之前和之后的上下卦都标出来吗？"]),
         f"{before_name}是{_pair(gua)}，{after_name}是{_pair(other)}。"
         f"换的是{moving}卦，{stable}卦的{fixed}一直没动。"),
    ])
    turns = [opening, verify]
    if rng.random() < 0.64:
        turns.append(rng.choice([
            (f"变了以后，原来{line.name}的那一位叫什么？原句也给我。",
             f"{after_name}的{after.name}。\n{after.quote}"),
            (f"想把两边{position}的爻辞并排对一下。",
             f"{before_name}{line.quote}\n{after_name}{after.quote}"),
            (f"如果从{after_name}倒着变回去，要动哪一爻？",
             f"动{after.name}，{position}从{now}变回{before}，便是{gua.symbol}{before_name}。"),
            (f"{after_name}的卦辞呢？只引经文。", other.judgment),
        ]))
    return _record("line_change", f"{gua.number:02}-{n}", turns,
                   gua=gua.number, position=n, changed_gua=other.number,
                   start=line.start, end=line.end, changed_start=after.start, changed_end=after.end)


def _compare(gua, other, rng):
    left, right = f"《{gua.name}》", f"《{other.name}》"
    differing = [n for n in range(1, 7) if gua.polarities[n - 1] != other.polarities[n - 1]]
    turns = [rng.choice([
        (f"《周易》里{left}和{right}的上下卦怎么区分？",
         f"{gua.symbol}{left}是{_pair(gua)}，{other.symbol}{right}是{_pair(other)}。"),
        (f"给{gua.symbol}和{other.symbol}标一下卦名和内外卦。",
         f"{gua.symbol}{left}内{gua.lower}外{gua.upper}，{other.symbol}{right}内{other.lower}外{other.upper}。"),
        (f"{_pair(gua)}和{_pair(other)}各是哪一卦？", f"前者是{gua.title}，后者是{other.title}。"),
    ]), (rng.choice([f"从{left}到{right}，逐爻比有几处不同？能指出来吗？",
                     f"如果从{gua.symbol}出发，哪些位置得反转阴阳才能变成{other.symbol}？",
                     f"拿{left}作对照，另一个卦哪些爻跟它不一样？",
                     "按爻位比较，阴阳有几处不同？能指出来吗？"]),
         f"共{len(differing)}处。从下往上看，" + "、".join(_position(i) for i in differing) + "的阴阳不同。")]
    if rng.random() < 0.5:
        n = rng.choice(differing)
        turns.append((f"具体看{_position(n)}，两边各怎么写？",
                      f"{left}{gua.lines[n - 1].quote}\n{right}{other.lines[n - 1].quote}"))
    return _record("structure", f"{gua.number:02}-{other.number:02}", turns,
                   gua=gua.number, compared_gua=other.number, differing_positions=differing)


def _recitation_prompts(rows, ask):
    """Model authors only the follow-up. Never put generated text in a quoted answer."""
    system = (
        "你正在跟人读《周易》。每行给你一段独立对话中对方刚说的话。以读者身份自然地接着问，"
        "想拿到刚才说的这一整篇的原文，带篇名，保留原字。问法可以随口、简练或说明用途。"
        "用「这篇」或「这一章」指代刚刚聊到的篇章，不另写卦名、篇名、爻名或编号。"
        "只提出索取完整原文的请求，不加解读、注释、翻译、排版等要求。"
        "每行写一句追问，行首保留输入的数字和竖线，逐行对应。"
    )
    for start in range(0, len(rows), 8):
        batch = rows[start:start + 8]
        prompt = "\n".join(f"{i}|{r['messages'][1]['content']}" for i,r in enumerate(batch, 1))
        result = ask(f"recite-{start+1:02}", system, prompt)
        questions = {}
        for line in result.splitlines():
            number, _, text = line.partition("|")
            if number.strip().isdigit() and text.strip():
                questions.setdefault(number.strip(), []).append(text.strip())
        for i, row in enumerate(batch, 1):
            candidates = questions.get(str(i), [])
            # Keep the first request explicit about the extra book title.
            if row["metadata"]["chapter_index"] == 1 or len(candidates) != 1:
                continue
            row["messages"][-2]["content"] = candidates[0]
            row["metadata"]["question_source"] = "local_model"


def study_records(book: Zhouyi, seed: int, *, ask=None):
    """One complete recitation per chapter and two independent exercises per line."""
    rng = Random(seed)
    recitations = [_recitation(book, chapter, index, rng) for index, chapter in enumerate(book.chapters, 1)]
    if ask:
        _recitation_prompts(recitations, ask)
    yield from recitations
    for index, gua in enumerate(book.gua):
        for line in gua.lines:
            yield _close_reading(gua, line, rng)
            yield _change(book, gua, line, rng)
        # Half-circle offsets avoid self-pairs and reverse duplicates.
        other = book.gua[(index + rng.randrange(1, 32)) % len(book.gua)]
        yield _compare(gua, other, rng)
