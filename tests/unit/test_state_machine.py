import re
from pathlib import Path

import pytest

from rescueai.core.errors import InvalidTransitionError
from rescueai.db.enums import JobStatus as S
from rescueai.recovery.state_machine import (
    ALLOWED_TRANSITIONS,
    assert_transition,
    can_transition,
    transition_pairs,
)

MIGRATION = next(
    (Path(__file__).resolve().parents[2] / "alembic" / "versions").glob(
        "*_execution_recovery_ai.py"
    )
)


def test_every_status_has_an_entry() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(S)


def test_final_success_and_cancel_are_terminal() -> None:
    assert ALLOWED_TRANSITIONS[S.SUCCEEDED] == frozenset()
    assert ALLOWED_TRANSITIONS[S.CANCELLED] == frozenset()


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (S.PENDING, S.QUEUED),
        (S.QUEUED, S.RUNNING),
        (S.PENDING, S.RUNNING),  # worker faster than the relay's commit
        (S.RUNNING, S.SUCCEEDED),
        (S.RUNNING, S.RETRY_SCHEDULED),
        (S.RETRY_SCHEDULED, S.PENDING),
        (S.FAILED, S.PENDING),
        (S.DEAD_LETTER, S.PENDING),
        (S.QUEUED, S.PENDING),
    ],
)
def test_legal_transitions(src: S, dst: S) -> None:
    assert can_transition(src, dst)
    assert_transition(src, dst)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (S.PENDING, S.SUCCEEDED),  # cannot succeed without running
        (S.PENDING, S.FAILED),
        (S.SUCCEEDED, S.PENDING),  # success is final: no retry of a succeeded job
        (S.CANCELLED, S.PENDING),
        (S.FAILED, S.RUNNING),  # a manual retry must go back through the outbox
        (S.RETRY_SCHEDULED, S.RUNNING),
        (S.DEAD_LETTER, S.SUCCEEDED),
    ],
)
def test_illegal_transitions_raise(src: S, dst: S) -> None:
    assert not can_transition(src, dst)
    with pytest.raises(InvalidTransitionError):
        assert_transition(src, dst)


def test_migration_trigger_matches_the_python_table() -> None:
    """The DB trigger holds a frozen copy of the table; they must never drift apart."""
    source = MIGRATION.read_text()
    frozen = set(re.findall(r"\('([A-Z_]+)','([A-Z_]+)'\)", source))
    assert frozen == set(transition_pairs())
