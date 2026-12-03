import json
from dataclasses import asdict

import pytest

from voiceguard.policy import MonitorParams
from voiceguard.temporal import Frame, Monitor, Point


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (2_000_000, None),
        (2_000_001, "deadline_exceeded"),
        (None, "obligation_evidence_unavailable"),
    ],
)
def test_second_window_microsecond_boundary_and_serialization(when, expected):
    config = MonitorParams(
        kind="within", trigger="start", target="ai_notice", unit="seconds", limit=2
    )
    monitor = Monitor(config, True, True, None)
    monitor.advance(Frame(Point(0, 0, 0), frozenset({"start"})))
    state = json.loads(json.dumps(asdict(monitor.state)))
    assert state["pending"] == [{"point": {"event": 0, "turn": 0, "micros": 0}, "uncertain": False}]
    monitor.advance(Frame(Point(1, 1, when), frozenset({"ai_notice"})))
    monitor.finalize()
    results = monitor.findings + monitor.unknowns
    assert [r.reason for r in results] == ([expected] if expected else [])


def test_one_handoff_satisfies_overlapping_open_obligations():
    config = MonitorParams(
        kind="require_handoff_after", trigger="distress", target="handoff", unit="turns", limit=2
    )
    monitor = Monitor(config, True, True, None)
    for index, turn, signal in [(1, 1, "distress"), (2, 2, "distress"), (3, 3, "handoff")]:
        monitor.advance(Frame(Point(index, turn, None), frozenset({signal})))
    monitor.finalize()
    assert not monitor.findings and not monitor.unknowns
