import asyncio
import runpy
from pathlib import Path

import dotenv
import pytest


@pytest.mark.parametrize("filename", ["test_direct.py", "test_join.py"])
def test_importing_manual_script_does_not_run_it(filename, monkeypatch, tmp_path):
    def reject_start(*args, **kwargs):
        if args and hasattr(args[0], "close"):
            args[0].close()
        pytest.fail("A manual script started while being imported")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dotenv, "load_dotenv", reject_start)
    monkeypatch.setattr(asyncio, "run", reject_start)
    runpy.run_path(str(Path(__file__).resolve().parents[1] / filename))
