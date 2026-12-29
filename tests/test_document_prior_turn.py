"""Only confirmed public answer changes cross author sessions."""
import json
from types import SimpleNamespace

from lib.contexts.workflows.application.optimize_native_sft import OptimizeNativeSft
from lib.contexts.workflows.domain.dialogue import dialogue_digest


class Capture:
    def prepare_source(self, unit, style):
        return SimpleNamespace(evidence_text="")

    def checkpoint(self, key, generate):
        self.key = key
        return generate()

    def edit_document(self, key, session, messages, tools, *, opening):
        self.instruction = messages[-1]["content"]
        return {"assistant": {"role": "assistant", "content": ""}}


def request(version=2, *, confirmed=True, mismatched=False):
    answer = {"role": "assistant", "content": "待查。已核实。", "reasoning_content": "private"}
    refs = ["R1.1", "A1.2"]
    receipt = {"after": dialogue_digest(answer), "changes": [
        {"field": "reasoning", "old_text": "secret", "new_text": "private"},
        {"field": "answer", "old_text": "待查。", "new_text": "已核实。", "notes": "audit"}],
        "preview": {"version": version, "refs": refs, "view_sha256": "view", "confirmation": "note",
                    "steps": [{"tool": "revise_document", "status": "preview", "preview_sha256": "view"},
                              {"tool": "confirm_document", "status": "confirmed" if confirmed else "rejected",
                               "preview_sha256": "view"}]}}
    if version == 2:
        receipt["document_positions"] = {"version": 1, "fragment_version": 1, "spans": [
            {"ref": "R1.1", "start": 0, "end": 6},
            {"ref": "A1.1" if mismatched else "A1.2", "start": 3, "end": 6}]}
    current = {"id": "sample", "source_context": {}, "messages": [
        {"role": "user", "content": "先查。"}, answer, {"role": "user", "content": "接着呢？"},
        {"role": "assistant", "content": "结果未出。还需复查。", "reasoning_content": "先等。"}],
        "turn_reviews": [
            {"turn": 1, "end_message_index": 1, "native_generation": {"passage_edit": receipt}},
            {"turn": 2, "end_message_index": 3, "native_generation": {"author_session": {
                "messages": [{"role": "user", "content": "接着呢？"}]}}}]}
    hint = {"turn": 2, "index": 3, "document_edit": True, "passage": "结果未出。", "preserve": "",
            "sections": [{"refs": ["A2.1"], "note": "核实结果"}]}
    recipe = {"guided_review": {"evidence_check": {
        "document_repair": "校对", "document_preview": {"max_calls": 1, "instruction": "核对"}}}}
    port = Capture()
    OptimizeNativeSft(port, recipe, "run").revise_turn(current, hint, "校对")
    return port


def test_numbered_receipt_keeps_only_the_confirmed_answer_location():
    marker = "已确认的前轮改动，仅用于核对前后关系。\n"
    legacy, numbered = request(1), request()
    change = {"field": "answer", "old_text": "待查。", "new_text": "已核实。"}
    assert legacy.instruction.endswith(marker + json.dumps([{"turn": 1, "changes": [change]}], ensure_ascii=False))
    assert json.loads(numbered.instruction.split(marker)[1]) == [
        {"turn": 1, "changes": [{**change, "ref": "A1.2"}]}]
    assert numbered.key[:-1] == legacy.key
    assert marker not in request(confirmed=False).instruction
    assert marker not in request(mismatched=True).instruction
