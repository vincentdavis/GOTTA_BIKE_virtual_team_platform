"""Counting the rows a sync really changed.

A sync rewrites every row it is given, so its ``updated`` count is the size of the roster
whatever happened to the numbers. These compare what was stored before with what is stored
after. Both sides are read from the database on purpose: a fetched value and its stored form
differ in type and rounding (a ``Decimal`` cut to the column's places), which would count as a
change on every run.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from django.db import models


def snapshot(model: type[models.Model], fields: Sequence[str], zwids: Iterable[int]) -> dict[int, tuple]:
    """Read the watched fields of the given riders.

    Args:
        model: A model with a unique ``zwid`` field.
        fields: The fields to compare.
        zwids: The riders the sync is about to write, or has just written.

    Returns:
        Each stored rider's values, keyed by zwid.

    """
    return {row[0]: row[1:] for row in model.objects.filter(zwid__in=list(zwids)).values_list("zwid", *fields)}


def count_changed(before: dict[int, tuple], after: dict[int, tuple]) -> int:
    """Count riders in both snapshots whose values differ. A new rider is not a change.

    Args:
        before: The snapshot from before the write.
        after: The snapshot from after it.

    Returns:
        How many riders changed.

    """
    return sum(1 for zwid, values in after.items() if zwid in before and before[zwid] != values)
