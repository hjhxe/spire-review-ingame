"""Offline integration check: python tools/test_aiow_post_combat.py RUN REPORT [--engine DIR]."""
import argparse
import base64
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("report", type=Path, help="AIow report for this completed run")
    parser.add_argument("--engine", type=Path, help="replay-engine directory")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
    import aiow
    import bridge
    import combat_diff
    import combat_replay
    import review

    recording = bridge._load_combat_recording(args.run)
    run, journal, _, _ = recording
    report = review.read_json(args.report)
    mod = review.search_game()
    adapter = aiow.discover(mod, review.char_key(run["players"][0]["character"]))
    if (report["report_run_hash"] != combat_diff.file_sha256(args.run)
            or report["report_model_hash"] != adapter.model_hash):
        raise ValueError("Run or model does not match the report")
    points = {(p["session"], p["serial"]): p for p in report["points"]
              if p.get("review_kind") == "fight" and p["kind"] == "REWARD"}
    if not points:
        raise ValueError("No ordinary post-combat reward to verify")
    frames = review.ADVISOR / "frames"
    paths = bridge._resolve_combat_engine(Path(bridge.__file__).parent.parent, args.engine)
    with combat_replay.CombatReplayClient(*paths) as client:
        for folder in journal.sessions(frames):
            for (_, serial, _, _), raw in journal.verified_entries(folder):
                point = points.pop((folder.name, serial), None)
                if point is None:
                    continue
                floor = point["floor"]
                _, attempt, save = bridge._load_combat_context(args.run, floor, recording=recording)
                baseline, _ = client.run_baseline(
                    save, attempt["actions"], capture_frames=True, aiow_config=adapter.aiow_config,
                    event_choice_keys=bridge._extract_event_choice_keys(run, floor),
                    disabled_melted=bridge._extract_disabled_melted(save, attempt))
                gate = combat_replay.verify_baseline(baseline, attempt=attempt, frames_root=frames,
                                                     require_l3_match=False)
                if not gate["ok"]:
                    raise ValueError(f"Floor {floor}: {gate['error']}")
                if base64.b64decode(baseline.get("rewardFrame") or "")[64:] != raw[64:]:
                    raise ValueError(f"Floor {floor}: replay differs from the recorded public reward")
                if point["pwin"] is None or baseline.get("aiowReward") != point["pwin"]:
                    raise ValueError(f"Floor {floor}: replay differs from the report's reward estimate")
                print(f"PASS floor {floor}: public reward and AIow estimate")
    if points:
        raise ValueError(f"Missing verified reward frames: {len(points)}")


if __name__ == "__main__":
    main()
