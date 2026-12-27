"""Offline host smoke test using a finished standard run and a temporary custom checkpoint.

Usage: python tools/test_seeded_replay.py MOD_DIRECTORY FINISHED.run COMBAT_FLOOR
"""
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile

RESET_FLAGS = 134216475  # Same observation options as CombatReplayClient.run_baseline.


def main():
    mod, path, floor = sys.argv[1:]
    mod, floor = Path(mod).resolve(), int(floor)
    sys.path.insert(0, str(mod / "bridge"))
    import bridge
    import combat_replay
    import review
    import room_replay

    advisor = review.search_game()
    if advisor is None:
        raise RuntimeError("SpireAdvisor is required for recorded observation checks.")
    sys.path.insert(0, str(advisor / "server"))
    run, attempt, original = bridge._load_combat_context(Path(path), floor)
    saved = review.read_json(original)
    if (saved["game_mode"] != "standard" or saved["is_custom_game"] or saved["modifiers"]
            or saved["rng"]["seed"] != run["seed"]):
        raise ValueError("Choose an ordinary solo Standard combat with a matching saved seed.")
    keys = bridge._extract_event_choice_keys(run, floor)
    disabled = bridge._extract_disabled_melted(original, attempt)
    with tempfile.TemporaryDirectory() as folder:
        # Keep the original journal, history and checkpoint read-only. This copy
        # goes directly to the host and can never be selected by the analyzer.
        custom = Path(folder) / "custom.save"
        custom.write_text(json.dumps(dict(saved, is_custom_game=True)), encoding="utf8")
        with closing(room_replay.ReplayProcess(mod / "replay-engine")) as client:
            ordinary = client.request(original, [], RESET_FLAGS)
            seeded = client.request(custom, [], RESET_FLAGS)
            # The first 64 bytes contain the transport header, including timing.
            if not ordinary or not seeded or ordinary[64:] != seeded[64:]:
                raise AssertionError("Room entry failed or the observation changed.")
            invalid = Path(folder) / "invalid.save"
            for changes in (dict(ascension=11), dict(modifiers=[{"id": "MODIFIER.DRAFT"}]),
                            dict(rng=dict(saved["rng"], seed=""))):
                invalid.write_text(json.dumps(dict(saved, is_custom_game=True, **changes)), encoding="utf8")
                if client.request(invalid, [], RESET_FLAGS) is not None:
                    raise AssertionError(f"Host accepted unsupported custom {next(iter(changes))}.")
        with closing(combat_replay.CombatReplayClient(*bridge._resolve_combat_engine(mod))) as client:
            def replay(file):
                baseline, _, gate = bridge.verify_fight(client, attempt, file, keys, disabled)
                if not gate["ok"]:
                    raise AssertionError(f"{file.name}: {gate['error']}")
                return baseline["frameDigests"], baseline["finalSnapshot"], baseline["resolvedHostActions"]

            if replay(original) != replay(custom):
                raise AssertionError("Combat observations, final state or actions changed.")
    print(f"PASS: standard and seeded custom room, {len(attempt['actions'])} combat actions")


if __name__ == "__main__":
    main()
