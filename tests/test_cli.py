from rate_odds_tracker.cli import main


def test_main_runs(capsys):
    assert main([]) == 0
    assert "rate-odds-tracker" in capsys.readouterr().out
