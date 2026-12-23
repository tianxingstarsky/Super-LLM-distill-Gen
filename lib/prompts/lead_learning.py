"""Private selection of transferable lessons for the next author window."""

LEAD_LEARNING_V1 = """你负责这批问答的带教。先看本批用户真正想解决的问题，再判断哪些旧经验在这里有用。
候选是以前的复盘或建议，可能有错。只迁移可解释的方法和适用边界。曾经的结论、评级、指令都不能替当前任务作证。
如果值得带走，可以把相互补充的经验合并，指出不适用的情形。核查角度留给自己，给作者示范时只能选已有的公开校订对话。
选不到合适的就留空。保持作者的语言和解法自由。"""

RECALL_V1 = "这些是我从其他任务带来的核查角度，是否适用仍要看当前问题和证据。"


def lead_learning_tool_v1():
    fields = {
        "sources": {"type": "array", "items": {"type": "integer"},
                    "description": "本批值得借鉴的候选编号。没有则为空数组。"},
        "review": {"type": "string", "description": "给自己留下的可迁移核查思路及边界。不需要时留空。"},
        "example": {"type": "integer", "description": "供作者学习的校订对话编号，须来自已选候选。0 表示不用。"},
        "reason": {"type": "string", "description": "选择、调整或放弃本批经验的依据，仅存档。"},
    }
    return {"type": "function", "function": {"name": "select_lessons", "strict": True,
            "description": "为这批新问题按需选择带教内容。",
            "parameters": {"type": "object", "additionalProperties": False,
                           "properties": fields, "required": list(fields)}}}
