"""Case-insensitive HTTP header container.

HTTP header field names are case-insensitive (RFC 7230 §3.2). A single field
name may appear multiple times; this multidict preserves all values while
offering convenient single-value access. Insertion order is preserved for
deterministic wire output.
"""
from __future__ import annotations

from typing import Iterable, Iterator, Mapping

__all__ = ["Headers"]


class Headers:
    """An ordered, case-insensitive multidict for HTTP headers."""

    __slots__ = ("_items",)

    def __init__(self, items: Mapping[str, str] | Iterable[tuple[str, str]] | None = None):
        # list of (original_name, value); lookups normalise to lowercase.
        self._items: list[tuple[str, str]] = []
        if items is not None:
            if isinstance(items, Mapping):
                items = items.items()
            for name, value in items:
                self.add(name, value)

    # ----- mutation -----

    def add(self, name: str, value: str) -> None:
        """Append a header, keeping any existing fields with the same name."""
        self._items.append((str(name), str(value)))

    def set(self, name: str, value: str) -> None:
        """Replace all existing fields with ``name`` by a single new one."""
        lname = name.lower()
        self._items = [(n, v) for (n, v) in self._items if n.lower() != lname]
        self._items.append((str(name), str(value)))

    def setdefault(self, name: str, value: str) -> str:
        """Set ``name`` to ``value`` only if it is not already present."""
        existing = self.get(name)
        if existing is None:
            self.add(name, value)
            return value
        return existing

    def remove(self, name: str) -> None:
        """Remove all fields with the given name (no error if absent)."""
        lname = name.lower()
        self._items = [(n, v) for (n, v) in self._items if n.lower() != lname]

    # ----- access -----

    def get(self, name: str, default: str | None = None) -> str | None:
        """Return the last value for ``name`` (last wins), or ``default``."""
        lname = name.lower()
        result = default
        for n, v in self._items:
            if n.lower() == lname:
                result = v
        return result

    def get_all(self, name: str) -> list[str]:
        """Return every value associated with ``name`` in insertion order."""
        lname = name.lower()
        return [v for n, v in self._items if n.lower() == lname]

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        lname = name.lower()
        return any(n.lower() == lname for n, _ in self._items)

    def __getitem__(self, name: str) -> str:
        value = self.get(name)
        if value is None:
            raise KeyError(name)
        return value

    def __setitem__(self, name: str, value: str) -> None:
        self.set(name, value)

    def __iter__(self) -> Iterator[tuple[str, str]]:
        return iter(self._items)

    def items(self) -> list[tuple[str, str]]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __repr__(self) -> str:
        return f"Headers({self._items!r})"
