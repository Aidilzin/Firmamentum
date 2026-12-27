"""The one record the input box and Tab completion live on (state.BoxState): they work from it alone, with no session behind it."""

import dataclasses

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory

from orch.live import Activity
from orch.shell.complete import OrchCompleter
from orch.shell.inputbox import InputBox
from orch.theme import Theme
from shell_helpers import RUN_ID, make_run, rig


class Held:
    """A source that only hands out the record it was given, as a front end on another thread gets it."""

    def __init__(self, state):
        self.state = state

    def box_state(self):
        return self.state


def names(source, text):
    return [c.text for c in OrchCompleter(source).get_completions(Document(text), CompleteEvent())]


def test_completion_from_the_record_offers_what_the_session_offers(tmp_path):
    steps = {"s1": {"status": "awaiting_approval", "title": "Touch config", "tokens": 0}}
    make_run(tmp_path, status="paused", steps=steps)
    make_run(tmp_path, "proj2", run_id="20261121T000000Z-elsewhere", status="failed")
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/use @last")
    held = Held(r.shell.box_state())
    r.run("/repo other")  # the record does not follow: a new one would replace it
    for text, expected in {"/status ": ["@last", RUN_ID], "/approve ": ["s1"], "/repo ": ["demo", "other"], "/plan --repo o": ["other"]}.items():
        got = names(held, text)
        assert set(expected) <= set(got), (text, got)


def test_a_record_cannot_be_changed(tmp_path):
    with pytest.raises(dataclasses.FrozenInstanceError):
        rig(tmp_path).shell.box_state().working = True


def test_the_box_follows_the_record_it_is_given(tmp_path):
    first = rig(tmp_path).shell.box_state()
    held = Held(first)
    box = InputBox(held, InMemoryHistory(), OrchCompleter(held))
    assert (box.job_active(), box.queue_waits(), box.theme) == (False, False, first.theme)
    a = Activity("builder", "forging", 0.0, step_id="s2")
    held.state = dataclasses.replace(first, theme=Theme("light"), activity=a, working=True, job_active=True, queue_waits=True)
    assert (box.job_active(), box.queue_waits(), box.theme.name) == (True, True, "light")
