"""Select complete, independently authored solutions without a second answer writer."""

from lib.prompts.workflow_tutor_dialogue import (
    CHECK_TRANSITIONS, COMPARE_SYMBOLS, COMPARISON_REVIEWER, CONTINUE_TEACHER, DELIVER_SYMBOLS,
    DISPLAY_COMPARISON_VERSION, FINISH_REVIEW, HANDOFF_COMPARISON_VERSION, HISTORY_COMPARISON_VERSION,
    INDEXED_COMPARISON_REVIEWER,
    INDEXED_COMPARISON_VERSION, INITIAL_COMPARISON_VERSION, INLINE_COMPARISON_VERSION, NO_MORE_TOOLS,
    PRIOR_CHECKS, REPAIR_DELIVERY, TRANSITION_COMPARISON_VERSION,
    TEACHER, TEACHER_COMPARISON_VERSION, TEACHER_ELECTION_REVIEWER,
)
from lib.prompts.workflow_tutor_review import DIRECT_DELIVERY_PROTOCOLS, direct_delivery, resume_work, review_messages
from lib.prompts.workflow_tutor_unit import UNIT_VERSION, challenge_messages, manager_instruction
from lib.prompts.workflow_tutor_production import author_watch, delivery_request, lead_instruction
from lib.prompts.workflow_tutor_evidence import (
    ORDERED_STEPS, PILOT as EVIDENCE_PILOT, STEP_REVIEW_VERSION, VERSIONS as EVIDENCE_VERSIONS, review_instruction,
    numbered_review_messages,
)
from lib.prompts.workflow_tutor_task import (
    author_instruction, companion_turns, revision_request, uses_conversation_context, with_author_examples,
)
from lib.prompts.workflow_tutor_environment import INITIAL_VERSION, VERSION as ENVIRONMENT_VERSION, environment_instruction
from ..domain.tutor_material import material as exercise_material
from ..domain.tutor_work_unit import TutorWorkUnit
from ..domain.tutor_assessment import first_error, ordered_step_verdict, statement_checks
from ..domain.tutor_calculation import refuted_chain_equations, refuted_equations
from ..domain.tutor_math_evidence import math_delivery_conflicts, review_repeats_other_exercise
from ..domain.tutor_comparison import CitationFormat, check_comparison, marked_passages, numbered_source, question_symbols
from ..domain.tutor_delivery import delivery_issues, disputed_delivery, transition_claims, unfinished_relations
from .tutor_dialogue import (
    CALCULATOR, DialoguePort, _blind_order, _material, _review, _review_excerpts, lesson_view, submit_turn,
)
from .tutor_geometry_review import geometry_review, local_repair
from .reviewer_session import ReviewerSession
from .tutor_production import take_watch
from .tutor_evidence import (
    bind_revision_focus, check_earlier_steps, examine_assessment, prepare_evidence, unsubstantiated_decision,
)


NOTEBOOK = {"type": "function", "function": {
    "name": "check_python",
    "description": (
        "独立的 Python 数学笔记本，可枚举、列方程或核对计数。提供完整代码，末行用表达式返回所求值及关键分项。"
        "可用 for、range、列表、函数、math 和 itertools.combinations 等，不支持 numpy、sympy、fractions。"
        "每次从空环境开始。限时 0.5 秒，代码 4096 字节，输出 2048 字节。只执行真实工具请求。"
    ),
    "parameters": {"type": "object", "properties": {"code": {"type": "string"}},
                   "required": ["code"], "additionalProperties": False},
}}


def validate_teacher_election(drafts, max_calls, cases, *, model_review=False):
    if type(drafts) is not int or drafts not in (1, 2, 3):
        raise ValueError("Choose one, two or three teacher drafts")
    allow_existing = model_review and drafts == 1
    if max_calls < (1 if allow_existing and all("teacher_work" in case for case in cases) else drafts + 1):
        raise ValueError("Too few calls for independent drafts and their review")
    if any(("teacher_work" in case and not allow_existing) or "student_answer" in case for case in cases):
        raise ValueError("Teacher elections start from questions without existing solutions")
    if any("<tool_call>" in case.get("teacher_work", "") for case in cases):
        raise ValueError("An unexecuted tool request is not a completed teacher solution")


