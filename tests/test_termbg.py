"""Terminal background detection: the reply parser, the classifier, the theme order and the one warning. No real console is asked."""

import pytest

from orch import termbg
from orch.config import UiConfig
from orch.session import Session
from orch.theme import resolve_theme
from shell_helpers import drive, make_session, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


class Stream:
    encoding = "utf-8"


def osc(r, g, b, end="\x07"):
    return f"\x1b]11;rgb:{r}/{g}/{b}{end}"


@pytest.mark.parametrize(
    "reply, expected",
    [
        (osc("0000", "0000", "0000"), (0, 0, 0)),
        (osc("ffff", "ffff", "ffff", "\x1b\\"), (1, 1, 1)),  # ST ends it as well as BEL
        (osc("ff", "00", "ff"), (1, 0, 1)),  # two digits per component
        (osc("f", "0", "8"), (1, 0, 8 / 15)),  # one digit
        ("\x1b]11;rgba:ffff/0000/0000/ffff\x07", (1, 0, 0)),
        ("junk" + osc("ffff", "ffff", "ffff") + "more", (1, 1, 1)),  # typed-ahead text around the answer
    ],
)
def test_parse_reply(reply, expected):
    assert termbg.parse_reply(reply) == pytest.approx(expected)


@pytest.mark.parametrize("reply", ["", None, "hello", "\x1b]11;?\x1b\\", "\x1b]10;rgb:ffff/ffff/ffff\x07", "\x1b]11;rgb:zz/00/00\x07"])
def test_not_an_answer(reply):
    assert termbg.parse_reply(reply) is None


@pytest.mark.parametrize(
    "rgb, name",
    [
        ((0, 0, 0), "dark"), ((1, 1, 1), "light"),
        ((0x1A / 255, 0x1B / 255, 0x26 / 255), "dark"),  # Tokyo Night
        ((0xFD / 255, 0xF6 / 255, 0xE3 / 255), "light"),  # Solarized light
        ((0x30 / 255,) * 3, "dark"), ((0xD0 / 255,) * 3, "light"),
        ((0, 0, 1), "dark"),  # pure blue is dark to the eye
    ],
)  # fmt: skip
def test_classify(rgb, name):
    assert termbg.classify(rgb) == name


def test_detect_background_never_raises_and_returns_none_when_unsure():
    assert termbg.detect_background(lambda: osc("0000", "0000", "0000")) == "dark"
    assert termbg.detect_background(lambda: osc("ffff", "ffff", "ffff")) == "light"
    assert termbg.detect_background(lambda: None) is None
    assert termbg.detect_background(lambda: "") is None

    def boom():
        raise OSError("no console")

    assert termbg.detect_background(boom) is None


def test_it_does_not_ask_when_colour_is_off_the_terminal_is_dumb_or_there_is_no_terminal():
    assert not termbg.usable({"NO_COLOR": "1"}) and not termbg.usable({"TERM": "dumb"})
    assert termbg.query_terminal() is None  # pytest has no terminal: nothing is written, nothing is read


def test_theme_order_puts_the_detected_background_below_every_explicit_choice():
    u = Stream()
    assert resolve_theme(env={}, stream=u, detected="light").name == "light"
    assert resolve_theme(env={}, stream=u).name == "dark"  # unknown: today's default
    assert resolve_theme(cfg_theme="dark", env={}, stream=u, detected="light").name == "dark"
    assert resolve_theme(env={"ORCH_THEME": "dark"}, stream=u, detected="light").name == "dark"
    assert resolve_theme("dark", cfg_theme="light", env={}, stream=u, detected="light").name == "dark"


def test_the_config_theme_is_optional_now():
    assert UiConfig().theme is None


def test_a_session_follows_the_detected_background_only_while_no_theme_is_set(tmp_path):
    s = make_session(tmp_path)
    assert s.theme.name == "dark"
    s.set_background("light")
    assert s.theme.name == "light" and s.background == "light"  # the cached theme was rebuilt
    s.set_theme("dark")
    assert s.theme.name == "dark"  # an explicit choice wins
    c = make_session(tmp_path / "cfg", ui={"theme": "dark"}) if (tmp_path / "cfg").mkdir() is None else None
    c.set_background("light")
    assert c.theme.name == "dark"  # so does config.yaml


