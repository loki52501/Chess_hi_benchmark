import os, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest
import match, memory

LIVE_KNOWLEDGE = memory.KNOWLEDGE_DIR                                        # the real knowledge/ folder (test_live_knowledge.py)
SEED_KNOWLEDGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed")   # the seed the tests are written against

@pytest.fixture(autouse=True)
def no_live_claude(monkeypatch):   # tests never call the real Claude CLI; a test that needs replies fakes ask_claude itself
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to call the real Claude CLI; fake match.ask_claude with canned replies")
    monkeypatch.setattr(match, "ask_claude", refuse)

@pytest.fixture(autouse=True)
def seed_knowledge(tmp_path, monkeypatch):
    """Every test sees a private copy of the seed knowledge, never knowledge/ itself: the series rewrites that folder
    as it learns, and the tests must neither depend on what it has learned nor write into it."""
    folder = tmp_path / "seed_knowledge"
    shutil.copytree(SEED_KNOWLEDGE, folder)
    monkeypatch.setattr(memory, "KNOWLEDGE_DIR", str(folder))

@pytest.fixture(autouse=True)
def no_safety_check(monkeypatch):
    """The pre-move safety check adds a follow-up call to every move; the tests that are not about it run without it
    (test_safety.py turns it on)."""
    monkeypatch.setattr(match, "SAFETY_CHECK", False)

@pytest.fixture(autouse=True)
def every_position_counts(monkeypatch):
    """The fake engine's lines are often all alike, which the gate would call "no clear best move" and not count. The
    tests that are not about that rule count every position (test_transfer.py tests the rule itself)."""
    import transfer
    monkeypatch.setattr(transfer, "counted", lambda r: True)

@pytest.fixture(autouse=True)
def skill_series_and_fast_engine(monkeypatch):
    """A new series is a rating ladder with 1 s per Stockfish move. The tests written for the fixed skill level keep it
    (test_ladder.py turns the ladder on), and the real engine, where a test uses it, moves fast."""
    import series
    monkeypatch.setattr(series, "LADDER", None)
    monkeypatch.setattr(match, "STOCKFISH_ELO", None)
    monkeypatch.setattr(match, "STOCKFISH_MOVE_TIME", 0.05)

@pytest.fixture(autouse=True)
def continuation_drills(monkeypatch):
    """A new drill is a narrow set (a few positions with one idea, one test, delayed retests). The tests written for
    the 20-move continuation drill and its three test cycles keep that format (test_set_drills.py turns the set on)."""
    import drills
    monkeypatch.setattr(drills, "FORMAT", "puzzle")

@pytest.fixture(autouse=True)
def switches_off(monkeypatch):
    """The later additions each have a switch (code-checked triggers, nearest neighbours, the lookahead, targets, the
    move proof). Whatever the series runs with, a test starts with all of them off and turns on what it tests."""
    import edge, neighbours, outcomes, proof, targets, triggers, twice
    for module in (edge, neighbours, outcomes, proof, targets, triggers, twice):
        monkeypatch.setattr(module, "ENABLED", False)
    monkeypatch.setattr(outcomes, "LEARN", False)
    import retrieval
    monkeypatch.setattr(retrieval, "CORE_ALWAYS", False)
    monkeypatch.setattr(proof, "DEEP", False)
    monkeypatch.setattr(proof, "SHADOW", False)
    monkeypatch.setattr(proof, "PHASES", None)
    monkeypatch.setattr(proof, "ROUNDS", 2)
