"""Index terminal observations without running commands or deciding task success."""
import json
import re

from lib.domain.workflow_quality import tool_error_flag
from lib.domain.reasoning_fields import REASONING_FIELDS
from lib.domain.training_surface import training_surface_internal_process_issue
from .agent_execution import trajectory_counts
from .agent_trajectory_optimization import recorded_action_pairs, recorded_agent_issue
from .dialogue import dialogue_digest


_SHELLS = {"bash", "shell", "shell_command", "exec_command", "run_command", "terminal", "powershell"}
_CODES = ("exit_code", "exitCode", "returncode")
# Point the editor at lines already present in the observation. Even a real
# test runner's summary need not be the return status of the enclosing pipe.
_SUMMARY = re.compile(
    r"^(?:Tests:|Test Suites:|No tests found\b|FAIL |FAILED |Ran \d+ tests? in |"
    r"Process (?:exited with code|running with session ID) |"
    r"=+\s*\d+ (?:failed|passed|errors?|skipped)\b|\d+ (?:failed|passed|errors?|skipped) in )"
)


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_field")
    return result


def _receipt(message, command):
    text = message.get("content") or ""
    failed, issue = tool_error_flag(message)
    codes = {key: message[key] for key in _CODES if key in message}
    # Some datasets serialize a result envelope into content. Plain stdout
    # can also contain JSON, so require the echoed command and a stream.
    if text.lstrip().startswith("{") and any(field in text for field in _CODES):
        try:
            envelope = json.loads(text, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            envelope = None
        if (isinstance(envelope, dict) and set(envelope) == {"exit_code", "error"} and envelope["exit_code"] is None
                and isinstance(envelope["error"], str) and envelope["error"].strip() and not codes and not issue):
            return {"state": "tool_error", "issue": "reported_error_without_exit"}
        if (isinstance(envelope, dict) and "command" in envelope
                and any(key in envelope for key in ("output", "stdout", "stderr"))
                and any(key in envelope for key in _CODES)):
            if envelope["command"] != command or not command:
                return {"state": "conflict", "issue": "command_mismatch"}
            codes.update({"content." + key: envelope[key] for key in _CODES if key in envelope})
    if issue or any(type(code) is not int for code in codes.values()) or len(set(codes.values())) > 1:
        return {"state": "conflict", "issue": issue or "invalid_exit_code"}
    fields = {}
    if codes:
        code = next(iter(codes.values()))
        fields = {"exit_code": code, "code_fields": list(codes)}
    if failed:
        return {**fields, "state": "tool_error"}
    if codes:
        return {**fields, "state": "nonzero_exit" if code else "zero_exit"}
    return {"state": "unknown"}


def cli_events(history, pairs):
    """Only a previously observed identical request within one user turn can be linked."""
    requests = {}
    user_turn = None
    for index, message in enumerate(history):
        if message["role"] == "user":
            user_turn = index
        for call in message.get("tool_calls", message.get("toolCalls", [])):
            if call["function"]["name"] in _SHELLS:
                requests[call["id"]] = (user_turn, call["function"]["arguments"])
    prior, events = {}, []
    for pair in pairs:
        if pair["tool_call_id"] not in requests:
            continue
        turn, raw = requests[pair["tool_call_id"]]
        observation = history[pair["observation"]]
        try:
            args = json.loads(raw, object_pairs_hook=_unique_fields)
        except ValueError:
            events.append({**pair, "state": "conflict", "issue": "ambiguous_arguments"})
            continue
        command = args.get("command", args.get("cmd", args.get("argv")))
        event = {**pair, **_receipt(observation, command)}
        lines = [i for i, line in enumerate((observation.get("content") or "").splitlines(), 1)
                 if _SUMMARY.match(line.lstrip())]
        if lines:
            event["log_lines"] = lines
        if command and isinstance(command, (str, list)) and event["state"] not in ("conflict", "tool_error"):
            key = (turn, pair["name"], dialogue_digest(args))
            last_action, last_observation = prior.get(key, (None, None))
            if last_observation is not None and last_observation < pair["action"]:
                event["same_request_after"] = last_observation
            # Concurrent identical calls have no unique predecessor.
            prior[key] = (pair["action"], None if last_action == pair["action"] else pair["observation"])
        events.append(event)
    return events


def _explanation(message):
    return next((message[k] for k in REASONING_FIELDS if message.get(k)), "")


def _reasoning_findings(messages):
    """Reuse the export rule against the evidence visible at that turn only."""
    for index, message in enumerate(messages):
        if message["role"] != "assistant" or not (text := _explanation(message)):
            continue
        # Only materialize the visible prefix for possible hits in long traces.
        if not training_surface_internal_process_issue(text):
            continue
        prefix = messages[:index]
        if issue := training_surface_internal_process_issue(text, visible_messages=prefix):
            refs = [f"R{i}" for i, line in enumerate(text.splitlines(), 1)
                    if training_surface_internal_process_issue(line, visible_messages=prefix)]
            yield {"message_index": index, "issue": issue, "refs": refs}


def index_cli_turn(payload, *, target_existing_issue=False):
    """Only the selected turn owns issue references. Earlier turns are evidence only."""
    history = payload["history"]
    pairs = recorded_action_pairs(history)
    events = cli_events(history, pairs)
    if not events:
        return payload
    if target_existing_issue:
        finding = next(_reasoning_findings(history), None)
        if finding:
            # Use the normal single edit on the affected step, never feed its
            # future result or the eventual answer back into that decision.
            index = finding["message_index"]
            payload = {**payload, "message_index": index, "recorded_response": history[index],
                       "history": history[:index], "reasoning_issue": finding}
            pairs = [pair for pair in pairs if pair["observation"] < index]
            events = [event for event in events if event["observation"] < index]
    response = payload["recorded_response"]
    explanation = _explanation(response)
    refs = {f"{prefix}{n}": line for prefix, text in (("A", response.get("content") or ""), ("R", explanation))
            for n, line in enumerate(text.splitlines(), 1) if line.strip()}
    return {**payload, "action_pairs": pairs, "cli_events": events, "quote_refs": refs}


def inspect_cli_trajectory(sample):
    """Public, read-only report. Keep each command and output in the source transcript."""
    report = {"id": sample.get("id", ""), "status": "invalid", "events": []}
    messages = sample.get("messages")
    # Partial windows may still have a measurable length. Never promote raw
    # counts into paired observations or a successful execution.
    if isinstance(messages, list) and messages and all(
        isinstance(m, dict) and isinstance(m.get("role"), str)
        and isinstance(m.get("tool_calls", m.get("toolCalls", [])), list) for m in messages
    ):
        report["trajectory"] = trajectory_counts(messages)
    if issue := recorded_agent_issue(sample, allow_observed_prefix=True):
        return {**report, "issue": issue}
    events = cli_events(messages, recorded_action_pairs(messages))
    return {**report, "status": "indexed" if events else "no_cli", "events": events,
            "has_final_response": messages[-1]["role"] == "assistant",
            "reasoning_findings": list(_reasoning_findings(messages)) if events else [],
            "source_messages_sha256": dialogue_digest(messages), "source_outcome": "unknown"}
