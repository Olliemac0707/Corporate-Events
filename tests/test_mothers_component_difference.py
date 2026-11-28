"""Check that an attribute-only discrepancy is distinguished from source text."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "mothers_difference_test", ROOT / "tools/corporate_events/mothers_component_difference.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (b"abc", b"abc", (3, b"", b"")),
        (b"ab- c", b"abc", (2, b"- ", b"")),
        (b"abXc", b"abYc", (2, b"X", b"Y")),
        (b"a\nb", b"ab", (2, b"", b"")),
    ],
)
def test_single_encompassing_difference(left: bytes, right: bytes, expected: Any) -> None:
    assert m.difference(left, right) == expected


def test_visible_text_ignores_attribute_spelling_but_detects_text_change() -> None:
    source = b'<TEXT><font style="font- -size:10pt">share</font></TEXT>'
    archive = b'<TEXT><font style="font-size:10pt">share</font></TEXT>'
    changed = archive.replace(b"share", b"stock")
    assert m.visible_text(source) == m.visible_text(archive)
    assert m.visible_text(source) != m.visible_text(changed)


def test_linebreak_inside_tag_needs_explicit_normalization() -> None:
    wrapped = b"<TEXT><font>share</\nfont></TEXT>"
    unwrapped = b"<TEXT><font>share</font></TEXT>"
    assert m.visible_text(wrapped.replace(b"\n", b"")) == m.visible_text(unwrapped)


def test_missing_text_boundary_fails_closed() -> None:
    with pytest.raises(ValueError, match="TEXT_COMPONENT_MISSING"):
        m.visible_text(b"<DOCUMENT>unclosed")
