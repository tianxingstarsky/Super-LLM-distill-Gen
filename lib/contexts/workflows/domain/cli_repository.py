"""Bounded repository views and literal edits. No execution, imports or filesystem here."""

import ast
import re
from difflib import unified_diff
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from .dialogue import dialogue_digest


def is_test_file(name):
    path = PurePosixPath(name)
    return (
        bool({"test", "tests", "testing"}.intersection(path.parts))
        or path.name.startswith("test_")
        or path.name in {"test.py", "tests.py", "conftest.py", "setup.py", "runtests.py", "sitecustomize.py"}
    )


class RepositoryDraft:
    def __init__(self, files, package):
        self.files = files
        self.package = package
        self.changes = {}

    @property
    def digest(self):
        return dialogue_digest(self.changes)

    def diff(self):
        def lines(value):
            return value.splitlines(keepends=True)

        return "".join(
            line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
            for path, text in sorted(self.changes.items())
            for line in unified_diff(lines(self.files[path]), lines(text), "a/" + path, "b/" + path)
        )

    def _file(self, path):
        if path not in self.files:
            raise ValueError("unknown_path")
        return self.changes.get(path, self.files[path])

    def read(self, path, first, last):
        first, last = int(first), int(last)
        lines = self._file(path).splitlines()
        if first < 1 or first > len(lines) or last < first:
            raise ValueError("invalid_line_range")
        result = []
        size = 0
        for number in range(first, min(last, len(lines), first + 399) + 1):
            line = f"{number} {lines[number - 1]}"
            if result and size + len(line) > 24000:
                break
            result.append(line[:24000])
            size += len(line)
        return {"lines": "\n".join(result), "last": first + len(result) - 1, "file_lines": len(lines)}

    def search(self, text, path_filter, *, patterns=False):
        needle, scope = text.casefold(), path_filter.casefold()
        wildcard = patterns and any(c in scope for c in "*?[")
        matches = []
        for name in self.files:
            if scope not in name.casefold() and not (wildcard and fnmatchcase(name.casefold(), scope)):
                continue
            if not needle or needle in name.casefold():
                matches.append(name)
            if needle:
                for i, line in enumerate(self._file(name).splitlines(), 1):
                    if needle in line.casefold():
                        matches.append(f"{name}:{i}: {line.strip()[:200]}")
                        if len(matches) >= 90:
                            break
            if len(matches) >= 90:
                return {"matches": matches, "narrow_search": True}
        return {"matches": matches}

    def edit(self, path, before, after):
        source = self._file(path)
        if not path.startswith(self.package + "/") or is_test_file(path) or ".." in PurePosixPath(path).parts:
            raise ValueError("read_only_path")
        if not before or before == after or source.count(before) != 1:
            raise ValueError("expected_one_exact_match")
        candidate = source.replace(before, after, 1)
        if not candidate.strip():
            raise ValueError("empty_module")
        if len(candidate) > len(self.files[path]) + 65536:
            raise ValueError("edit_too_large")
        try:
            ast.parse(candidate)
        except (SyntaxError, ValueError, RecursionError) as exc:
            return {"error": "not_applied", "line": getattr(exc, "lineno", None), "detail": str(exc)[:350]}
        if candidate == self.files[path]:
            self.changes.pop(path, None)
        else:
            self.changes[path] = candidate
        return {"edited": path, "files_changed": len(self.changes)}


