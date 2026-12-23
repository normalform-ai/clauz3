"""The README and the talk slides copy the tennis example verbatim.

GitHub and reveal.js can't include files, so these pages hold copies; this
pins them to the validated cases in ``examples/tennis``.
"""

import html
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "examples" / "tennis" / "cases"
README = ROOT / "README.md"
SLIDES = ROOT / "docs" / "slides" / "index.html"


def _case(name: str) -> str:
    return (CASES / name).read_text().rstrip()


def _guarantees(source: str) -> str:
    return "\n".join(
        line
        for line in source.splitlines()
        if line.lstrip().startswith("@clauz3.guarantee(")
    )


@pytest.mark.parametrize(
    "snippet",
    [_case("weekly_booking_pass.py"), _guarantees(_case("weekly_booking_pass.py"))],
    ids=["program", "guarantees"],
)
def test_readme_copies_tennis_case(snippet: str) -> None:
    assert f"```python\n{snippet}\n```" in README.read_text()


@pytest.mark.parametrize("case", ["weekly_booking_pass.py", "missing_break_fail.py"])
def test_slides_copy_tennis_case(case: str) -> None:
    escaped = html.escape(_case(case), quote=False)
    assert (
        f'<code class="language-python" data-trim>\n{escaped}\n  </code>'
        in SLIDES.read_text()
    )
