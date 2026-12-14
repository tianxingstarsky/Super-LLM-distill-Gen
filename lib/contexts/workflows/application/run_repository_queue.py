"""A frozen incumbent owns delivery. A challenger can affect only future, unrelated jobs."""

from .evolve_repository import propose_repository_evolution, repository_trial_lessons
from ..domain.repository_evolution import (
    comparable_repository_control,
    compare_repository_trials,
    exploration_arms,
    repository_evolution_decision,
    select_repository_arm,
)


class RepositoryStopRequested(Exception):
    """The current plan stays pending, including a completed control arm."""


class RunRepositoryQueue:
    def __init__(self, *, worker, evolve_after, trial_size, matts="off"):
        self.worker = worker
        self.evolve_after = evolve_after
        self.trial_size = trial_size
        self.matts = matts

    def learn(self, store):
        cycle = store.begin_cycle(
            self.evolve_after, before_reserve=self.worker.check_model
        )
        if not cycle:
            return
        self.worker.progress("learning", cycle=cycle["id"])
        try:
            proposal = propose_repository_evolution(
                self.worker.bank(), cycle["failures"], parent_id=cycle["parent"]
            )
            lessons = repository_trial_lessons(proposal)
            self.worker.record_proposal(cycle, lessons)
        except Exception as error:
            # Optional induction must never block unrelated repairs or buy the batch again.
            self.worker.note_failure("learning", error, cycle=cycle["id"])
            store.end_cycle(cycle["id"], [], type(error).__name__)
        else:
            store.end_cycle(cycle["id"], lessons)

    def process(self, store):
        try:
            self._drain(store)
        except RepositoryStopRequested:
            return

    def _drain(self, store):
        if not self.worker.stopping():
            self.learn(store)
        for key, row in store.pending():
            if self.worker.stopping():
                return
            self.worker.progress("preparing", key=key)
            record, issues, failure, decision = None, [], None, None
            try:
                pack = self.worker.load(row)
                plan = store.plan(key, pack)
                # An edition trial always compares two single attempts. Neither its
                # examples nor its patch can participate in stable delivery.
                explore = self.matts != "off" and not plan["trial"] and not plan.get("exclude_comparison")
                draft = {}
                capture = dict(capture_draft=draft.update) if explore else {}
                control = self.worker.run(key, pack, "control", plan["stable"], **capture)
                status = control["summary"]["status"]
                selected = "control" if status == "checks_passed" else None
                arms = exploration_arms(self.matts, control["summary"]) if explore else ()
                if arms:
                    selected, failure = self.explore(key, pack, plan, control, draft, arms)
                if selected:
                    record = dict(
                        key=key,
                        project=row["project"],
                        status="checks_passed",
                        issue=plan["issue"],
                        pack=pack.digest,
                        lessons=plan["stable"],
                        submission=f"jobs/{key}/{selected}/submission.json",
                    )
                else:
                    issues.append(status)
                    if not failure and self.evolve_after and control["summary"]["usage"]["calls"]:
                        failure = self.worker.failure(key, control)
            except RepositoryStopRequested:
                raise
            except Exception as error:
                issues.append(self.worker.job_error(key, "control", error))
            else:
                if plan["trial"] and comparable_repository_control(control["summary"]):
                    if self.worker.stopping():
                        return
                    decision = self.compare(key, pack, plan, control)
            store.complete(key, record, issues, failure, decision)
            if not self.worker.stopping():
                self.learn(store)

    def explore(self, key, pack, plan, control, draft, arms):
        attempts = {"control": control["summary"]}
        errors = {}
        for name in arms:
            if self.worker.stopping():
                raise RepositoryStopRequested()
            try:
                attempt = self.worker.run(
                    key, pack, name, plan["stable"], exploration=name,
                    resume_draft=draft if name == "refine" else None,
                )
                attempts[name] = attempt["summary"]
            except RepositoryStopRequested:
                raise
            except Exception as error:
                errors[name] = self.worker.job_error(key, name, error)
        selected = select_repository_arm(attempts)
        observation = None
        if self.evolve_after and len(attempts) > 1:
            try:
                observation = self.worker.contrast(key, attempts)
            except Exception as error:
                errors["contrast"] = self.worker.job_error(key, "contrast", error)
        self.worker.record_selection(
            key, mode=self.matts, selected=selected, errors=errors,
            outcomes={name: attempt["status"] for name, attempt in attempts.items()},
            contrast=bool(observation),
        )
        return selected, observation

    def compare(self, key, pack, plan, control):
        trial = plan["trial"]
        try:
            candidate = self.worker.run(key, pack, "trial", trial["lessons"])
            # The queue excludes every prior observed issue when freezing this plan.
            comparison = compare_repository_trials(
                control, candidate, source_issues=trial["sources"]
            )
        except RepositoryStopRequested:
            raise
        except Exception as error:
            reason = self.worker.job_error(key, "trial", error)
            comparison = dict(issue=plan["issue"], status="inconclusive", reason=reason)
        comparison["job"] = key
        comparisons = [*trial["comparisons"], comparison]
        decision = repository_evolution_decision(
            comparisons, minimum_trials=self.trial_size
        )
        return trial["id"], comparisons, decision
