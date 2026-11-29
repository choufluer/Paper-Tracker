from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_launchers_are_portable_and_explicit() -> None:
    for filename, mode in (("run_weekly.bat", "dry-run"), ("run_weekly_production.bat", "production")):
        content = (ROOT / filename).read_text(encoding="utf-8")
        assert "%~dp0" in content
        assert f"--mode {mode}" in content
        assert "D:\\" not in content
        assert "exit /b %ERRORLEVEL%" in content
