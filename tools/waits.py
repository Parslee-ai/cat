"""Measure explicit caller waits on one host. No worker latency inference."""

from contextlib import contextmanager
from threading import Lock
from time import monotonic_ns


class Waits:
    """One trial, one roster. All activity for an actor uses the same label."""

    def __init__(self, participants):
        roster = list(participants)
        if not roster or any(type(p) is not str or not p for p in roster):
            raise ValueError("expected participant labels")
        self.events = {p: [] for p in roster}
        if len(self.events) != len(roster):
            raise ValueError("duplicate participant")
        self._lock = Lock()
        self._open = 0

    @contextmanager
    def _span(self, actor, kind):
        with self._lock:
            if actor not in self.events:
                raise ValueError("unknown participant")
            self._open += 1
            self.events[actor].append((monotonic_ns(), kind, 1))
        try:
            yield
        finally:
            with self._lock:
                self.events[actor].append((monotonic_ns(), kind, -1))
                self._open -= 1

    def waiting(self, actor):
        """Wrap only a synchronous wait, including unsuccessful waits."""
        return self._span(actor, "wait")

    def working(self, actor):
        """Exclude overlapping time spent advancing other work."""
        return self._span(actor, "work")

    def report(self):
        with self._lock:
            if self._open:
                raise ValueError("unfinished intervals")
            totals = {}
            for actor, events in self.events.items():
                if not events:
                    raise ValueError("unobserved participant")
                count = {"wait": 0, "work": 0}
                blocked = 0
                previous = 0
                for stamp, kind, delta in events:
                    if count["wait"] and not count["work"]:
                        blocked += stamp - previous
                    previous = stamp
                    count[kind] += delta
                totals[actor] = blocked
            return dict(by_participant_ns=totals, blocked_ns=sum(totals.values()))
