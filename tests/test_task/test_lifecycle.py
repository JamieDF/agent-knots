from copy import deepcopy

from agent_knots.task.lifecycle import describe_task_edit
from agent_knots.task.models import Task


def test_credential_edits_are_described_for_the_working_agent():
    before = Task(id="T-1", title="Task", required_credentials=["gh"])
    after = deepcopy(before)
    after.required_credentials = ["aws"]

    note = describe_task_edit(before, after)

    assert "- credential added: aws" in note
    assert "- credential removed: gh" in note
