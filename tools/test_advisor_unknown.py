"""Validate host-generated unknown-field fixtures through the unmodified Advisor model.

First run SpireHost obs --selftest --cases advisor_unknown_cards --unknown-frames DIR
with the current game's --game-dir and the official Advisor --vocab-dir.
Then run this script with --frames DIR. Requires installed Advisor and Fool weights.
"""
import argparse
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "SpireReviewInGame/bridge"))
    import review

    backend = review.SpireNetBackend(review.search_game(), review.ADVISOR / "models")
    from spire.proto import check_frame
    s = backend.schema
    for serial, card in enumerate(("STRIKE_FOOL", "HARMONIC_SHIELD", "TUNE"), 1):
        payload = (args.frames / (card + ".bin")).read_bytes()
        frame = backend.decode(payload)
        check_frame(frame)
        unknown = [row for row in frame.table(s.Table.VARS) if int(row[s.VarCol.VAR_ID]) == 1]
        assert bool(unknown) == (card != "STRIKE_FOOL"), (card, "unexpected UNK encoding")
        result = backend.evaluate(frame, payload, "advisor-parity-" + card, serial, -1, True, "FOOL")
        assert review.probability(result.get("pwin")) is not None, result
        assert result.get("ok") and not result.get("error"), result
        assert not result.get("notes"), result
        assert not any(key in result for key in ("unsupported", "replay_status", "alternatives_blocked")), result
        print(json.dumps({"card": card, "pwin": result["pwin"], "model": result.get("model"),
                          "unknown_vars": len(unknown), "extra_annotation": False}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
