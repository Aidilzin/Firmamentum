"""The slash menu: the pure rows and ordering, then every key rule through the real loop on a pipe."""

import pytest
from prompt_toolkit.completion import Completion

from orch.shell.menu import menu_rows, order_names
from orch.shell.registry import COMMANDS, REGISTRY
from orch.theme import Theme
from shell_helpers import RUN_ID, drive, make_run, make_session, no_real_cli, type_into_box  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")

UNI = Theme("dark", color=False)
ASCII = Theme("dark", color=False, ascii_=True)
ECHO = "\n> {}\n"
DOWN, TAB, ESC = "\x1b[B", "\t", "\x1b"


def comps(*names):
    return [Completion("/" + n, -1, display_meta=REGISTRY[n].summary) for n in names]


def plain(rows):
    return ["".join(t for _, t in r) for r in rows]


# ---- pure ----


def test_rows_mark_the_highlighted_one_and_show_descriptions():
    rows = plain(menu_rows(comps("status", "runs"), 0, 100, UNI))
    assert rows[0].startswith("  › /status") and "the full status of a run" in rows[0]
    assert rows[1].startswith("    /runs") and "›" not in rows[1]
    assert plain(menu_rows(comps("status"), 0, 100, ASCII))[0].startswith("  > /status")
    assert plain(menu_rows(comps("status"), None, 100, UNI))[0].startswith("    /status")  # nothing highlighted


def test_narrow_menu_drops_descriptions_and_every_row_fits():
    rows = plain(menu_rows(comps("status", "runs"), 0, 40, UNI))
    assert all("the full status" not in r and len(r) <= 40 for r in rows)
    assert all(len(r) <= 12 for r in plain(menu_rows(comps("status"), 0, 12, UNI)))


def test_a_long_list_is_cut_with_a_count_and_scrolls_to_keep_the_highlight_visible():
    names = [c.name for c in COMMANDS][:14]
    first = plain(menu_rows(comps(*names), 0, 100, UNI))
    assert len(first) == 8 and first[-1].strip() == "… 7 more" and "›" in first[0]
    later = plain(menu_rows(comps(*names), 10, 100, UNI))
    assert len(later) == 8 and sum("›" in r for r in later) == 1
    assert f"/{names[10]}" in next(r for r in later if "›" in r)
    assert plain(menu_rows(comps(*names), 0, 100, ASCII))[-1].strip() == "... 7 more"


def test_order_exact_match_first_then_read_only_before_quota_and_removal():
    assert [c.text for c in order_names(comps("stop", "status"), "/st")] == ["/status", "/stop"]
    assert [c.text for c in order_names(comps("runs", "run"), "/run")] == ["/run", "/runs"]  # `/run` never lands on `/runs`
    assert [c.text for c in order_names(comps("clean", "clear"), "/cl")] == ["/clear", "/clean"]


def test_which_commands_need_an_argument():
    needs = {s.name for s in COMMANDS if s.needs_argument}
    assert needs == {"run", "plan", "answer", "ask", "use", "sandbox"}
    for name in ("status", "runs", "usage", "help", "exit", "exec", "resume", "approve", "merge", "model", "repo"):
        assert not REGISTRY[name].needs_argument


# ---- keys, through the loop ----


def run_keys(tmp_path, steps, **kw):
    echoes: list[str] = []
    session = make_session(tmp_path, **kw)
    session.set_repo("demo")  # the folder with the stored run
    said = drive(session, steps, echoes=echoes)
    return echoes, said


def test_a_name_prefix_plus_enter_runs_the_first_read_only_match_at_once(tmp_path):
    echoes, _ = run_keys(tmp_path, [(0.0, "/st"), (0.6, "\r"), (0.5, "/exit\r")])
    assert echoes == [ECHO.format("/status"), ECHO.format("/exit")]  # not /stop, and nothing waits


