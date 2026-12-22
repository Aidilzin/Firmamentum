"""The activity event: where it stands when a buffer is full, and when tool calls are coalesced."""

from orch import events as ev

META = ev.freeze({})


def activity(seq, quiet=False):
    return ev.AgentActivity(seq, "r", META, "s1", "builder", 1, tool="Read", target=f"{seq}.py", quiet=quiet)


def note(seq):
    return ev.Note(seq, "r", META, "n")


def finished(seq):
    return ev.RunFinished(seq, "r", META, "done")


def filled(*items, size=None):
    buffer = ev.EventBuffer(maxlen=size or len(items))
    for item in items:
        buffer.emit(item)
    return buffer


def seqs(buffer):
    return [e.seq for e in buffer.drain()]


def test_activity_is_dropped_before_notes_and_other_droppable_events():
    buffer = filled(note(1), activity(2), activity(3))
    buffer.emit(finished(4))
    assert seqs(buffer) == [1, 3, 4]
    buffer = filled(note(1), activity(2))
    buffer.emit(note(3))
    assert seqs(buffer) == [1, 3]


def test_quiet_calls_go_before_calls_with_a_line():
    buffer = filled(activity(1), activity(2, quiet=True), activity(3))
    buffer.emit(activity(4))
    assert seqs(buffer) == [1, 3, 4]


def test_new_activity_never_pushes_out_anything_else():
    buffer = filled(note(1), finished(2))
    buffer.emit(activity(3))
    assert buffer.dropped == 1 and seqs(buffer) == [1, 2]


def test_only_protected_events_left_behaves_as_before():
    buffer = filled(finished(1), finished(2))
    buffer.emit(finished(3))
    assert seqs(buffer) == [2, 3]


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def throttle(burst=3, window=2.0):
    clock = Clock()
    return ev.ActivityThrottle(burst=burst, window_s=window, clock=clock), clock


def test_at_a_normal_rate_every_call_gets_a_line():
    t, clock = throttle()
    out = []
    for i in range(30):
        out += t.add("Read", f"{i}")
        clock.now += 1.0
    assert out == [("Read", f"{i}", False, 0) for i in range(30)] and t.flush() == []


def test_a_burst_is_counted_and_reported_once_there_is_room():
    t, clock = throttle()
    burst = [entry for i in range(8) for entry in t.add("Read", f"{i}")]
    assert [quiet for _, _, quiet, _ in burst] == [False] * 3 + [True] * 5
    assert [target for _, target, _, _ in burst] == [f"{i}" for i in range(8)]  # the status row still gets every one
    clock.now += 2.0
    assert t.add("Edit", "a.py") == [("Read", "7", False, 5), ("Edit", "a.py", False, 0)]
    assert t.flush() == []


def test_the_end_of_a_call_reports_what_was_held():
    t, _ = throttle()
    for i in range(5):
        t.add("Grep", f"{i}")
    assert t.flush() == [("Grep", "4", False, 2)] and t.flush() == []


def test_the_default_leaves_a_dozen_parallel_reads_alone():
    t = ev.ActivityThrottle(clock=Clock())
    assert not any(quiet for i in range(ev.BURST_LINES) for _, _, quiet, _ in t.add("Read", f"{i}"))
