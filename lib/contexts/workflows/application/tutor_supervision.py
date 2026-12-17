"""Run a read-only batch investigation on the tutor's existing conversation runtime."""
from collections import Counter
import json

from jsonschema import Draft202012Validator

from lib.prompts.workflow_tutor_supervision import CHECK, FIND, FLAG, LEAD, READ, READER, SOLVE, SOLVER, SUMMARY
from ..domain.tutor_calculation import calculate
from .reviewer_session import ReviewerSession
from .tutor_dialogue import CALCULATOR, submit_turn

PAGE_SIZE = 12000
_SCHEMAS = {tool["function"]["name"]: Draft202012Validator(tool["function"]["parameters"])
            for tool in (CALCULATOR, FIND, READ, SOLVE, CHECK, FLAG)}


def _entry(row):
    return {k: v for k, v in row.items() if k not in ("sample_key", "case_id")}


def _index(rows):
    """Show both unusual and ordinary cases. All numbers remain addressable."""
    groups = Counter((tuple(item["status"] for item in row["runs"].values()), row.get("match")) for row in rows)
    changes = [row for row in rows if row.get("disagreement")]
    # Reserve space for cases with identical verdicts, including accepted drafts.
    selected = {row["number"]: row for row in changes[:6]}
    flagged = [row for row in rows if row.get("alerts")]
    flagged.sort(key=lambda row: row.get("export") != "exact")
    for row in flagged[:8]:
        selected[row["number"]] = row
    conflicts = [row for row in rows if row.get("match") == "mismatched"]
    for row in conflicts[:12]:
        selected[row["number"]] = row
    for row in sorted(rows, key=lambda row: -row["seconds"])[:4]:
        selected[row["number"]] = row
    for row in sorted(rows, key=lambda row: row["sample_key"]):
        if len(selected) >= 32:
            break
        selected[row["number"]] = row
    return dict(total=len(rows), sides=list(rows[0]["runs"]), different_decisions=len(changes),
                export_counts=dict(Counter(r["export"] for r in rows if "export" in r)),
                drafts_with_arithmetic_alerts=len(flagged),
                status_groups=[dict(statuses=list(key), match=match, count=n)
                               for (key, match), n in groups.items()],
                examples=[_entry(row) for _, row in sorted(selected.items())])


def investigation_queue(rows, report):
    """Keep machine signals independent of whether the lead remembered to log a concern."""
    flags = Counter(i["number"] for i in report["issues"])
    opened = set(report["opened"])
    full = set(report["all_pages_delivered"])
    for row in rows:
        number = row["number"]
        signals = []
        if row.get("alerts"):
            signals.append("arithmetic_alert")
        if row.get("match") == "mismatched":
            signals.append("reference_disagreement")
        if row.get("disagreement"):
            signals.append("decision_disagreement")
        if flags[number]:
            signals.append("lead_flag")
        if signals:
            yield dict(number=number, case_id=row["case_id"], export=row.get("export"),
                       signals=signals, status="unverified", opened=number in opened,
                       all_pages_delivered=number in full)


