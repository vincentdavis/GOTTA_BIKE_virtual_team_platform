"""The scheduler re-checks its database connection before every job.

Nothing else in that process does: Django checks a persistent connection at the start of a web
request, and the scheduler serves none. zauth's scheduler lacked this, and after its database
restarted on 2026-12-12 every job failed on the dead connection for ten days.
"""

from gotta_bike_platform.management.commands import scheduler


class _Task:
    """Records the order of its enqueue against the connection check."""

    def __init__(self, order: list[str]) -> None:
        self.order = order

    def enqueue(self, **kwargs: object) -> None:
        self.order.append("enqueue")


def test_the_connection_is_checked_before_the_task_is_enqueued(monkeypatch):
    order: list[str] = []
    monkeypatch.setattr(scheduler, "close_old_connections", lambda: order.append("check"))

    scheduler._enqueue_task(_Task(order), "a_job")
    scheduler._enqueue_task(_Task(order), "a_job")

    assert order == ["check", "enqueue", "check", "enqueue"]
