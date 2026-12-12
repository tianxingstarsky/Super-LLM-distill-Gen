"""Bind the optional isolated notebook only when explicitly checking an archived batch."""
from lib.contexts.workflows.infrastructure.tutor_code import check_code_batch
from lib.contexts.workflows.infrastructure.tutor_notebook import make_notebook


def check_tutor_code(run, checks):
    return check_code_batch(run, checks, make_notebook())
