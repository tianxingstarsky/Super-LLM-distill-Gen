"""Blind scientific transcription and explicitly assessed same-image contrasts."""
from hashlib import sha256
from base64 import b64decode
import json

from lib.contexts.datasets.contracts import restore_column_spec, visual_latex_issues, visual_latex_prompt
from lib.contexts.documents.contracts import mark_disagreements
from lib.prompts.workflow_paper_transcription import PAPER_COMPARISON, PAPER_TRANSCRIPTION, READING, RECONCILE, STRUCTURE
from ..domain.tutor_material import material
from ..domain.experience_evolution import digest
from ..domain.paper_evidence import assess_text_agreement, assess_transcription
from ..domain.reasoning_bank import verdict_only


def image_identity(image):
    return sha256(b64decode(image.split(",", 1)[1], validate=True)).hexdigest()


def transcription_request(kind, *, guided, examples=(), advice=""):
    question = visual_latex_prompt(kind)
    messages = []
    if guided:
        system = READING + STRUCTURE[kind]
        if advice:
            system += "\n可参考的转录经验，具体内容以当前图像为准。\n" + advice
        messages.append({"role": "system", "content": system})
        for image, latex in examples:
            messages.extend([{"role": "user", "content": material(question, image)},
                             {"role": "assistant", "content": latex, "reasoning_content": ""}])
    messages.append({"role": "user", "content": question})
    return messages


def read_region(region, image, *, submit, guided=True, examples=(), memory=None, program=None,
                automatic=False):
    kind = region["kind"]
    image_sha = image_identity(image)
    if memory and kind not in memory["kinds"]:
        raise ValueError("The selected memory targets another kind of transcript")
    if memory and (region["paper_id"] in memory["papers"] or image_sha in memory["images"]):
        raise ValueError("Select a paper outside the transcription memory's source papers")
    messages = transcription_request(kind, guided=guided, examples=examples, advice=(memory or {}).get("text", ""))
    choice = submit(messages, image)
    transcript = choice["message"].get("content") or ""
    issues = []
    if choice["finish_reason"] != "stop":
        issues.append("incomplete_generation")
    comparison = {}
    if program:
        state = "unavailable"
        opinion = None
        if automatic and kind == "paragraph" and transcript.strip() and not issues:
            opinion = assess_text_agreement(program, transcript)
        if opinion and opinion["eligible"]:
            state = "exact"
        elif opinion and not opinion["comparable"] and opinion["reason"] != "unverified_markup":
            # Repeating a model call cannot restore missing independent evidence.
            state = "insufficient_evidence"
            issues.append(opinion["reason"])
        elif not issues and transcript.strip() and program["status"] == "extracted":
            evidence = {k: program[k] for k in ("text", "layout", "cells", "marks") if k in program}
            request = [{"role": "system", "content": RECONCILE + STRUCTURE[kind]},
                       {"role": "user", "content": f"原图类型 {kind}。请对照原图核对下列两稿。\n" +
                        json.dumps({"视觉初稿": transcript, "程序稿": evidence}, ensure_ascii=False)}]
            correction = submit(request, image, recheck=True)
            revision = (correction["message"].get("content") or "").strip()
            if correction["finish_reason"] != "stop" or not revision or revision == "UNRESOLVED":
                issues.append("comparison_unresolved")
                state = "unresolved"
            elif revision == "KEEP_ORIGINAL" or revision == transcript.strip():
                state = "retained"
            else:
                state = "revised"
                transcript = revision
        else:
            issues.append("comparison_unavailable")
        comparison = {"comparison": PAPER_COMPARISON, "program": program, "decision": state,
                      "visual_draft": choice["message"].get("content") or ""}
        issues.extend(mark_disagreements(program["marks"], transcript))
        if kind == "table" and state in ("retained", "revised"):
            formatted = restore_column_spec(comparison["visual_draft"], transcript)
            if formatted != transcript:
                comparison.update(model_transcript=transcript, format_repair="flat-tabular/1")
                transcript = formatted
    issues.extend(visual_latex_issues(kind, transcript))
    return {"id": region["id"], "paper_id": region["paper_id"], "page": region["page"],
            "kind": kind, "image_sha256": image_sha, "protocol": PAPER_TRANSCRIPTION if guided else "direct/1",
            "prompt_sha256": digest(messages), "examples": len(examples),
            "memory_id": (memory or {}).get("id"), "finish_reason": choice["finish_reason"],
            "transcript": transcript, "issues": issues,
            **comparison,
            "status": "requires_correction" if issues else "unverified"}


def approved_transcripts(observations):
    """Release exactly the assessed text and pixels, never a later edit or the input's label."""
    for row, decision, image in observations:
        if (row.get("decision") == "exact" or decision.get("policy") == "paper-auto/1") and not assess_transcription(row)["eligible"]:
            raise ValueError("Automatic approval requires independent transcription evidence")
        evidence = decision.get("evidence")
        if (decision.get("sha256") != digest(row) or decision.get("outcome") != "success"
                or not isinstance(evidence, str) or verdict_only(evidence)
                or row["status"] != "unverified" or row["issues"] or row["finish_reason"] != "stop"
                or row.get("decision") not in ("revised", "retained", "exact")
                or row["readability"]["final"]["status"] != "clear"):
            raise ValueError("Only explicitly approved, legible and reconciled readings can be released")
        approval = dict(reading_sha256=decision["sha256"], protocol=row["comparison"],
                        decision=row["decision"], evidence=evidence.strip())
        if decision.get("policy") == "paper-auto/1":
            approval["policy"] = decision["policy"]
        yield dict(id=row["id"], paper_id=row["paper_id"], page=row["page"], kind=row["kind"],
                   bbox=row["program"]["bbox"], pdf_sha256=row["program"]["pdf_sha256"],
                   source_sha256=row["readability"]["source_sha256"], image=image,
                   latex=row["transcript"], approval=approval)


def learn_transcription(bank, observations):
    """Each assessment must refer to the exact observed output and pixels."""
    episodes = []
    for row, decision in observations:
        if decision.get("sha256") != digest(row) or row["finish_reason"] != "stop" or not row["transcript"].strip():
            raise ValueError("The assessed reading changed or was incomplete")
        outcome, evidence = decision.get("outcome"), decision.get("evidence")
        if outcome not in ("success", "failure") or not isinstance(evidence, str) or verdict_only(evidence):
            raise ValueError("Supply a measured outcome and evidence for each reading")
        if row["issues"] and outcome == "success":
            raise ValueError("Cannot endorse malformed output")
        source = {k: row[k] for k in ("kind", "paper_id", "page", "image_sha256")}
        episodes.append({"id": digest(row), "transcription_source": source,
                         "query": visual_latex_prompt(row["kind"]) + "\n" + digest(source),
                         "status": "success" if outcome == "success" else "fail",
                         "assessment_source": {"kind": "operator_image_comparison"},
                         "think_list": [""], "action_list": [row["transcript"]],
                         "feedback": evidence.strip()})
    if len({e["query"] for e in episodes}) != 1 or len({e["status"] for e in episodes}) != 2:
        raise ValueError("Compare a successful and failed reading of the same crop")
    return bank.learn_contrast("answer", episodes)
