"""Render the public synthetic null rejection counts with pointwise Wilson intervals."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from xml.sax.saxutils import escape

from .synthetic_inference_evaluation import wilson

DATA = Path("docs/synthetic")
METHODS = (
    ("exposure", "Exposure covariance", "#18646d"),
    ("holding_day", "Holding-day HAC", "#9b4917"),
    ("session10a", "10A comparator", "#6c4f8b"),
    ("oracle", "Known covariance", "#233b59"),
)
LEFT, RIGHT = 216, 954
SCALE = (RIGHT - LEFT) / 25


def label(x: float, y: float, value: str, attributes: str = "") -> str:
    return f'<text x="{x:g}" y="{y:g}" {attributes}>{escape(value)}</text>'


def plot(source: Path) -> str:
    panels: dict[str, dict[str, tuple[int, int]]] = {}
    with source.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            cells = panels.setdefault(row["scenario"], {})
            method = row["method"]
            rejects, draws = int(row["rejects"]), int(row["draws"])
            if method in cells or not 0 <= rejects <= draws or draws == 0:
                raise ValueError(f"Invalid synthetic count for {row['scenario']} / {method}")
            cells[method] = rejects, draws

    expected = {method for method, _, _ in METHODS}
    if not panels or any(cells.keys() != expected for cells in panels.values()):
        raise ValueError("Every scenario needs exactly one count per plotted method")

    top = 111
    bottom = top + 51 * len(panels)
    height = bottom + 97
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 980 {height}" '
        'role="img" aria-labelledby="title desc">',
        '<title id="title">Synthetic event-study false-positive rates</title>',
        '<desc id="desc">Four estimators across eight synthetic scenarios. The nominal rate '
        'is one percent. Known covariance stays near nominal across all layouts.</desc>',
        f'<rect width="980" height="{height}" fill="#fff"/>',
        '<g font-family="system-ui, sans-serif" font-size="13" fill="#172a40">',
        label(24, 37, "Synthetic event-study false positives",
              'font-size="26" font-weight="700"'),
        label(
            24, 62, "Session 10B · 20,000 null draws per layout · Pointwise 95% Wilson intervals"
        ),
    ]
    for tick in range(0, 26, 5):
        x = LEFT + tick * SCALE
        svg.append(f'<path d="M {x:g} {top} V {bottom}" stroke="#dce3eb"/>')
        svg.append(label(x, bottom + 20, str(tick), 'text-anchor="middle"'))
    nominal = LEFT + SCALE
    svg.append(f'<path d="M {nominal:g} {top} V {bottom}" '
               'stroke="#4b5968" stroke-dasharray="4 3"/>')
    svg.append(label(nominal + 4, top - 8, "1% nominal", 'font-size="11"'))
    svg.append(label((LEFT + RIGHT) / 2, bottom + 41, "False-positive rate (%)",
                     'text-anchor="middle" font-weight="600"'))

    for index, (name, cells) in enumerate(panels.items()):
        center = top + 26 + index * 51
        svg.append(label(24, center + 4, name))
        svg.append(f'<path d="M 24 {center + 25} H {RIGHT}" stroke="#e9edf2"/>')
        for offset, (method, _, color) in zip((-15, -5, 5, 15), METHODS, strict=True):
            y = center + offset
            rejects, draws = cells[method]
            rate = 100 * rejects / draws
            lo, hi = (LEFT + 100 * SCALE * bound for bound in wilson(rejects, draws, 1.959964))
            x = LEFT + rate * SCALE
            svg.append(f'<path d="M {lo:.2f} {y} H {hi:.2f}" '
                       f'stroke="{color}" stroke-width="2"/>')
            svg.append(f'<circle cx="{x:.2f}" cy="{y}" r="3.7" fill="{color}"/>')

    for x, (_, name, color) in zip((24, 239, 446, 651), METHODS, strict=True):
        y = bottom + 70
        svg.append(f'<circle cx="{x + 4}" cy="{y - 4}" r="4" fill="{color}"/>')
        svg.append(label(x + 15, y, name))
    return "\n".join([*svg, "</g>", "</svg>", ""])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DATA / "session-10b-null-counts.csv")
    parser.add_argument("--output", type=Path, default=DATA / "synthetic-false-positive-rates.svg")
    args = parser.parse_args()
    args.output.write_text(plot(args.input), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
