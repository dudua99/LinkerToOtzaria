"""Every test starts with empty engine tables, under pytest and under unittest discover alike.

Tests replace the library's tables with small ones, and the engine keeps what it derives from
them in lru_caches: a table cached by one test must not decide the next one's links.
"""
import sys
import unittest

_run = unittest.TestCase.run


def _clear():
    engine = sys.modules.get("link_books")
    for value in list(vars(engine).values()) if engine is not None else ():
        if callable(getattr(value, "cache_clear", None)):
            value.cache_clear()


def _isolated_run(self, result=None):
    _clear()
    try:
        return _run(self, result)
    finally:
        _clear()


if unittest.TestCase.run is _run:
    unittest.TestCase.run = _isolated_run
