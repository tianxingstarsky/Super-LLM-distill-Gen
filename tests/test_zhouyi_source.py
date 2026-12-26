"""Exercise the book parser without relying on a private data directory."""
import pytest

from lib.contexts.workflows.domain.zhouyi import parse_zhouyi


def _book():
    # Titles and lower/upper pairs in the edition's order. The bodies are
    # deliberately short stand-ins with the edition's punctuation variations.
    sequence = """
    乾乾乾 坤坤坤 屯震坎 蒙坎艮 需乾坎 訟坎乾 師坎坤 比坤坎
    小畜乾巽 履兌乾 泰乾坤 否坤乾 同人離乾 大有乾離 謙艮坤 豫坤震
    隨震兌 蠱巽艮 臨兌坤 觀坤巽 噬嗑震離 賁離艮 剝坤艮 復震坤
    无妄震乾 大畜乾艮 頤震艮 大過巽兌 習坎坎坎 離離離 咸艮兌 恆巽震
    遯艮乾 大壯乾震 晉坤離 明夷離坤 家人離巽 睽兌離 蹇艮坎 解坎震
    損兌艮 益震巽 夬乾兌 姤巽乾 萃坤兌 升巽坤 困坎兌 井巽坎
    革離兌 鼎巽離 震震震 艮艮艮 漸艮巽 歸妹兌震 豐離震 旅艮離
    巽巽巽 兌兌兌 渙坎巽 節兌坎 中孚兌巽 小過艮震 既濟離坎 未濟坎離
    """
    text = ["《周易》", ""]
    for n, spec in enumerate(sequence.split(), 1):
        name, lower, upper = spec[:-2], spec[-2], spec[-1]
        ordinal = ("", "十", "二十", "三十", "四十", "五十", "六十")[n // 10] + "〇一二三四五六七八九"[n % 10].strip("〇")
        newline = "" if n in (18, 29, 39) else "\r\n"
        text.extend([f"《{name}第{ordinal}》{newline}{chr(0x4DBF+n)}{lower}下{upper}上", f"《{name}》卦辭。"])
        bits = "坤震坎兌艮離巽乾".index(lower) + 8 * "坤震坎兌艮離巽乾".index(upper)
        for i, pattern in enumerate(("初{}", "{}二", "{}三", "{}四", "{}五", "上{}")):
            label = pattern.format("九" if bits & (1 << i) else "六")
            text.append("初九、潛龍勿用。" if n == 1 and i == 0 else label + "：爻辭。")
        if n == 1:
            text.extend(["用九：見群龍无首，吉。", "初九曰、「潛龍勿用」，何謂也？"])
    text.extend(f"《{title}》\r\n附文。" for title in ("繫辭上", "繫辭下", "說卦", "序卦", "雜卦"))
    return "\r\n".join(text)


def test_zhouyi_quotes_round_trip_and_single_changes_are_reversible():
    text = _book()
    book = parse_zhouyi(text)
    assert len(book.chapters) == 69
    assert book.preamble + "".join(chapter.text for chapter in book.chapters) == text
    assert book.get("乾").lines[0].quote == "初九、潛龍勿用。"
    assert book.get("坎").title == "《習坎第二十九》"
    assert book.changed(1, 1).name == "姤"
    assert book.changed(1, 6).name == "夬"
    assert book.changed("坤", 1).name == "復"
    for gua in book.gua:
        assert len(gua.lines) == 6
        for line in gua.lines:
            assert text[line.start:line.end] == line.quote
            changed = book.changed(gua.name, line.position)
            assert book.changed(changed.number, line.position) == gua


def test_zhouyi_incorrect_polarity_is_not_silently_relabelled():
    with pytest.raises(ValueError, match="zhouyi_inconsistent_lines:1"):
        parse_zhouyi(_book().replace("初九、", "初六、", 1))


def test_interleaving_preserves_the_order_of_chapters_and_the_entire_deck():
    from lib.contexts.workflows.application.zhouyi_branch import interleave

    study = ["chapter1", "chapter2", *range(6)]
    assert list(interleave(study, ["a", "b", "c"], 3, 2, 6)) == [
        "a", "chapter1", 0, 1, "b", 2, "chapter2", 3, "c", 4, 5]
    assert list(interleave(study, [], 0, 2, 6)) == ["chapter1", 0, 1, 2, "chapter2", 3, 4, 5]
