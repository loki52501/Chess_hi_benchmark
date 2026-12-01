"""Checks on the real knowledge/ folder (every other test runs on the seed copy in tests/seed/)."""
import features, memory, retrieval
from conftest import LIVE_KNOWLEDGE, SEED_KNOWLEDGE

def learned(mem):   # the entries Claude added on top of the seed
    seed = {e["id"] for e in memory.entries(memory.load(SEED_KNOWLEDGE))}
    return [e for e in memory.entries(mem) if e["id"] not in seed]

def test_live_memory_meets_the_contract():
    mem = memory.load(LIVE_KNOWLEDGE)   # raises KnowledgeError with every problem
    assert memory.problems(mem) == []
    retrieval.Retriever(mem, retrieval.load_policy(LIVE_KNOWLEDGE))

def test_live_index_tags_exist_in_features():
    mem = memory.load(LIVE_KNOWLEDGE)
    used = {t for e in memory.entries(mem) for key in ("tags_required", "tags_boost") for t in (e["index"].get(key) or [])}
    assert used - set(features.TAGS) == set()

def test_learned_entries_are_not_filed_under_concept():
    assert [e["id"] for e in learned(memory.load(LIVE_KNOWLEDGE)) if e["class"] == "Concept"] == []
