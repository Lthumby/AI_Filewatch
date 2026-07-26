from __future__ import annotations

from watchdog.events import FileCreatedEvent, FileModifiedEvent

from file_watch.interfaces import EventType
from file_watch.queue import WorkQueue
from file_watch.watcher import _Handler


def test_debounce_drops_near_duplicate_events(db_conn) -> None:
    queue = WorkQueue(db_conn)
    handler = _Handler(queue, debounce_seconds=10)  # long window: never expires in-test

    handler.on_created(FileCreatedEvent("/watched/note.txt"))
    handler.on_modified(FileModifiedEvent("/watched/note.txt"))  # same path, should be dropped

    assert queue.pending_count() == 1


def test_debounce_is_per_path(db_conn) -> None:
    queue = WorkQueue(db_conn)
    handler = _Handler(queue, debounce_seconds=10)

    handler.on_created(FileCreatedEvent("/watched/a.txt"))
    handler.on_created(FileCreatedEvent("/watched/b.txt"))

    assert queue.pending_count() == 2


def test_events_past_the_debounce_window_are_not_dropped(db_conn) -> None:
    queue = WorkQueue(db_conn)
    handler = _Handler(queue, debounce_seconds=0)  # window of zero: nothing gets debounced

    handler.on_created(FileCreatedEvent("/watched/note.txt"))
    handler.on_modified(FileModifiedEvent("/watched/note.txt"))

    assert queue.pending_count() == 2
    event = queue.dequeue()
    assert event.event_type is EventType.CREATED
