import json

from salieri.lab_tiers import _write_manifest, results


def test_manifest_hides_the_tier_and_results_reveal_it(tmp_path):
    key = {"clips": {
        "aa": {"request": 0, "tier": "opus-medium", "cost_usd": 0.2, "seconds": 30, "audio": "aa.mp3", "title": "T"},
        "bb": {"request": 0, "tier": "sonnet-medium", "cost_usd": 0.05, "seconds": 12, "audio": "bb.mp3", "title": "U"},
    }}
    kp = tmp_path / "lab" / "tiers_key.json"
    kp.parent.mkdir(parents=True)
    m = _write_manifest(key, ["ask"], tmp_path / "manifest.json", kp)
    assert "opus" not in json.dumps(m) and "sonnet" not in json.dumps(m) and {c["id"] for c in m["items"][0]["clips"]} == {"aa", "bb"}
    r = results(tmp_path, [{"ratings": {"aa": 4, "bb": 2}, "favourites": {"0": "aa"}}])
    assert r["tiers"]["opus-medium"]["mean_rating"] == 4 and r["tiers"]["opus-medium"]["favourite"] == 1
    assert r["tiers"]["sonnet-medium"]["mean_seconds"] == 12 and r["clips"]["bb"]["tier"] == "sonnet-medium"
