"""Delta debugging (ddmin) adapted to find a minimal *passing* subset."""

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
