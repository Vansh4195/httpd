"""Routing: decorator API, trie matching, path params, 404/405.

Routes are compiled into a segment trie. Literal segments live in a dict; a
parametric segment (``{name}``) lives in a dedicated child slot. At each node a
literal match beats a param match, so the most-specific route wins
deterministically.
"""
from __future__ import annotations

from typing import Callable

from .errors import MethodNotAllowed, NotFound

__all__ = ["Router"]

Handler = Callable[..., object]


class _Node:
    __slots__ = ("literal", "param_name", "param_child", "methods")

    def __init__(self) -> None:
        self.literal: dict[str, _Node] = {}
        self.param_name: str | None = None
        self.param_child: _Node | None = None
        # method -> handler for routes ending at this node.
        self.methods: dict[str, Handler] = {}


def _split_path(path: str) -> list[str]:
    """Split a path into non-empty segments. ``/`` -> ``[]``."""
    return [seg for seg in path.split("/") if seg != ""]


class Router:
    def __init__(self) -> None:
        self._root = _Node()

    def add(self, path: str, handler: Handler, methods: tuple[str, ...] = ("GET",)) -> None:
        """Register ``handler`` for ``path`` under one or more methods."""
        node = self._root
        for seg in _split_path(path):
            if seg.startswith("{") and seg.endswith("}"):
                name = seg[1:-1]
                if not name:
                    raise ValueError(f"empty path parameter in {path!r}")
                if node.param_child is None:
                    node.param_child = _Node()
                    node.param_child.param_name = name
                elif node.param_child.param_name != name:
                    raise ValueError(
                        f"conflicting param name at {seg!r} in {path!r}: "
                        f"{node.param_child.param_name!r} vs {name!r}"
                    )
                node = node.param_child
            else:
                child = node.literal.get(seg)
                if child is None:
                    child = _Node()
                    node.literal[seg] = child
                node = child

        normalised = [m.upper() for m in methods]
        for method in normalised:
            node.methods[method] = handler
        # Auto-HEAD for any GET route (body is suppressed by the connection).
        if "GET" in normalised and "HEAD" not in node.methods:
            node.methods["HEAD"] = handler

    def match(self, method: str, path: str) -> tuple[Handler, dict[str, str]]:
        """Resolve ``(method, path)`` to a handler and captured params.

        Raises :class:`NotFound` if the path matches nothing, or
        :class:`MethodNotAllowed` if the path matches but the method does not.
        """
        segments = _split_path(path)
        params: dict[str, str] = {}
        node = self._match_node(self._root, segments, 0, params)
        if node is None:
            raise NotFound(f"no route for {path!r}")

        method = method.upper()
        handler = node.methods.get(method)
        if handler is not None:
            return handler, params

        allow = set(node.methods.keys())
        # Synthesize OPTIONS support for any matched path.
        allow.add("OPTIONS")
        if method == "OPTIONS":
            return self._options_handler(allow), params
        raise MethodNotAllowed(sorted(allow))

    def _match_node(
        self,
        node: _Node,
        segments: list[str],
        index: int,
        params: dict[str, str],
    ) -> _Node | None:
        """Depth-first walk; literal beats param at each step (backtracking).

        Only returns a node that is a *real* match: the path is fully consumed
        **and** the node carries at least one method handler. A structurally
        reachable but handler-less node (e.g. the ``special`` prefix node from a
        ``/files/special/info`` route while matching ``/files/special``) is a
        failure here, so the search backtracks to the parametric child. This is
        what makes ``GET /files/special`` correctly fall through to a
        ``/files/{name}`` route instead of 404ing.
        """
        if index == len(segments):
            # A match requires actual handlers; otherwise let the caller
            # backtrack to a sibling (parametric) branch.
            return node if node.methods else None

        seg = segments[index]
        # Try a literal child first (most specific). Only accept it if the whole
        # remaining path matches under it; otherwise fall through to the param.
        literal_child = node.literal.get(seg)
        if literal_child is not None:
            found = self._match_node(literal_child, segments, index + 1, params)
            if found is not None:
                return found

        # Fall back to the parametric child.
        if node.param_child is not None:
            param_name = node.param_child.param_name or ""
            had_key = param_name in params
            saved = params.get(param_name)
            params[param_name] = seg
            found = self._match_node(node.param_child, segments, index + 1, params)
            if found is not None:
                return found
            # Backtrack the captured param if this branch failed.
            if had_key:
                params[param_name] = saved  # type: ignore[assignment]
            else:
                params.pop(param_name, None)

        return None

    @staticmethod
    def _options_handler(allow: set[str]) -> Handler:
        from .http.response import Response

        def handler(_request: object) -> Response:
            return Response(204, b"", {"Allow": ", ".join(sorted(allow))})

        return handler
