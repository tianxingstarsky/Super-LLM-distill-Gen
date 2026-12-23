"""Evaluate both native channels against the actual learner dialogue."""
from dataclasses import dataclass
import re

from lib.domain.knowledge_voice import knowledge_voice_options
from lib.domain.training_surface import training_surface_finding
from .authored_task_contract import task_surface_receipt
from .native_cot import native_instruction_leakage, native_instruction_scope_evidence


@dataclass(frozen=True)
class NativeTextChecks:
    surface_finding: dict | None
    scope_evidence: list
    leakage: list
    delivery: dict

    @property
    def surface(self):
        return self.surface_finding["issue"] if self.surface_finding else None

    def editor_findings(self, *, locate_surface=False):
        """Only quote the work under edit. The author prompt and previous reviews stay private."""
        findings = [{"field": f["field"], "issue": f["issue"], "quote": f["quote"]}
                    for f in self.leakage]
        for defect in self.delivery["defects"]:
            findings.append({"field": defect["field"], "issue": defect["issue"],
                             "quote": defect.get("quote", "")[:240]})
        if self.surface_finding:
            findings.append(dict(self.surface_finding) if locate_surface else {"issue": self.surface})
        return findings


def check_native_text(reasoning, answer, *, prompt, task_contract, source, recipe, qa_contract,
                      public_positions, environment_version):
    surface = training_surface_finding(reasoning, answer, visible_messages=prompt,
        contract=qa_contract, protocol_version=recipe.get("training_surface_protocol_version", 2),
        public_system_positions=public_positions, **knowledge_voice_options(recipe, qa_contract))
    scope_version = recipe.get("native_instruction_scope_version")
    options = dict(environment_version=environment_version, public_system_positions=public_positions)
    channels = [("reasoning", reasoning)]
    if environment_version is not None:
        channels.append(("answer", answer))
    scope_evidence = []
    if scope_version is not None:
        for field, text in channels:
            scope_evidence.extend(native_instruction_scope_evidence(
                text, prompt, scope_version=scope_version, field=field, **options))
        leakage = [f for f in scope_evidence if f["disposition"] == "block"]
    else:
        leakage = []
        for field, text in channels:
            leakage.extend(native_instruction_leakage(text, prompt, field=field, **options))
    task = {"prompt": prompt, "source": source}
    goal = (recipe.get("production_lead") or {}).get("goal", {})
    if goal.get("followup_excerpt_version") == 1 and task_contract.get("source_scope") == "learner_excerpt_only":
        task["reading_excerpts"] = task_contract["visible_excerpts"]
    delivery = task_surface_receipt(task,
        {"reasoning": reasoning, "answer": answer}, task_contract)
    return NativeTextChecks(surface, scope_evidence, leakage, delivery)


def learner_view(prompt, session, draft, evidence):
    """Show provenance, never infer that a shared phrase is an error."""
    view = {"user_turns": sum(m["role"] == "user" for m in prompt),
            "prior_assistant_turns": sum(m["role"] == "assistant" for m in prompt)}
    history = (session or {}).get("messages") or []
    if not prompt or history[-len(prompt):] != prompt:
        return view
    private = history[:-len(prompt)]
    view["extra_author_user_turns"] = sum(m["role"] == "user" for m in private)
    controls = [m["content"] for m in private if m.get("role") == "system"
                and isinstance(m.get("content"), str)]
    public = [m["content"] for m in prompt if isinstance(m.get("content"), str)]
    # Report only verbatim draft quotes absent from both the dialogue and authorized evidence.
    matches = []
    for field, key in (("reasoning", "reasoning_content"), ("answer", "content")):
        for match in re.finditer(r'"([^"\n]{6,180})"|“([^”\n]{6,180})”', draft[key]):
            quote = match[1] or match[2]
            if (quote.strip() and quote not in evidence and not any(quote in text for text in public)
                    and any(quote in text for text in controls)):
                matches.append({"field": field, "quote": quote})
    if matches:
        view["draft_quotes_in_private_instructions"] = matches
    return view
