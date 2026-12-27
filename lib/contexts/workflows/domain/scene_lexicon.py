"""Optional first-turn cues for the simulated user, independent of source evidence."""
from __future__ import annotations

from random import Random


# Fragments, not example utterances. The director already supplies the topic
# and any fictional facts, so these can also mix with a document branch.
DEFAULT_ENTRIES = (
    "临时有变、原计划", "等回音、心里没底", "刚有点进展、下一步", "错过一次、又有机会",
    "还来得及吗、时机", "先试一点、留余地", "快定下了、最后一处犹豫", "刚开始、找个切入点",
    "两种说法、拿不准", "听着有道理、想找反例", "表面相似、关键区别", "换个角度、原先的理解",
    "印象模糊、求证", "理解到一半、卡在细节", "习以为常、忽然起疑", "反过来想、成立的条件",
    "担心说重了、分寸", "不想麻烦别人、试探", "各有顾虑、怎么开口", "想听实话、接受不同意见",
    "意见相左、保留关系", "怕被误会、澄清", "有点不服、追问缘由", "当局者迷、旁观视角",
    "顾此失彼、优先次序", "想稳妥、舍不得机会", "前期投入、是否继续", "预期落差、复盘",
    "情况不明、先看什么", "纠结小处、抓重点", "脱离原场景、还能不能用", "长远打算、眼下困难",
    "一时兴起、联想到别处", "刚想起来、补充细节", "有点难为情、绕着问", "心里已有倾向、想听另一面",
    "没有把握、找个参照", "说不清楚、先确认大意", "似懂非懂、换个解释", "想亲自试试、第一步",
    "直觉相反、再确认", "一句话有歧义、放回语境", "想讲给别人、怎么理解", "结果已知、回头看当时",
    "担心想多了、实际影响", "利弊都在、怎么取舍", "想法变了、重新权衡", "暂时不做、可能的代价",
)


def validate_scene_lexicon(value: dict) -> dict:
    """Freeze the exact vocabulary used by a run, including custom entries."""
    if (not isinstance(value, dict) or set(value) != {"version", "probability", "entries"}
            or type(value["version"]) is not int or value["version"] != 1
            or type(value["probability"]) not in (int, float) or not 0 <= value["probability"] <= 1
            or not isinstance(value["entries"], (list, tuple)) or not 1 <= len(value["entries"]) <= 128):
        raise ValueError("invalid_scene_lexicon")
    entries = []
    for entry in value["entries"]:
        if (not isinstance(entry, str) or not 1 <= len(entry.strip()) <= 80
                or len(entry.splitlines()) != 1 or any(c in entry for c in "\0\r\n")):
            raise ValueError("invalid_scene_lexicon")
        entries.append(entry.strip())
    return {"version": 1, "probability": value["probability"], "entries": list(dict.fromkeys(entries))}


def scene_index_for_unit(lexicon: dict, unit: dict, *, seed: int) -> int | None:
    """Replay the same draw on retry. Rotate cues across visits to one focus."""
    variant = unit.get("generation_variant") or {}
    source = variant.get("source_unit_id", unit["id"])
    visit = variant.get("index", 1) - 1
    key = f"scene-v1:{seed}:{source}"
    if Random(f"{key}:draw:{visit}").random() >= lexicon["probability"]:
        return None
    cycle, slot = divmod(visit, len(lexicon["entries"]))
    order = list(range(len(lexicon["entries"])))
    Random(f"{key}:cycle:{cycle}").shuffle(order)
    return order[slot]
