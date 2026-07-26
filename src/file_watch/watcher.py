"""M1 — detects new/changed files in watched folders and enqueues them."""

from __future__ import annotations

import time
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from file_watch.interfaces import EventType, FileEvent
from file_watch.queue import WorkQueue

DEFAULT_DEBOUNCE_SECONDS = 0.75


class _Handler(FileSystemEventHandler):
    """A single write often fires both `created` and `modified` (editors,
    downloads-in-progress, etc). Debounce by path so near-duplicate events
    never reach the queue at all — the Executor's own idempotency guard
    (see propose()) is a second line of defense, not the only one.
    """

    def __init__(self, queue: WorkQueue, debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS) -> None:
        self._queue = queue
        self._debounce_seconds = debounce_seconds
        self._last_enqueued: dict[str, float] = {}

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(event.src_path, EventType.CREATED)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(event.src_path, EventType.MODIFIED)

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(event.dest_path, EventType.MOVED)

    def _enqueue(self, path: str, event_type: EventType) -> None:
        now = time.monotonic()
        last = self._last_enqueued.get(path)
        if last is not None and (now - last) < self._debounce_seconds:
            return
        self._last_enqueued[path] = now
        self._queue.enqueue(FileEvent(path=Path(path), event_type=event_type))


class FilesystemWatcher:
    """Implements the `Watcher` protocol using the `watchdog` library."""

    def __init__(
        self,
        watch_dirs: list[Path],
        queue: WorkQueue,
        debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS,
    ) -> None:
        self._watch_dirs = watch_dirs
        self._observer = Observer()
        self._handler = _Handler(queue, debounce_seconds=debounce_seconds)

    def start(self) -> None:
        for directory in self._watch_dirs:
            self._observer.schedule(self._handler, str(directory), recursive=True)
        self._observer.start()

    def stop(self) -> None:
        self._observer.stop()
        self._observer.join()
