"""The geometry author can amend a cited relation, without redrawing or grading it."""
import json


GEOMETRY_REPAIR_VERSION = "geometry-local-repair/2"
PATCH_NAME = "patch_geometry_answer"
PATCH_DESCRIPTION = (
    "以原作者身份提交正文中几何关系的逐字替换。一次提交全部改动。"
    "按给出的编号提交 edits。仅填写 id 与修正后的完整引文 new_text。无需修改或无法局部修复则提交空数组。"
)


def repair_request(feedback, observations):
    targets = [dict(item, id=f"g{i}") for i, item in enumerate(observations, 1)]
    evidence = json.dumps({"observations": targets, "reviewer_feedback": feedback}, ensure_ascii=False)
    return {
        "role": "user", "name": "workflow",
        "content": (
            "这是工作流提供的核对材料。上条助手正文是你的原稿。对照题设与证明检查下列引文，"
            "图中测量值和审查意见只帮助定位，不足以证明数学关系，也不代表用户另加条件。"
            "只用 patch_geometry_answer 提交一次局部修订。每个 id 已绑定对应 quote。"
            "new_text 只替换 quote 本身，保留公式语法，勿添加解释、外侧定界符、前后文或其它公式。"
            "不改图、不写审查旁白。若依题设仍不确定或需另写证明，保留原稿待核。\n" + evidence
        ),
    }
