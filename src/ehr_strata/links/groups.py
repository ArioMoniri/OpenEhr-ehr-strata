"""The bound on group size shared by the grouping link sources (#31, #86, ADR-0020).

``same_composition``, ``same_folder``, ``shared_code`` and ``item_tag`` link
every pair of a group (a composition, an episode folder, a code, a tag), so a
group of ``n`` members gives up to ``n * (n - 1)`` edges. Each takes
``max_group_size``; :func:`bounded` decides what a group gives:

* within the bound: every member;
* over the bound with its Tier 2 members, within it without them: the
  members outside Tier 2 only, so no edge with an end in Tier 2;
* over the bound without its Tier 2 members: nothing.

The decision for edges with no end in Tier 2 counts only members outside
Tier 2, so adding or removing a Tier 2 record never adds or removes such an
edge (project rule 6, ADR-0020): a reader without the Tier 2 scope cannot
learn from a vanished edge that a Tier 2 record joined the group. The work
is linear in the members: an oversized group is never paired.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

__all__ = ["bounded", "check_bound"]


def check_bound(value: object) -> int | None:
    """Return ``value`` as a bound on group size, or ``None`` for no bound.

    Raises:
        ValueError: if ``value`` is neither ``None`` nor an int of at least 1
            (``True`` is refused although it is an int).
    """
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise ValueError(f"max_group_size must be a positive int or None, not {value!r}")
    return value


def bounded[T](
    members: Sequence[T], in_tier2: Callable[[T], bool], bound: int | None
) -> tuple[list[T], bool]:
    """Return the members of a group to link, and whether the bound held any back."""
    if bound is None or len(members) <= bound:
        return list(members), False
    outside = [m for m in members if not in_tier2(m)]
    if len(outside) > bound:
        return [], True
    return outside, True