class RepositoryHistory:
    """Keep the edit tree small and attach observations to content, including after a restore."""

    def __init__(self, draft, *, runner=None):
        self.draft = draft
        self.runner = runner
        self.initial = draft.changes.copy()
        self.current = 0
        self.revisions = [dict(revision=0, parent=None, digest=draft.digest)]
        self.by_digest = {draft.digest: 0}
        self.checks = {}
        self.retired = []
        self.observations = {}

    def edit(self, **edit):
        result = self.draft.edit(**edit)
        if "edited" not in result:
            return result
        digest = self.draft.digest
        if digest in self.by_digest:
            self.current = self.by_digest[digest]
            return dict(result, revisited=True)
        revision = len(self.revisions)
        self.revisions.append(dict(revision=revision, parent=self.current, digest=digest, edit=edit))
        self.by_digest[digest] = self.current = revision
        return result

    def restore(self, revision):
        if not 0 <= revision < len(self.revisions):
            raise ValueError("unknown_revision")
        # Retain one exact edit per revision instead of copying large modules on every change.
        branch = []
        node = self.revisions[revision]
        while node["parent"] is not None:
            branch.append(node["edit"])
            node = self.revisions[node["parent"]]
        restored = RepositoryDraft(self.draft.files, self.draft.package)
        restored.changes = self.initial.copy()
        for edit in reversed(branch):
            restored.edit(**edit)
        if restored.digest != self.revisions[revision]["digest"]:
            raise ValueError("revision_replay_mismatch")
        self.draft.changes = restored.changes
        self.current = revision

    def validate_check(self, code):
        if len(self.checks) >= 2 and code not in self.checks:
            return "Two retained checks already exist. Use retain=false for exploration."
        try:
            if any(isinstance(node, ast.Assert) for node in ast.walk(ast.parse(code))):
                return None
        except (ValueError, SyntaxError, RecursionError) as error:
            if self.runner:
                return f"Invalid script. Correct and resubmit. {str(error)[:250]}"
        return "Retain a Python script containing an assert. Use retain=false for exploration."

    def retain(self, code):
        if code not in self.checks:
            number = len(self.retired) + len(self.checks) + 1
            self.checks[code] = dict(check=number, revision=self.current, code=code)
        return self.checks[code]["check"]

    def retire(self, check, reason):
        if not reason.strip():
            raise ValueError("explain_which_expectation_was_wrong")
        code = next((code for code, row in self.checks.items() if row["check"] == check), None)
        if code is None:
            raise ValueError("unknown_check")
        self.retired.append(
            dict(
                self.checks.pop(code),
                retired_revision=self.current,
                reason=reason,
                status=self.status(self.current, code),
            )
        )
        return {"retired": check}

    def status(self, revision, code):
        run = self.observations.get((revision, code))
        if run is None or run["exit_code"] not in (0, 1):
            return "unknown"
        return "passed" if run["exit_code"] == 0 else "failed"

    def checked(self, revision):
        return all(self.status(revision, code) == "passed" for code in self.checks)

    def missing_checks(self):
        return any((self.current, code) not in self.observations for code in self.checks)

    def check_statuses(self, revision):
        return {str(c["check"]): self.status(revision, code) for code, c in self.checks.items()}

    def public_status(self, public, digest):
        if digest not in public:
            return "untested"
        if self.runner:
            return suite_evidence(self.runner, public[digest])["status"]
        return {0: "passed", 1: "failed"}.get(public[digest]["exit_code"], "unknown")

    def last_passing_revision(self, public):
        empty = dialogue_digest({})
        for digest in reversed(public):
            revision = self.by_digest[digest]
            if digest != empty and self.public_status(public, digest) == "passed" and self.checked(revision):
                return revision
        return None

    def report(self, public, *, audit=False):
        rows = []
        for node in self.revisions:
            revision, digest = node["revision"], node["digest"]
            recent = revision >= len(self.revisions) - 16 or revision in (0, self.current)
            if not audit and not recent and digest not in public:
                continue
            row = dict(node)
            if not audit:
                row.pop("digest")
                row["path"] = row.pop("edit", {}).get("path")
            row["public"] = self.public_status(public, digest)
            row["checks"] = self.check_statuses(revision)
            rows.append(row)
        retained = [
            dict(check, status=self.status(self.current, code)) for code, check in self.checks.items()
        ]
        if not audit:
            for check in retained:
                check["code"] = check["code"][:600]
        report = dict(revisions=rows, retained_checks=retained, total_revisions=len(self.revisions))
        if audit:
            report.update(revision=self.current, digest=self.draft.digest, retired_checks=self.retired)
        return report