def test_the_full_name_plus_enter_runs_as_typed(tmp_path):
    echoes, _ = run_keys(tmp_path, [(0.0, "/status"), (0.6, "\r"), (0.5, "/exit\r")])
    assert echoes == [ECHO.format("/status"), ECHO.format("/exit")]
    echoes, said = run_keys(tmp_path, [(0.0, "/run"), (0.6, "\r"), (0.5, "/exit\r")])
    assert echoes[0] == ECHO.format("/run") and "/run needs task" in said[0]  # not /runs


def test_exit_plus_enter_leaves_at_once(tmp_path):
    echoes, said = run_keys(tmp_path, [(0.0, "/exit"), (0.6, "\r"), (0.0, "/help\r")])
    assert echoes == [ECHO.format("/exit")] and said == []


def test_a_command_with_a_required_argument_is_filled_in_and_waits(tmp_path):
    echoes, _ = run_keys(tmp_path, [(0.0, "/an"), (0.6, "\r"), (0.5, "x\r"), (0.0, "/exit\r")])
    assert echoes == [ECHO.format("/answer x"), ECHO.format("/exit")]  # the first Enter only completed `/answer `
    echoes, _ = run_keys(tmp_path, [(0.0, "/pl"), (0.6, "\r"), (0.5, "fix it\r"), (0.5, "n\r"), (0.0, "/exit\r")])
    assert echoes[0] == ECHO.format("/plan fix it")


def test_arrows_move_the_highlight_and_enter_runs_what_is_highlighted(tmp_path):
    echoes, _ = run_keys(tmp_path, [(0.0, "/"), (0.6, DOWN + DOWN), (0.3, "\r"), (0.5, "/exit\r")])
    assert echoes[0] == ECHO.format("/show")  # status, runs, show: the third read-only command, and it needs no argument


def test_tab_fills_the_name_and_a_space_and_never_runs(tmp_path):
    echoes, _ = run_keys(tmp_path, [(0.0, "/st"), (0.6, TAB), (0.4, "--repo demo\r"), (0.5, "/exit\r")])
    assert echoes[0] == ECHO.format("/status --repo demo")  # Tab filled in `/status ` (with its space) and ran nothing


def test_esc_closes_the_menu_and_enter_then_runs_the_line_as_typed(tmp_path):
    echoes, said = run_keys(tmp_path, [(0.0, "/h"), (0.6, ESC), (0.9, "\r"), (0.5, "/exit\r")])
    assert echoes[0] == ECHO.format("/h") and "Unknown command /h" in said[0]


def test_an_argument_menu_does_not_change_the_line_unless_you_move(tmp_path):
    make_run(tmp_path)
    echoes, _ = run_keys(tmp_path, [(0.0, "/status 2026"), (0.7, "\r"), (0.5, "/exit\r")])
    assert echoes[0] == ECHO.format("/status 2026")  # nothing highlighted: submitted as typed
    echoes, _ = run_keys(tmp_path, [(0.0, "/status 2026"), (0.7, DOWN), (0.3, "\r"), (0.4, "\r"), (0.5, "/exit\r")])
    assert echoes[0] == ECHO.format(f"/status {RUN_ID}")  # the first Enter filled the run id in, the second ran it


def test_a_free_text_line_has_no_menu_and_runs(tmp_path):
    echoes, _ = run_keys(tmp_path, [(0.0, "/run fix the bug"), (0.5, "\r"), (0.5, "n\r"), (0.5, "/exit\r")])  # the question asks first: `n` answers it
    assert echoes[0] == ECHO.format("/run fix the bug")


# ---- the screen ----


def test_the_menu_opens_under_the_box_and_replaces_the_status_row(tmp_path):
    s = make_session(tmp_path)
    _, screen, _ = type_into_box(s, "/st", final="\x03", wait=0.8)
    assert screen[3].strip().startswith("> /status") and "the full status of a run" in screen[3]
    assert any(line.strip().startswith("/stop") for line in screen)
    assert all("Ctrl-D exit" not in line for line in screen)  # the hint is hidden while the menu is open
    _, idle, _ = type_into_box(s, "", final="\x03", size=(24, 140))
    assert "Ctrl-D exit" in idle[3]
