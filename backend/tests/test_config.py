"""Settings are read the same way wherever the server is started from."""

import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def load_config(env: dict, cwd: str) -> str:
    code = "import config, json; print(json.dumps([config.DOWNLOAD_DIR, config.NAVIDROME_MUSIC_PATHS_LIST]))"
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("DOWNLOAD_DIR", "NAVIDROME_MUSIC", "API_PORT"))}
    return subprocess.run([sys.executable, "-c", code], cwd=cwd, env={**clean, "PYTHONPATH": str(BACKEND), **env},
                          capture_output=True, text=True)


def test_relative_paths_are_relative_to_backend(tmp_path):
    out = load_config({"DOWNLOAD_DIR": "dl-test", "NAVIDROME_MUSIC_PATH": str(tmp_path / "music")}, cwd=str(tmp_path))
    assert out.returncode == 0, out.stderr
    assert str(BACKEND / "dl-test") in out.stdout
    (BACKEND / "dl-test").rmdir()


def test_bad_number_gives_a_clear_message(tmp_path):
    out = load_config({"API_PORT": "80OO", "DOWNLOAD_DIR": str(tmp_path / "dl"),
                       "NAVIDROME_MUSIC_PATH": str(tmp_path / "m")}, cwd=str(tmp_path))
    assert out.returncode != 0
    assert "API_PORT must be a number" in out.stderr
