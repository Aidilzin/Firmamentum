import os
from pathlib import Path

from orch.shell import editor
from orch.shell.console import ShellConsole
from orch.theme import Theme
from shell_golden import check
from shell_helpers import make_session, type_into_box


class FakeEditor:
    """Stands in for the editor: remembers the file it was given and optionally rewrites it."""

    def __init__(self, new: str | None = None, code: int = 0, error: OSError | None = None, take_s: float = 0.0, clock=None):
        self.new, self.code, self.error, self.take_s, self.clock = new, code, error, take_s, clock
        self.path: Path | None = None
        self.argv: list[str] = []

    def __call__(self, argv: list[str]) -> int:
        self.argv, self.path = argv, Path(argv[-1])
        if self.error:
            raise self.error
        if self.new is not None:
            self.path.write_text(self.new, encoding="utf-8", newline="\n")
        if self.clock is not None:
            self.clock.t += self.take_s
        return self.code


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_editor_command_prefers_visual_then_editor_then_the_platform_default():
    assert editor.editor_command({"VISUAL": "code --wait", "EDITOR": "vi"}, "win32") == ["code", "--wait"]
    assert editor.editor_command({"EDITOR": "nano"}, "linux") == ["nano"]
    assert editor.editor_command({}, "win32") == ["notepad"]
    assert editor.editor_command({}, "linux") == ["vi"]


def test_a_path_with_spaces_survives_the_split():
    env = {"EDITOR": r'"C:\Program Files\Microsoft VS Code\Code.exe" --wait'}
    assert editor.editor_command(env, "win32") == [r"C:\Program Files\Microsoft VS Code\Code.exe", "--wait"]


def test_the_editor_gets_the_text_and_what_it_saves_comes_back_without_the_final_newline():
    fake = FakeEditor(new="a new task\nsecond line\n")
    seen: list[str] = []

    def run(argv):
        seen.append(Path(argv[-1]).read_text(encoding="utf-8"))
        return fake(argv)

    res = editor.edit_text("old text", {"EDITOR": "ed"}, run)
    assert seen == ["old text"] and res.text == "a new task\nsecond line" and res.warning is None
    assert fake.argv[0] == "ed" and fake.path.suffix == ".md"
    assert not fake.path.exists()  # the temp file is always removed


def test_an_editor_that_returns_at_once_without_touching_the_file_keeps_the_text_and_warns():
    clock = Clock()
    fake = FakeEditor(clock=clock, take_s=0.2)
    res = editor.edit_text("keep me", {}, fake, clock)
    assert res.text is None and res.warning == editor.RETURNED_AT_ONCE
    assert "code --wait" in res.warning and not fake.path.exists()


def test_an_editor_that_took_its_time_and_changed_nothing_is_not_a_problem():
    clock = Clock()
    fake = FakeEditor(clock=clock, take_s=5.0)
    res = editor.edit_text("keep me", {}, fake, clock)
    assert res == editor.EditResult(None, None) and not fake.path.exists()


def test_a_fast_scripted_editor_that_did_change_the_file_is_believed():
    clock = Clock()
    fake = FakeEditor(new="edited", clock=clock, take_s=0.01)
    res = editor.edit_text("old", {}, fake, clock)
    assert res == editor.EditResult("edited", None) and not fake.path.exists()


def test_a_failing_or_missing_editor_leaves_the_box_alone_and_removes_the_file():
    f1 = FakeEditor(new="x", code=3)
    r1 = editor.edit_text("t", {}, f1)
    assert r1.text is None and "code 3" in r1.warning and not f1.path.exists()
    f2 = FakeEditor(error=FileNotFoundError("no such program"))
    r2 = editor.edit_text("t", {}, f2)
    assert r2.text is None and "Could not start the editor" in r2.warning and not f2.path.exists()


def test_no_temp_file_is_left_behind(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    editor.edit_text("t", {}, FakeEditor(new="u"))
    editor.edit_text("t", {}, FakeEditor(code=1))
    assert [p for p in tmp_path.iterdir() if p.name.startswith("orch-")] == []


def _box_with(fake):
    holder = []

    def setup(box, shell):
        box.run_editor = fake
        holder.append(box)

    return setup, holder


def test_ctrl_g_puts_the_edited_text_in_the_box(tmp_path):
    setup, _ = _box_with(FakeEditor(new="rewritten in the editor\nline two\n"))
    result, _, _ = type_into_box(make_session(tmp_path), "draft\x07", setup=setup, wait=0.8)
    assert result == "rewritten in the editor\nline two"


def test_ctrl_g_with_an_editor_that_returned_at_once_keeps_the_box_and_says_so(tmp_path):
    setup, holder = _box_with(FakeEditor())
    result, _, _ = type_into_box(make_session(tmp_path), "draft\x07", setup=setup, wait=0.8)
    assert result == "draft" and holder[0].notices == [editor.RETURNED_AT_ONCE]


def test_the_warning_golden(tmp_path):
    out: list[str] = []
    ShellConsole(lambda: Theme("dark", color=False, ascii_=True), write=out.append, width=60).line(editor.RETURNED_AT_ONCE, "warning")
    check("editor_returned_at_once", "".join(out), tmp_path)


def test_the_default_runner_finds_programs_on_path(monkeypatch):
    called = {}
    monkeypatch.setattr("shutil.which", lambda name: r"C:\bin\code.CMD" if name == "code" else None)
    monkeypatch.setattr("subprocess.run", lambda argv, check: called.update(argv=argv) or type("R", (), {"returncode": 0})())
    assert editor.default_run_editor(["code", "--wait", "f.md"]) == 0
    assert called["argv"] == [r"C:\bin\code.CMD", "--wait", "f.md"]
