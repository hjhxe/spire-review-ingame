"""Compare hand-rebuilt alternatives (B) against the room-replay oracle (A).

Run the same analysis twice: once with the installed replay engine (A preferred)
and once with replay disabled (B only).  Every decision that both runs scored is
compared option by option, so a wrong rule in the reconstruction shows up as a
difference against the engine's own answer.

Development aid, not part of the mod: it needs the local game, models and the
installed replay engine.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "SpireReviewInGame" / "bridge"
sys.path.insert(0, str(BRIDGE))

import progressive  # noqa: E402
import review  # noqa: E402

CATEGORIES = {"card", "shop", "event", "rest", "ancient"}


def analyse(run_path: Path, replay_dir: Path):
    return progressive.analyze(
        run_path,
        review.search_game(),
        emit=lambda _report: None,
        priority=lambda: (0, ""),
        progress=lambda _message: None,
        replay_dir=replay_dir,
        desktop=False,
    )


def decision_points(report):
    result = {}
    for point in report.get("points", []):
        category = point.get("review_category") or ""
        source = point.get("review_source") or ""
        if category in CATEGORIES and source:
            result[source] = point
    return result


def scored(point):
    return {choice["label"]: choice["win"]
            for choice in point.get("choice_results") or []
            if choice.get("win") is not None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--replay-engine", type=Path, required=True)
    parser.add_argument("--top", type=int, default=0, help="only print the worst N differences")
    args = parser.parse_args()

    print(f"analysing {args.run.name} with replay ...", flush=True)
    engine = analyse(args.run, args.replay_engine)
    print("analysing without replay ...", flush=True)
    rebuilt = analyse(args.run, args.replay_engine / "missing")

    oracle = decision_points(engine)
    other = decision_points(rebuilt)
    compared = 0
    disagreements = []
    for source, point in oracle.items():
        expected = scored(point)
        if not expected:
            continue
        actual_point = other.get(source)
        actual = scored(actual_point) if actual_point is not None else {}
        common = sorted(set(expected) & set(actual))
        compared += 1
        if not common:
            disagreements.append((1.0, source, point, expected, actual, "no common option"))
            continue
        differences = [(label, expected[label], actual[label]) for label in common]
        worst = max(abs(a - b) for _, a, b in differences)
        disagreements.append((worst, source, point, expected, actual, differences))
    disagreements.sort(key=lambda item: item[0], reverse=True)
    limit = args.top or len(disagreements)
    print(f"\ncompared {compared} decisions; worst {min(limit, len(disagreements))} shown\n")
    for worst, source, point, expected, actual, detail in disagreements[:limit]:
        print(f"[{point.get('review_category')}] floor {point.get('floor')} "
              f"{point.get('review_label')}  source={source}  max diff={worst:.3f}")
        if isinstance(detail, str):
            print(f"    {detail}: oracle={sorted(expected)} rebuilt={sorted(actual)}")
            continue
        for label, a, b in detail:
            flag = "  <-- " if abs(a - b) >= 0.05 else ""
            print(f"    {label:28} engine={a:6.1%}  rebuilt={b:6.1%}  diff={b - a:+6.1%}{flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
