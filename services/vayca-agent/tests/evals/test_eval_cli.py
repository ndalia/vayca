import json
import sys

from evals.cli import main


def test_compare_rejects_different_gold_and_never_promotes(tmp_path, monkeypatch, capsys):
    baseline, candidate = tmp_path / "baseline.json", tmp_path / "candidate.json"
    report = {"cases": [{"case_id": "one", "case_hash": "gold-one"}], "metrics": {"score": 0.5}}
    baseline.write_text(json.dumps(report))
    report["metrics"]["score"] = 0.8
    candidate.write_text(json.dumps(report))
    monkeypatch.setattr(sys, "argv", ["eval", "compare", str(baseline), str(candidate)])
    assert main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output["production_activated"] is False
    report["cases"][0]["case_hash"] = "different-gold"
    candidate.write_text(json.dumps(report))
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["same_cases"] is False