class SuperviseTutorBatch:
    """Investigation state belongs to this run. A tool can never edit its input."""
    compact = staticmethod(ReviewerSession.compact)

    def __init__(self, rows, read, question):
        self.keep_history = True
        self.index = _index(rows)
        self.rows = rows
        self.total = len(rows)
        self.read = read
        self.question = question
        self.opened = {}
        self.last_pages = {}
        self.seen = {}
        self.issues = []

    @staticmethod
    def available(tools, remaining):
        return [t for t in tools if remaining >= (3 if t in (CHECK, SOLVE) else 2)]

    def run(self, port, limit, focus=None):
        observations = []
        messages = [{"role": "system", "content": LEAD},
                    {"role": "user", "content": json.dumps(self.index, ensure_ascii=False)}]
        if focus:
            messages[1]["content"] += "\n\n本次调查目标\n" + focus
        tools = [READ, FLAG, CALCULATOR, SOLVE, CHECK]
        if len(self.index["examples"]) < self.total:
            tools.append(FIND)
        # Keep room for a text-only handoff. Never execute tool syntax emitted as prose.
        reserve = int(limit >= 4)
        calls, message, error = submit_turn(
            port, "batch_lead", messages, self.available(tools, limit - reserve),
            observations, calls=0, max_calls=limit, required=1, review_session=self,
            declared_only=True, recover_tags=False, reserve=reserve,
            delivery_note="汇总已取得的证据与局限。")
        if error == "incomplete_output" and observations and calls < limit:
            evidence = dict(focus=focus, index=self.index, observations=observations, issues=self.issues)
            handoff = [{"role": "system", "content": SUMMARY},
                       {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)}]
            calls, message, error = submit_turn(port, "batch_report", handoff, [], [], calls=calls,
                                                max_calls=limit, required=1, recover_tags=False)
        complete = [n for n, pages in self.opened.items() if len(pages) == self.last_pages[n]]
        return dict(status=error or "advisory", calls=calls, opened=sorted(self.opened),
                    all_pages_delivered=sorted(complete),
                    issues=self.issues, observations=observations,
                    report=message["content"] if message else "")

    def _page(self, number, page):
        if type(page) is not int or page < 1:
            raise ValueError("Expected a positive page")
        record = self.read(number)
        offset = (page - 1) * PAGE_SIZE
        if offset >= len(record):
            raise ValueError("Page outside the record")
        end = offset + PAGE_SIZE
        lines = record[offset:end].splitlines(keepends=True)
        self.opened.setdefault(number, {})[page] = lines
        self.last_pages[number] = (len(record) + PAGE_SIZE - 1) // PAGE_SIZE
        labelled = [f"{i} | {line.rstrip()}" for i, line in enumerate(lines, 1) if line.strip()]
        return dict(number=number, page=page, text="\n".join(labelled),
                    next_page=page + 1 if end < len(record) else None)

    def _find(self, status, match, export, alerts, page):
        selected = [r for r in self.rows if (not match or r.get("match") == match)
                    and (not export or r.get("export") == export)
                    and (not alerts or bool(r.get("alerts")) == (alerts == "yes"))
                    and (not status or r["runs"]["run"]["status"] == status)]
        offset = (page - 1) * 16
        return dict(count=len(selected), entries=[_entry(row) for row in selected[offset:offset + 16]],
                    next_page=page + 1 if offset + 16 < len(selected) else None)

    def _flag(self, number, page, line, reason):
        lines = self.opened[number].get(page, ())
        if not 1 <= line <= len(lines) or not lines[line - 1].strip():
            raise ValueError("Use a displayed line number on a page already read")
        quote = lines[line - 1].rstrip("\r\n")
        offset = (page - 1) * PAGE_SIZE + sum(map(len, lines[:line - 1]))
        row = self.rows[number - 1]
        issue = dict(number=number, case_id=row["case_id"], page=page, line=line, export=row.get("export"),
                     span=[offset, offset + len(quote)], quote=quote, reason=reason, status="unverified")
        self.issues.append(issue)
        return dict(number=number, logged=len(self.issues), quote=quote, status="unverified")

    def _prepare(self, request):
        function = request["function"]
        name = function["name"]
        args = json.loads(function["arguments"])
        error = next(_SCHEMAS[name].iter_errors(args), None)
        if error:
            raise ValueError(error.message[:256])
        if name == "calculate":
            return name, dict(expression=args["expression"], value=calculate(args["expression"]))
        for field in ("number", "line", "page"):
            if field in args:
                args[field] = int(args[field])
        if name != "find_cases" and args["number"] > self.total:
            raise ValueError("Unknown batch number")
        if name in ("flag_issue", "check_claim") and args["number"] not in self.opened:
            raise ValueError("Read the case before flagging or discussing its contents")
        if not args.get("reason", "ok").strip() or not args.get("doubt", "ok").strip():
            raise ValueError("Describe a specific concern")
        return name, args

    def _delegate(self, port, name, args, index):
        number = args["number"]
        if name == "solve_blind":
            system, task, role = SOLVER, self.question(number), "blind_solver"
        else:
            pages = self.opened[number]
            record = {f"page {p} of {self.last_pages[number]}": "".join(pages[p]) for p in sorted(pages)}
            system, task, role = READER, json.dumps(dict(record=record, **args), ensure_ascii=False), "claim_reader"
        prompt = [{"role": "system", "content": system}, {"role": "user", "content": task}]
        choice = port.submit(index, role, prompt, [])
        return ReviewerSession._reading(choice, dict(args, delegate=role), index)

    def collect(self, port, requests, calls, limit):
        results, lead_call = [], calls
        for request in requests:
            try:
                name, args = self._prepare(request)
                key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
                if key in self.seen:
                    results.append({"reused": True, "original_call": self.seen[key]})
                    continue
                if name == "find_cases":
                    result = self._find(**args)
                elif name == "read_case":
                    result = self._page(**args)
                elif name == "flag_issue":
                    result = self._flag(**args)
                else:
                    result = args
            except (KeyError, TypeError, ValueError, RecursionError) as exc:
                results.append({"error": str(exc) or "Invalid evidence request"})
                continue
            self.seen[key] = lead_call
            if name in ("check_claim", "solve_blind"):
                if calls + 1 >= limit:
                    results.append({"error": "One call reserved for summary"})
                    continue
                calls += 1
                result = self._delegate(port, name, args, calls)
            results.append(result)
        return calls, results
