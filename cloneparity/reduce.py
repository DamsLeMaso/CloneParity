"""Find a minimal *passing* subset in few test runs."""

from __future__ import annotations

from typing import Callable, Sequence, TypeVar

T = TypeVar("T")


def _split(items: Sequence[T], n: int) -> list[list[T]]:
    size, extra = divmod(len(items), n)
    chunks, start = [], 0
    for i in range(n):
        end = start + size + (1 if i < extra else 0)
        if end > start:
            chunks.append(list(items[start:end]))
        start = end
    return chunks


def ddmin(items: Sequence[T], passes: Callable[[list[T]], bool]) -> list[T]:
    """Return a 1-minimal subset of ``items`` for which ``passes`` is True.

    Precondition: ``passes(list(items))`` is True. Removing any single element
    of the result makes ``passes`` False (assuming a deterministic test).
    """
    current = list(items)
    if not current or passes([]):
        return []
    n = 2
    while len(current) >= 2:
        chunks = _split(current, min(n, len(current)))
        reduced = False
        for chunk in chunks:
            if passes(chunk):
                current, n, reduced = chunk, 2, True
                break
        if not reduced:
            for chunk in chunks:
                complement = [x for x in current if x not in chunk]
                if passes(complement):
                    current, n, reduced = complement, max(n - 1, 2), True
                    break
        if not reduced:
            if n >= len(current):
                break
            n = min(len(current), 2 * n)
    return current


def minimize(items: Sequence[T], passes: Callable[[list[T]], bool]) -> list[T]:
    """Same contract as `ddmin`, in fewer tests when several items are needed.

    Finds the needed items one at a time: a binary search gives the shortest
    prefix that passes together with the items already found, so the last item
    of that prefix is needed. After the first one, the search starts near the
    end, at the distance where the previous one was, because needed items often
    follow each other. If items interact so that one found is not needed after
    all, ddmin finishes the work.
    """
    items = list(items)
    if not items or passes([]):
        return []

    def test(indexes: list[int]) -> bool:
        return passes([items[i] for i in sorted(indexes)])

    found: list[int] = []
    rest = list(range(len(items)))  # found + rest always passes
    distance = 0
    while rest and not (found and test(found)):
        low, high = 0, len(rest)  # found + rest[:low] fails, found + rest[:high] passes
        jump = distance
        while high - low > 1:
            middle = (low + high) // 2
            if jump:
                middle = max(middle, high - jump)
                jump *= 2
            if test(found + rest[:middle]):
                high = middle
            else:
                low, jump = middle, 0
        distance = len(rest) - high + 1
        found.append(rest[high - 1])
        rest = rest[:high - 1]
    result = [items[i] for i in sorted(found)]
    if len(result) > 1 and any(passes(result[:i] + result[i + 1:]) for i in range(len(result))):
        return ddmin(result, passes)
    return result
