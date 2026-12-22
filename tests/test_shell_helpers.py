"""The input box helper itself: it takes its screen snapshot from a side thread, which must never leave the box waiting."""

import threading
import time

import pytest
from prompt_toolkit.renderer import Renderer

from shell_helpers import drive, make_session, no_real_cli, type_into_box  # noqa: F401


def hide_screen(monkeypatch, times: float) -> list[int]:
    """The side thread sees no rendered screen `times` times; the app's own thread is not affected. Returns a list that
    grows by one each time it did."""
    real = Renderer.last_rendered_screen.fget
    hidden: list[int] = []

    def screen(self):
        if threading.current_thread() is not threading.main_thread() and len(hidden) < times:
            hidden.append(1)
            return None
        return real(self)

    monkeypatch.setattr(Renderer, "last_rendered_screen", property(screen))
    return hidden


def test_drive_raises_what_went_wrong_on_its_side_thread_and_still_ends_the_shell(tmp_path):
    with pytest.raises(TypeError):
        drive(make_session(tmp_path), [(0.0, ""), ("not a number", "")])  # the side thread's sleep fails


def test_a_screen_that_is_missing_for_a_moment_is_waited_for(tmp_path, monkeypatch):
    hidden = hide_screen(monkeypatch, times=1)
    result, screen, _ = type_into_box(make_session(tmp_path), "hello")
    assert len(hidden) == 1
    assert result == "hello" and any("hello" in line for line in screen)


def test_a_screen_that_never_appears_fails_with_the_reason_instead_of_hanging(tmp_path, monkeypatch):
    hide_screen(monkeypatch, times=float("inf"))
    t0 = time.monotonic()
    with pytest.raises(AssertionError, match="had no rendered screen"):
        type_into_box(make_session(tmp_path), "hello")
    assert time.monotonic() - t0 < 15