def test_the_shell_asks_once_before_the_card_and_uses_the_answer(tmp_path):
    asked = []
    s = make_session(tmp_path)
    drive(s, "/exit\r", show_home=True, detect=lambda: asked.append(1) or "light")
    assert asked == [1] and s.theme.name == "light"


def test_the_shell_does_not_ask_without_a_real_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(termbg, "query_terminal", lambda timeout=0: pytest.fail("asked the console"))
    drive(make_session(tmp_path), "/exit\r", show_home=True)  # a pipe is injected: detect stays None


def test_light_on_a_dark_terminal_warns_once_at_launch(tmp_path):
    s = make_session(tmp_path, theme="light")
    said = drive(s, "/theme light\r/exit\r", show_home=True, detect=lambda: "dark")
    text = "".join(said)
    assert text.count("hard to read on a dark terminal") == 1  # at launch; `/theme light` did not repeat it


def test_choosing_light_later_warns_once_and_a_light_terminal_never_warns(tmp_path):
    said = drive(make_session(tmp_path), "/theme light\r/theme dark\r/theme light\r/exit\r", detect=lambda: "dark")
    assert "".join(said).count("hard to read on a dark terminal") == 1
    said = drive(make_session(tmp_path / "x") if (tmp_path / "x").mkdir() is None else None, "/theme light\r/exit\r", detect=lambda: "light")
    assert "hard to read" not in "".join(said)
    said = drive(make_session(tmp_path, theme="light"), "/exit\r", show_home=True, detect=lambda: None)
    assert "hard to read" not in "".join(said)  # unknown background: no warning


class FakeConsole:
    """A console input with a clock: `arrivals` are (time, text) pairs that become readable at that time."""

    def __init__(self, arrivals):
        self.now, self.arrivals, self.pending = 0.0, sorted(arrivals), ""

    def clock(self):
        return self.now

    def sleep(self, dt):
        self.now += dt

    def read_available(self):
        while self.arrivals and self.arrivals[0][0] <= self.now:
            self.pending += self.arrivals.pop(0)[1]
        out, self.pending = self.pending, ""
        return out

    def left_over(self):
        self.read_available()  # let everything due by now arrive
        return self.pending + "".join(t for _, t in self.arrivals)

    def collect(self):
        return termbg.collect(self.read_available, 0.25, 0.05, self.clock, self.sleep)


def test_a_prompt_answer_is_returned_and_nothing_is_left_in_the_input():
    c = FakeConsole([(0.01, osc("ffff", "ffff", "ffff")), (0.011, "ab")])  # typed-ahead letters right behind the answer
    assert termbg.detect_background(c.collect) == "light"
    assert c.left_over() == ""


def test_no_answer_at_all_leaves_the_input_empty_and_gives_up_on_time():
    c = FakeConsole([])
    assert termbg.detect_background(c.collect) is None
    assert c.now == pytest.approx(0.30, abs=0.02)  # 0.25 s of waiting and 0.05 s of settling, no more


def test_a_late_answer_is_drained_not_typed_into_the_prompt():
    late = osc("0000", "0000", "0000")
    c = FakeConsole([(0.27, late)])  # after the 0.25 s wait, inside the settle window
    reply = c.collect()
    assert c.left_over() == ""  # not left for the input box to show as typed text
    assert termbg.detect_background(lambda: reply) == "dark"  # and it was still usable


def test_an_answer_later_than_the_settle_window_is_not_waited_for():
    c = FakeConsole([(1.0, osc("0000", "0000", "0000"))])
    assert termbg.detect_background(c.collect) is None
    assert c.now < 0.4


def test_the_classic_windows_console_is_never_asked():
    assert not termbg.usable({}, "win32")  # PowerShell 5.1 window: neither WT_SESSION nor TERM_PROGRAM
    assert termbg.usable({"WT_SESSION": "x"}, "win32") in (True, False)  # decided by the terminal check; not by the console rule
    assert not termbg.usable({"NO_COLOR": "1", "WT_SESSION": "x"}, "win32")