class RunTeacherElection:
    """The first solution and each challenger start with the same lessons and question."""

    def __init__(self, port: DialoguePort, *, drafts, max_calls, comparison_version=None, notebook=None,
                 review_version=None, task=None, environment=None):
        self.environment = environment
        self.task = task
        self.port = port
        self.drafts = drafts
        self.max_calls = max_calls
        self.review_version = review_version
        self.compare = comparison_version is not None
        self.initial_comparison = comparison_version == INITIAL_COMPARISON_VERSION
        self.citations = {
            INDEXED_COMPARISON_VERSION: CitationFormat.LINE_IDS,
            TRANSITION_COMPARISON_VERSION: CitationFormat.LABELED_IDS,
            HANDOFF_COMPARISON_VERSION: CitationFormat.RANGES,
            TEACHER_COMPARISON_VERSION: CitationFormat.NORMALIZED_LABELS,
        }.get(comparison_version, CitationFormat.QUOTES)
        self.check_handoff = comparison_version in (HANDOFF_COMPARISON_VERSION, TEACHER_COMPARISON_VERSION)
        self.check_derivation = self.check_handoff or comparison_version == TRANSITION_COMPARISON_VERSION
        self.indexed = self.check_derivation or comparison_version == INDEXED_COMPARISON_VERSION
        self.keep_history = self.indexed or comparison_version == HISTORY_COMPARISON_VERSION
        self.inline_math = self.keep_history or comparison_version == INLINE_COMPARISON_VERSION
        self.source_delivery = self.inline_math or comparison_version == DISPLAY_COMPARISON_VERSION
        self.notebook = notebook

    def run(self, question, *, lessons=(), teacher_work="", review_lessons=(), observed_lessons=(), revision=None,
            teach_draft=False, teacher_memory=None, recover_missing_draft=False, unit_version=None,
            evidence=None, initial_challenge=False, production=None, delivery_check=None, natural_feedback=False):
        evidence_mode = unit_version in EVIDENCE_VERSIONS
        evidence = evidence or {}
        indexed = evidence_mode and "step_count" in evidence
        continue_review = bool(evidence.get("review_dialogue"))
        session = (ReviewerSession(question, teacher_work, evidence["step_count"], keep_history=continue_review)
                   if indexed and evidence.get("review_session") else None)
        challenge_first = initial_challenge if evidence_mode else bool(unit_version)
        candidates, reviews, observations = [], [], []
        election = dict(candidates=candidates, order={}, selected=None)
        calls = 0
        work = teacher_work
        previous = None
        symbols = question_symbols(question, mixed_script=not self.initial_comparison) if self.compare else []
        author_start = 0
        offered_tools = []
        author = author_instruction(self.task, teacher_memory) if self.task else TEACHER
        if production:
            author += author_watch(question, production["trial"])
        coaching = (self.task or {}).get("revision")
        context_policy = (self.task or {}).get("context_policy")
        initial = [{"role": "system", "content": author}, *lessons,
                   {"role": "user", "content": question}]
        if revision and "protocol" in revision:
            initial.extend(companion_turns(revision))
        elif revision:
            preview = revision.get("preview")
            draft, notes = revision_request(revision["draft"], revision["feedback"], preview,
                                            geometry=revision.get("geometry_sketch", False), coaching=coaching)
            notes["content"] = exercise_material(notes["content"], preview)
            initial.extend([draft, notes])
        revisions = []

        def finish(status):
            return dict(status=status, calls=calls, reviews=reviews, observations=observations,
                        teacher_work=work, student_answer="", election=election)

        def comparison_checks():
            return dict(teacher_checks=[o for o in observations if o["role"] == "teacher"],
                        reviewer_checks=[o for o in observations if o["role"] == "reviewer"])

        def turn(role, messages, required):
            nonlocal calls
            remaining = self.max_calls - calls
            if self.review_version:
                tools = []
                if session and role == "reviewer":
                    tools = session.start(messages, CALCULATOR, remaining)
                if production and role == "reviewer" and remaining >= 4:
                    # Leave enough room for a returned draft and a decision on its replacement.
                    tools = [CALCULATOR]
                if role == "teacher" and remaining > required:
                    tools = [CALCULATOR, NOTEBOOK] if self.notebook else [CALCULATOR]
                    if self.task:
                        tools = [tool for tool in tools if tool["function"]["name"] in self.task["tools"]]
                conversation = uses_conversation_context(self.task)
                closing = role == "teacher" and self.review_version in DIRECT_DELIVERY_PROTOCOLS and not conversation
                if self.environment and role == "teacher":
                    tools = [NOTEBOOK] if self.environment["mode"] == "python" and NOTEBOOK in tools else []
                    offered_tools[:] = [t["function"]["name"] for t in tools]
                    if not conversation:
                        messages = list(messages)
                        messages[0] = dict(messages[0], content=messages[0]["content"] + "\n" +
                                           environment_instruction(bool(tools), self.environment["version"]))
                if role == "teacher" and NOTEBOOK not in tools and observed_lessons:
                    messages = list(messages)
                    messages[1:1 + len(lessons)] = lesson_view(lessons, observed_lessons)
                # Retry a contaminated delivery without re-injecting the auto-selected
                # examples it copied. The task, original lessons and work stay intact.
                copied_example = delivery_check and reviews and reviews[-1].get("training_check") in (
                    "copied_private_instruction", "private_context_reference", "workflow_marker")
                if role == "teacher" and coaching and (revision or revisions) and not copied_example:
                    feedback = (reviews[-1].get("author_feedback", reviews[-1]["feedback"]) if reviews
                                else revision.get("feedback", ""))
                    messages = with_author_examples(messages, self.task, question, feedback=feedback)
                elif role == "teacher" and coaching and teach_draft and not copied_example:
                    messages = with_author_examples(messages, self.task, question)
                if closing and not tools:
                    messages = direct_delivery(messages, NO_MORE_TOOLS)
                calls, message, failure = submit_turn(
                    self.port, role, messages, tools, observations, calls=calls, max_calls=self.max_calls,
                    required=required, reserve=2 if production and role == "reviewer" else 0,
                    notebook=self.notebook, tool_retry="default" if self.environment else "off",
                    preserve_history=True,
                    recover_tags=role == "teacher" or (delivery_check is not None and role == "reviewer"),
                    delivery_note=NO_MORE_TOOLS if closing else "",
                    declared_only=bool(self.task), review_session=session if role == "reviewer" else None,
                    recover_missing_draft=(recover_missing_draft and role == "teacher"
                                           and not revision and not revisions and not reviews))
                return message, failure
            # A review may use a calculator, but keep room for a repair and its verdict.
            reserve = 2 if role == "reviewer" and remaining >= 3 else 0
            tools = [CALCULATOR] if remaining > required + reserve else []
            comparing = self.compare and (role == "reviewer" or bool(reviews))
            if comparing and tools and self.notebook:
                tools.append(NOTEBOOK)
            tool_retry = "default"
            delivery_note = ""
            if comparing:
                tool_retry = "recheck" if role == "teacher" and not self.initial_comparison else "off"
                instructions = [messages[0]["content"]]
                if self.indexed and role == "teacher":
                    instructions.append(REPAIR_DELIVERY)
                prior_checks = previous is not None if role == "reviewer" else len(reviews) > 1
                if not self.initial_comparison and prior_checks:
                    instructions.append(PRIOR_CHECKS)
                if self.source_delivery and symbols:
                    if role == "teacher":
                        delivery_note = DELIVER_SYMBOLS
                        if not tools:
                            instructions.append(delivery_note)
                    elif previous:
                        instructions.append(COMPARE_SYMBOLS)
                if not tools:
                    instructions.append(FINISH_REVIEW if role == "reviewer" and not self.initial_comparison else NO_MORE_TOOLS)
                messages[0] = dict(messages[0], content="\n".join(instructions))
            calls, message, failure = submit_turn(
                self.port, role, messages, tools, observations, calls=calls, max_calls=self.max_calls,
                required=required, lesson_count=len(lessons) if role == "teacher" and not comparing else 0,
                preserve_history=self.keep_history and role == "teacher",
                observation_start=len(observations), reserve=reserve,
                notebook=self.notebook if comparing else None, tool_retry=tool_retry, delivery_note=delivery_note)
            return message, failure

        if teacher_work:
            candidates.append(dict(start_call=0, call=0, answer=teacher_work))
        for index in range(len(candidates), self.drafts):
            # Never share a candidate's tool observations, draft or assistant history.
            start = calls + 1
            message, failure = turn("teacher", list(initial), self.drafts - index + 1 + int(challenge_first))
            if failure == "incomplete_output":
                # A truncated solve cannot vote or prevent the other independent draws.
                election.setdefault("incomplete", []).append(dict(start_call=start, call=calls))
                continue
            if failure:
                return finish(failure)
            candidates.append(dict(start_call=start, call=calls, answer=message["content"]))

        if not candidates:
            return finish("incomplete_output")
        order = election["order"] = _blind_order(question, candidates)
        anonymous = {label: candidates[i]["answer"] for label, i in order.items()}
        if self.review_version and len(anonymous) == 1:
            work = anonymous["A"]
        patch_attempted = False
        math_check = (self.task or {}).get("solution_check")
        prior_drafts = [revision["draft"]] if revision and "draft" in revision else []
        unit = TutorWorkUnit(calls, revision) if unit_version else None
        if unit:
            unit.initial_check_due = challenge_first
        while True:
            material = dict(question=question, candidate_answers=anonymous)
            if unit:
                if unit.needs_challenge():
                    if self.max_calls - calls < 2:
                        return finish("budget_exhausted")
                    focus = (unit.focus or {}).get("manager_question", "")
                    excerpts = _review_excerpts(work, "").get("teacher", []) if evidence_mode or unit_version == UNIT_VERSION else ()
                    attack, failure = turn("challenger", challenge_messages(question, work, focus, excerpts), 2)
                    if failure:
                        return finish(failure)
                    unit.record_challenge(calls, attack["content"])
                material["work_unit"] = unit.situation(self.max_calls - calls - 1)
                if production:
                    material["production"] = production
                if evidence_mode:
                    prepare_evidence(material, evidence, work)
            if context_policy and prior_drafts and len(anonymous) == 1:
                current = next(iter(anonymous.values()))
                if current.strip() == prior_drafts[-1].strip():
                    # An author can stand by a valid proof. Reconsider the objection
                    # on the already scheduled review, without assuming it was true.
                    material["disputed_observation"] = (reviews[-1]["feedback"] if reviews
                                                        else revision["feedback"])
            arithmetic = {}
            if math_check:
                for label, draft in anonymous.items():
                    history = prior_drafts if math_check == "literal-math/2" else ()
                    errors = (statement_checks(question, draft, history) if evidence_mode else
                              math_delivery_conflicts(question, draft, prior_drafts=history))
                    if errors:
                        arithmetic[label] = errors
                if arithmetic:
                    material["arithmetic_conflicts"] = arithmetic
            conflicts = {}
            if self.environment:
                material["execution"] = dict(available=list(offered_tools), observations=observations[author_start:])
            if revision and revision.get("stage") == "illustrated":
                material["illustration_svg"] = revision["draft"]
                if self.task and self.task["version"] == "geometry-illustrated-1.1":
                    conflicts = geometry_review(revision["draft"], anonymous)
                    if conflicts:
                        material["drawing_observations"] = conflicts
            reviewer = COMPARISON_REVIEWER if self.compare else TEACHER_ELECTION_REVIEWER
            issues = []
            if self.compare:
                material.update(symbols=symbols, previous=previous)
                if not self.initial_comparison and previous:
                    material.update(comparison_checks())
                else:
                    material["teacher_checks"] = observations[author_start:]
            if self.indexed:
                reviewer = INDEXED_COMPARISON_REVIEWER
                current = anonymous["A"]
                issues = delivery_issues(question, current, material["teacher_checks"])
                check_equations = refuted_chain_equations if self.check_derivation else refuted_equations
                for error in check_equations(question, current):
                    issues.append(f"请核对等式 {error['equation']}，各边复算结果为 {error['values']}。")
                if self.check_derivation:
                    issues.extend(unfinished_relations(current))
                    transitions = transition_claims(current)
                    if transitions:
                        material["verify_transitions"] = transitions
                        reviewer += "\n" + CHECK_TRANSITIONS
                material.update(question=numbered_source(question, "Q"),
                                candidate_answers={"A": numbered_source(current, "D")},
                                delivery_issues=issues)
            if self.review_version:
                if self.task and "review_index" in self.task:
                    passages = {label: marked_passages(draft) for label, draft in anonymous.items()}
                    if any(passages.values()):
                        material["marked_passages"] = passages
                focused = indexed and evidence.get("focused_steps")
                if focused:
                    messages = numbered_review_messages(material, evidence.get("review_note"))
                else:
                    messages = review_messages("teacher", version=self.review_version,
                                               demonstrations=review_lessons, task=self.task, **material)
                if evidence_mode and not focused:
                    messages[0]["content"] = review_instruction(question, self.task, indexed=indexed,
                                                                 version=unit_version,
                                                                 step_review=evidence.get("step_review"))
                    if production:
                        messages[0]["content"] += "\n" + lead_instruction(question)
                elif unit and not evidence_mode:
                    messages[0]["content"] += "\n\n" + manager_instruction(question)
            else:
                messages = [{"role": "system", "content": reviewer},
                            {"role": "user", "content": _material(**material)}]
            review_start = len(observations)
            message, failure = turn("reviewer", messages, 1)
            if failure:
                return finish(failure)
            if session or production:
                material["work_unit"]["calls_after_decision"] = self.max_calls - calls
            wrapped_label = bool(self.environment and self.environment["version"] != INITIAL_VERSION) or bool(conflicts)
            sole_author = self.drafts == 1 or (context_policy is not None and len(anonymous) == 1)
            bind_single = sole_author and (self.task or {}).get("bind_single_draft", False)
            content = message["content"]
            if indexed and evidence.get("step_review") in (ORDERED_STEPS, STEP_REVIEW_VERSION):
                content = ordered_step_verdict(content)
            review = _review(content, anonymous, wrapped_label=wrapped_label, bind_single=bind_single,
                             source_review="source_review" in (self.task or {}),
                             managed=bool(unit),
                             accept_labeled_revise=(coaching or {}).get("accept_labeled_revise", False))
            if production:
                take_watch(review)
            if not review and evidence_mode and unit_version != EVIDENCE_PILOT:
                review = unsubstantiated_decision(message["content"], anonymous)
            if (review and (self.task or {}).get("source_review") == "question/2"
                    and review_repeats_other_exercise(
                        messages, review["feedback"], question, anonymous,
                        known_questions=(row["question"] for row in self.task["examples"]) if context_policy else (),
                    )):
                work = anonymous[review["label"]]
                election["review_issue"] = "different_exercise"
                return finish("invalid_review")
            if unit and review:
                if review["decision"] not in material["work_unit"]["available_actions"]:
                    return finish("invalid_review")
                if evidence_mode:
                    review, failure = examine_assessment(self.task, material, review, calls, turn,
                                                         indexed=indexed, version=unit_version,
                                                         step_review=evidence.get("step_review"),
                                                         step_count=evidence.get("step_count"),
                                                         history=[*messages, message] if continue_review else None)
                    if failure:
                        return finish(failure)
                    if evidence.get("verify_prefix") and "assessment_audit" not in review:
                        review, failure = check_earlier_steps(material, review, calls, turn, evidence["step_count"])
                        if failure:
                            return finish(failure)
                if review["decision"] == "PROBE":
                    unit.request_probe(calls, review["feedback"])
                    continue
                unit.bind_decision(review)
                if "reference_check" in material:
                    review["reference_check"] = material["reference_check"]
                    if review["reference_check"] == "mismatched" and review["decision"] == "PASS":
                        review.update(model_decision="PASS", decision="DEFER")
                if review["decision"] == "DEFER":
                    reviews.append(dict(call=calls, **review))
                    return finish("unresolved_dispute")
            if review and review["decision"] == "HOLD_SOURCE":
                work = anonymous[review["label"]]
                reviews.append(dict(call=calls, **review))
                return finish("incomplete_source")
            if not review or review["decision"] not in ("PASS", "REVISE_TEACHER"):
                return finish("invalid_review")
            label = review["label"]
            work = anonymous[label]
            if label in arithmetic:
                # Preserve the model vote separately. Bind the evidence only to
                # this author and this draft, including on a reviewer disagreement.
                review["arithmetic_conflicts"] = arithmetic[label]
                review["model_feedback"] = review["feedback"]
                calculation_note = _material(arithmetic_conflicts=arithmetic[label])
                if review["decision"] == "PASS":
                    review.update(model_decision="PASS", decision="REVISE_TEACHER", feedback=calculation_note)
                else:
                    review["feedback"] += "\n" + calculation_note
            findings = conflicts.get(label, [])
            if findings:
                review["drawing_observations"] = findings
                if review["decision"] == "PASS":
                    review["model_decision"] = "PASS"
                    review["decision"] = "REVISE_TEACHER"
            if self.check_handoff:
                issues.extend(disputed_delivery(question, work, material["teacher_checks"], review["feedback"]))
            if issues:
                # The reviewer's own successful computations cannot certify the author's claims.
                review["delivery_issues"] = issues
                if review["decision"] == "PASS":
                    review.update(model_decision="PASS", model_feedback=review["feedback"],
                                  decision="REVISE_TEACHER", feedback="\n".join(issues))
            if indexed:
                review["first_error"] = first_error(review, evidence["step_count"],
                                                    version=1 if unit_version == EVIDENCE_PILOT else 2)
                if review["first_error"] is None:
                    reviews.append(dict(call=calls, **review))
                    return finish("invalid_review")
            accepted = review["decision"] == "PASS"
            if not accepted and evidence_mode and unit_version != EVIDENCE_PILOT and not indexed:
                bind_revision_focus(question, work, review, across_lines=delivery_check is not None,
                                    natural=natural_feedback)
            if accepted and delivery_check:
                issue = review["training_check"] = delivery_check(prior_drafts, reviews)
                # A delivery problem is not a mathematical objection. Keep the original
                # vote, request one clean delivery if possible, then hold repeated failures.
                if (issue not in ("ready", "no_author_receipt", "no_numeric_reference")
                        and self.max_calls - calls >= 2 and not any("training_check" in r for r in reviews)):
                    review.update(model_decision="PASS", decision="REVISE_TEACHER",
                                  author_feedback=delivery_request(question))
                    accepted = False
            if self.compare and accepted:
                review["evidence"] = check_comparison(review["feedback"], question, work,
                                                      locate_math=self.source_delivery, inline_math=self.inline_math,
                                                      citations=self.citations)
                if not review["evidence"]:
                    reviews.append(dict(call=calls, provisional=True, **review))
                    return finish("invalid_review")
            if not reviews:
                election["call"] = calls
                election["selected" if accepted else "repair_base"] = order[label]
            reviews.append(dict(call=calls, **review))
            if accepted:
                return finish("review_passed")
            if session:
                # Additional capacity is for evidence only. Never edit a blind submission.
                return finish("review_rejected")
            if ("disputed_observation" in material
                    and not material.get("execution", {}).get("observations")
                    and material["disputed_observation"].strip() == review["feedback"].strip()):
                # Same work, same objection. Keep both receipts and move to the
                # next exercise rather than buying identical exchanges.
                return finish("unresolved_dispute")
            if findings and (any(item["field"] == "svg" for item in findings)
                             or self.environment or patch_attempted):
                return finish("drawing_conflict")
            if self.max_calls - calls < 2:
                return finish("budget_exhausted")
            if findings:
                patched, edit = local_repair(self.port, calls + 1, initial, work, review["feedback"], findings)
                reviews[-1]["local_repair"] = edit
                calls += int(edit["attempted"])
                if patched is None:
                    return finish("drawing_conflict")
                patch_attempted = True
                work = patched
                anonymous = {"A": work}
                continue

            # Feedback belongs to the selected author. Discard the other branches.
            prior_drafts.append(work)
            context = initial
            sender = "delivery_check" if review.get("model_decision") else "reviewer"
            comment = dict(sender=sender, feedback=review["feedback"])
            if issues and sender == "reviewer":
                comment["delivery_issues"] = issues
            notes = dict(comment)
            if self.compare:
                previous = dict(draft=work, feedback=review["feedback"])
                if self.indexed:
                    previous.update(comment)
                notes["symbols"] = symbols
                if not self.initial_comparison and len(reviews) > 1:
                    notes.update(comparison_checks())
                else:
                    notes.update(reviewer_checks=observations[review_start:],
                                 teacher_checks=observations[author_start:review_start])
                context = [{"role": "system", "content": CONTINUE_TEACHER}]
                if self.keep_history:
                    context.extend([*lessons, initial[-1], *revisions])
                else:
                    context.append(initial[-1])
                author_start = len(observations)
            draft = {"role": "assistant", "content": work}
            feedback = {"role": "user", "name": sender, "content": _material(**notes)}
            if self.review_version:
                if self.environment:
                    author_start = len(observations)
                if coaching or (self.environment or {}).get("version") == ENVIRONMENT_VERSION:
                    focus = review.get("author_feedback", review["feedback"])
                    if natural_feedback:
                        revisions.extend([draft, {"role": "user", "name": "workflow",
                                                  "content": coaching["author"] + "\n" + focus}])
                    else:
                        revisions.extend(revision_request(work, focus, None, coaching=coaching))
                else:
                    revisions.extend(resume_work(work, review["feedback"]))
                repair = [*initial, *revisions]
            else:
                repair = [*context, draft, feedback]
            if self.keep_history:
                # The latest feedback carries all checks and symbol indices once.
                revisions.extend([draft, dict(feedback, content=_material(**comment))])
            message, failure = turn("teacher", repair, 2)
            if failure:
                return finish(failure)
            if unit:
                unit.advance(work, reviews[-1], calls)
            work = message["content"]
            anonymous = {"A": work}
