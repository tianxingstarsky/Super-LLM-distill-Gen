"""Whole-chapter recitations with an optional question-authoring port."""

from collections.abc import Callable
from hashlib import sha256
from random import Random

from ...domain.zhouyi import Chapter, Hexagram, Zhouyi
from .records import study_record

Ask = Callable[[str, str, str], str]


def recitation(book: Zhouyi, chapter: Chapter, index: int, rng: Random) -> dict:
    # Include the book title once. Concatenating these final answers in order
    # must reproduce the complete source, including spaces and line endings.
    text = (book.preamble if index == 1 else "") + chapter.text
    title = chapter.title
    if isinstance(chapter, Hexagram):
        line = rng.choice(chapter.lines)
        opening = rng.choice(
            [
                (f"《周易》里“{line.quote}”出自哪一卦？", f"出自{title}。"),
                (
                    f"我抄到{chapter.lower}下{chapter.upper}上，这是哪一卦？",
                    f"是{chapter.symbol}，篇名为{title}。",
                ),
                (f"《周易》第{index}卦叫什么？卦辞也带上。", f"{title}。卦辞是“{chapter.judgment}”"),
                (f"查一下{chapter.symbol}在《周易》里的篇名和位置。", f"{title}，排第{index}。"),
            ]
        )
    else:
        cue = chapter.text.splitlines()[1].split("。")[0]
        opening = (f"《周易》哪一篇开头是“{cue}”？", f"是{title}。")
    request = rng.choice(
        [
            f"把{title}整篇背一遍，连篇名一起。",
            f"我想通读{title}，只贴原文，篇名也留着。",
            "这篇从标题起完整抄给我，保留原来的字形和标点。",
            f"接下来默写{title}全文。不要另加注解。",
            "整篇呢？从篇名开始，照录就好。",
            f"做个背诵底本，给我带篇名的{title}全文。",
        ]
    )
    if index == 1 and book.preamble:
        request = "把卷首书名和乾卦全章一起背出来，连经带传，照原文就好。"
    return study_record(
        "recitation",
        f"{index:02}",
        [opening, (request, text)],
        chapter=title,
        chapter_index=index,
        start=chapter.end - len(text),
        end=chapter.end,
        sha256=sha256(text.encode("utf-8")).hexdigest(),
    )


def recitation_prompts(rows: list[dict], ask: Ask) -> None:
    """Model authors only the follow-up. Never put generated text in a quoted answer."""
    system = (
        "你正在跟人读《周易》。每行给你一段独立对话中对方刚说的话。以读者身份自然地接着问，"
        "想拿到刚才说的这一整篇的原文，带篇名，保留原字。问法可以随口、简练或说明用途。"
        "用「这篇」或「这一章」指代刚刚聊到的篇章，不另写卦名、篇名、爻名或编号。"
        "只提出索取完整原文的请求，不加解读、注释、翻译、排版等要求。"
        "每行写一句追问，行首保留输入的数字和竖线，逐行对应。"
    )
    for start in range(0, len(rows), 8):
        batch = rows[start : start + 8]
        prompt = "\n".join(f"{index}|{row['messages'][1]['content']}" for index, row in enumerate(batch, 1))
        result = ask(f"recite-{start + 1:02}", system, prompt)
        questions = {}
        for line in result.splitlines():
            number, _, text = line.partition("|")
            if number.strip().isdigit() and text.strip():
                questions.setdefault(number.strip(), []).append(text.strip())
        for index, row in enumerate(batch, 1):
            candidates = questions.get(str(index), [])
            # Keep the first request explicit about the extra book title.
            if row["metadata"]["chapter_index"] == 1 or len(candidates) != 1:
                continue
            row["messages"][-2]["content"] = candidates[0]
            row["metadata"]["question_source"] = "local_model"
