"""Unit tests for routing: matching, params, precedence, 404/405."""
from __future__ import annotations

import pytest

from httpd.errors import MethodNotAllowed, NotFound
from httpd.router import Router


def h(name):
    def handler(req):
        return name
    handler.__name__ = name
    return handler


def test_static_match():
    r = Router()
    r.add("/health", h("health"))
    handler, params = r.match("GET", "/health")
    assert handler.__name__ == "health"
    assert params == {}


def test_root_match():
    r = Router()
    r.add("/", h("index"))
    handler, _ = r.match("GET", "/")
    assert handler.__name__ == "index"


def test_path_param():
    r = Router()
    r.add("/users/{uid}", h("user"))
    handler, params = r.match("GET", "/users/42")
    assert handler.__name__ == "user"
    assert params == {"uid": "42"}


def test_multiple_params():
    r = Router()
    r.add("/users/{uid}/posts/{pid}", h("post"))
    handler, params = r.match("GET", "/users/7/posts/99")
    assert params == {"uid": "7", "pid": "99"}


def test_literal_beats_param():
    r = Router()
    r.add("/users/{uid}", h("param"))
    r.add("/users/me", h("literal"))
    handler, params = r.match("GET", "/users/me")
    assert handler.__name__ == "literal"
    assert params == {}
    handler2, params2 = r.match("GET", "/users/123")
    assert handler2.__name__ == "param"
    assert params2 == {"uid": "123"}


def test_not_found():
    r = Router()
    r.add("/a", h("a"))
    with pytest.raises(NotFound):
        r.match("GET", "/b")


def test_method_not_allowed():
    r = Router()
    r.add("/a", h("a"), methods=("GET",))
    with pytest.raises(MethodNotAllowed) as exc:
        r.match("POST", "/a")
    assert "GET" in exc.value.allow


def test_auto_head_for_get():
    r = Router()
    r.add("/a", h("a"), methods=("GET",))
    handler, _ = r.match("HEAD", "/a")
    assert handler.__name__ == "a"


def test_options_synthesized():
    r = Router()
    r.add("/a", h("a"), methods=("GET", "POST"))
    handler, _ = r.match("OPTIONS", "/a")
    resp = handler(None)
    assert resp.status == 204
    allow = resp.headers.get("Allow")
    assert "GET" in allow and "POST" in allow and "OPTIONS" in allow


def test_post_route():
    r = Router()
    r.add("/submit", h("submit"), methods=("POST",))
    handler, _ = r.match("POST", "/submit")
    assert handler.__name__ == "submit"
    with pytest.raises(MethodNotAllowed):
        r.match("GET", "/submit")


def test_conflicting_param_names_rejected():
    r = Router()
    r.add("/x/{a}", h("a"))
    with pytest.raises(ValueError):
        r.add("/x/{b}", h("b"))
