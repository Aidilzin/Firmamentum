"""A run that needs you, in a real terminal: the status row and the tab title say so (the bell cannot be heard here; the unit tests
count it)."""



def test_a_plan_that_asks_a_question_shows_needs_you_in_the_row_and_the_title(tty):
    s = tty(env={"ORCH_TTY_FAKE": "ask"}, config_ui={"reduced_motion": True})
    s.wait_for_prompt()
    s.type("/plan add storage")
    s.send("\r")
    s.wait_for("[y/N]")
    s.send("y\r")
    s.wait_for("Which database?")
    text = s.settle()
    row = text.split("\n")[-1]
    assert "needs you: answer" in row and "/answer" in row and "Esc stop" not in row
    assert "needs you" in s.title
    s.type("/exit")
    s.send("\r")
    assert s.wait_exit() == 0
