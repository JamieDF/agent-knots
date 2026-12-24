"""A task is Blocked while its agent waits on the user's answer
(ask_user), and goes back to in progress once they answer."""

from types import SimpleNamespace

import pytest

from agent_knots.storage import task_store
from agent_knots.task.lifecycle import clear_waiting_on_user, mark_waiting_on_user
from agent_knots.task.models import Task, TaskStatus


@pytest.fixture
def task():
    t = Task(id="T-wait-1", title="Persist transcripts", status=TaskStatus.IN_PROGRESS)
    task_store().create(t)
    return t


def _session(task_id, advisory=False):
    return SimpleNamespace(id="s1", name="brisk-otter", task_id=task_id, advisory=advisory)


def test_question_blocks_the_task_and_answer_unblocks_it(task):
    assert mark_waiting_on_user(_session(task.id), "Where should transcripts live?", ["A", "B"])
    blocked = task_store().get(task.id)
    assert blocked.status == TaskStatus.BLOCKED
    assert blocked.progress[-1].blocker.question == "Where should transcripts live?"
    assert blocked.progress[-1].blocker.options == ["A", "B"]

    clear_waiting_on_user(_session(task.id), "A")
    back = task_store().get(task.id)
    assert back.status == TaskStatus.IN_PROGRESS
    assert back.progress[-1].resolution == "A"


def test_cancellation_unblocks_the_task_without_an_answer(task):
    mark_waiting_on_user(_session(task.id), "Continue?", None)

    clear_waiting_on_user(_session(task.id), "", cancelled=True)

    back = task_store().get(task.id)
    assert back.status == TaskStatus.IN_PROGRESS
    assert back.progress[-1].entry == "Cancelled; back in progress."
    assert back.progress[-1].resolution == ""
    assert back.progress[-1].caller == "agent-knots"


def test_advisory_agent_does_not_block_the_task(task):
    assert not mark_waiting_on_user(_session(task.id, advisory=True), "Looks fine?", None)
    assert task_store().get(task.id).status == TaskStatus.IN_PROGRESS


def test_only_an_in_progress_task_is_blocked(task):
    task_store().set_status(task.id, TaskStatus.REVIEW, actor="human")
    assert not mark_waiting_on_user(_session(task.id), "Anything else?", None)
    assert task_store().get(task.id).status == TaskStatus.REVIEW


def test_a_task_moved_on_meanwhile_keeps_its_new_status(task):
    mark_waiting_on_user(_session(task.id), "Where?", None)
    task_store().set_status(task.id, TaskStatus.ABANDONED, actor="human")
    clear_waiting_on_user(_session(task.id), "A")
    assert task_store().get(task.id).status == TaskStatus.ABANDONED


def test_no_task_is_a_no_op():
    assert not mark_waiting_on_user(_session(""), "Hello?", None)
    clear_waiting_on_user(_session(""), "hi")


def test_a_different_blocker_logged_since_is_left_alone(task):
    from agent_knots.task.models import Blocker, ProgressEntry

    mark_waiting_on_user(_session(task.id), "Where?", None)
    task_store().log_progress(task.id, ProgressEntry(
        status=TaskStatus.BLOCKED, entry="Needs a key", blocker=Blocker(description="Needs a key"), caller="human",
    ))
    clear_waiting_on_user(_session(task.id), "A", "Where?")
    still = task_store().get(task.id)
    assert still.status == TaskStatus.BLOCKED
    assert still.progress[-1].entry == "Needs a key"
