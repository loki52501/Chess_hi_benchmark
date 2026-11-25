import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest
import match

@pytest.fixture(autouse=True)
def no_live_claude(monkeypatch):   # tests never call the real Claude CLI; a test that needs replies fakes ask_claude itself
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to call the real Claude CLI; fake match.ask_claude with canned replies")
    monkeypatch.setattr(match, "ask_claude", refuse)