def _test_bodies(source):
    """Match selected pytest functions by qualified name, ignoring comments and line moves."""
    bodies = {}
    try:
        module = ast.parse(source)
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("cannot_inspect_pytest_module") from exc
    for node in module.body:
        if isinstance(node, ast.ClassDef):
            for method in node.body:
                if isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef):
                    bodies[f"{node.name}::{method.name}"] = ast.dump(method)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            bodies[node.name] = ast.dump(node)
    return bodies


def _changed_tests(original, overlay):
    for path, source in overlay.items():
        before = _test_bodies(original.get(path, ""))
        for name, body in _test_bodies(source).items():
            if name.split("::")[-1].startswith("test_") and before.get(name) != body:
                yield f"{path}::{name}"


def split_pytest_targets(targets, original, overlay, supplement=()):
    """The patched suite remains exhaustive. Never ask the author to preserve superseded assertions."""
    index = {}
    public = []
    for target in targets:
        path, _, name = target.partition("::")
        if not name:
            raise ValueError("named_pytest_targets_required")
        if path not in index:
            before = _test_bodies(original.get(path, ""))
            after = _test_bodies(overlay[path]) if path in overlay else before
            index[path] = before, after
        before, after = index[path]
        if name not in after:
            raise ValueError("unknown_patched_test")
        if before.get(name) == after[name]:
            public.append(target)
    if not public or len(set(targets)) != len(targets):
        raise ValueError("invalid_patched_test_selection")
    selection = {"public": public, "holdout": list(targets)}
    covered = set(targets).union(supplement)
    additional = sorted(
        t
        for t in _changed_tests(original, overlay)
        if t not in covered and t.partition("::")[0] not in covered
    )
    if additional:
        selection["additional"] = additional
    return selection


def _django_counts(output):
    matches = re.findall(r"^Ran (\d+) tests? in .*?\n\s*(OK|FAILED)(?: \(([^)]+)\))?\s*$", output, re.M)
    if len(matches) != 1:
        return {}
    total, status, details = matches[0]
    counts = {k.strip(): int(v) for k, v in re.findall(r"([a-z ]+)=(\d+)", details)}
    return dict(
        total=int(total),
        failures=counts.get("failures", 0),
        skipped=counts.get("skipped", 0) + counts.get("expected failures", 0),
        errors=counts.get("errors", 0),
        ok=status == "OK",
    )


def _pytest_counts(output):
    lines = [s.strip() for s in output.splitlines() if s.strip()]
    if not lines or not re.search(r" in [\d.]+s(?: .*)?$", lines[-1]):
        return {}
    counts = {
        k: int(v)
        for v, k in re.findall(
            r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected)\b", lines[-1]
        )
    }
    return dict(
        total=sum(counts.values()),
        failures=counts.get("failed", 0),
        errors=counts.get("error", 0) + counts.get("errors", 0),
        skipped=sum(counts.get(k, 0) for k in ("skipped", "xfailed", "xpassed", "deselected")),
        ok=counts.get("passed", 0) > 0 and counts.get("failed", 0) == 0,
    )


def suite_evidence(runner, run):
    counts = _django_counts(run["stderr"]) if runner == "django" else _pytest_counts(run["stdout"])
    exit_code = run["exit_code"]
    if not counts or not counts["total"] or counts["errors"] or counts["skipped"]:
        status = "inconclusive"
    elif exit_code == 0 and counts["ok"] and not counts["failures"]:
        status = "passed"
    elif exit_code == 1 and not counts["ok"] and counts["failures"]:
        status = "failed"
    else:
        status = "inconclusive"
    return dict(status=status, exit_code=exit_code, **counts)


def repository_verdict(baseline, candidate, submitted):
    """Keep public regressions, hidden defect evidence and the delivery decision distinct."""
    if baseline["public"]["status"] != "passed" or baseline["holdout"]["status"] != "failed":
        return "baseline_inconclusive"
    if not submitted:
        return "incomplete"
    if set(candidate) != set(baseline):
        return "missing_evidence"
    for key, original in baseline.items():
        observed = candidate[key]
        if observed["status"] != "passed":
            return key + "_" + observed["status"]
        if observed["total"] != original.get("total"):
            return key + "_count_changed"
    return "checks_passed"
