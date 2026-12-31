from datetime import UTC, datetime, timedelta

import pytest
from icalendar import Calendar, Event, IncompleteComponent, Todo


def duration(component):
    try:
        return component.duration
    except IncompleteComponent:
        return "incomplete"


NOON = datetime(2026, 5, 4, 12)


@pytest.mark.parametrize("due", [NOON, NOON.replace(tzinfo=UTC), NOON.date()])
def test_only_a_due_date(due):
    task = Todo()
    task.add("due", due)
    assert duration(task) == timedelta(0)
    assert task.get("duration") is None  # reading must not change the task


def test_a_task_from_a_file():
    lines = ["BEGIN:VCALENDAR", "BEGIN:VTODO", "DUE:20260504T120000Z", "END:VTODO"]
    [task] = Calendar.from_ical("\r\n".join([*lines, "END:VCALENDAR"])).walk("VTODO")
    assert duration(task) == timedelta(0)


def test_other_tasks_and_events_stay_the_same():
    task = Todo()
    task.add("dtstart", NOON)
    task.add("due", datetime(2026, 5, 4, 14))
    assert duration(task) == timedelta(hours=2)
    task = Todo()
    task.add("duration", timedelta(hours=3))
    assert duration(task) == timedelta(hours=3)
    event = Event()
    event.add("dtend", NOON)
    empty = (Todo(), Event(), event)
    assert [duration(component) for component in empty] == ["incomplete"] * 3


def test_the_start_is_still_unknown():
    task = Todo()
    task.add("due", NOON)
    try:
        start = task.start
    except IncompleteComponent:
        start = "incomplete"
    assert start == "incomplete"
