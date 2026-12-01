"""The lesson log of a game: games/lessons_<i>.jsonl and a readable games/lessons_<i>.txt.
One record per Claude move with every knowledge entry related to the position: the entries that passed retrieval's
first stage (ranked), the candidates whose trigger_code was false there, and whatever else is in the prompt. For each:
id, name, class, score and rank, whether it is in the prompt and how (or why not), the tag match, the trigger_code
value, whether Claude cited it, and the entry's full text the first time it appears in the game.
At the end of the game the entries the postmortem, the drills and the retests created or changed are added, with their
full text and the changelog line that names the source.
Logging only: nothing here is read when a prompt is built, and a failure never costs a move."""
import json, os, re
import match, memory, retrieval

ENABLED = True
IDS = re.compile(r"\b([A-Z]{1,2}\d{2,3})\b")
_seen = {}   # game -> the ids whose text is already in its log

def path(name, ext="jsonl"):
    return match.games_file(f"lessons_{name}.{ext}")

def write(name, rec, text):
    with open(path(name), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    with open(path(name, "txt"), "a", encoding="utf-8") as f:
        f.write(text + "\n")

def records(name):
    if not os.path.exists(path(name)):
        return []
    return [json.loads(l) for l in open(path(name), encoding="utf-8") if l.strip()]

def seen(name):
    if name not in _seen:
        _seen[name] = {e["id"] for r in records(name) for e in r.get("entries") or [] if e.get("text")}
    return _seen[name]

def start(name, folder=None):
    """The first line of the log: how long the memory's changelog is now, so close() can tell what the game added."""
    if not ENABLED or os.path.exists(path(name)):   # a resumed game keeps its log
        return
    mem = memory.load(folder)
    rec = dict(type="start", game=name, changelog_len=len(mem.get("changelog") or []), entries_in_memory=len(memory.entries(mem)))
    write(name, rec, f"LESSON LOG of game {name}: {rec['entries_in_memory']} entries in memory at the start\n")

def tag_match(leaf, sig):   # full: every required tag is true here; partial: some; none; no required tags
    need, tags = (leaf.get("index") or {}).get("tags_required") or [], set(sig.get("tags") or [])
    if not need:
        return "no required tags"
    hit = sum(t in tags for t in need)
    return "full" if hit == len(need) else "partial" if hit else "none"

def status(leaf, result):   # (in the prompt?, how or why not)
    i = leaf["id"]
    if i in {l["id"] for l in result.get("packed") or []}:
        return True, ("core entry, added outside the budget" if i in (result.get("core_added") or []) else
                      "reserved place" if i in (result.get("slot") or []) else
                      "core entry" if i in retrieval.CORE else "budget")
    if (result.get("trigger_code") or {}).get(i) is False and i not in {l["id"] for _, l, _ in result.get("ranked") or []}:
        return False, "excluded: trigger_code false"
    if i in (result.get("evicted") or []):
        return False, "evicted by a reserved place"
    if i in (result.get("crowded") or []):
        return False, "crowded out by the group order (budget)"
    return False, "below the budget cut"

def record(name, board, san, sig, result, info, leaves=()):
    """One move: called after the move is chosen. leaves: every resolved entry (for candidates outside the ranking)."""
    if not ENABLED or name is None:
        return
    ranked = result.get("ranked") or [(s, l, m) for s, l, m in result.get("top") or []]
    rows, inside = [], set()
    for k, (s, leaf, matched) in enumerate(ranked, 1):
        rows.append((leaf, dict(score=round(s, 2), rank=k, matched=list(matched))))
        inside.add(leaf["id"])
    by_id = {l["id"]: l for l in leaves}
    for leaf in result.get("packed") or []:   # in the prompt without a rank here: kept from the last position, or a core entry added
        if leaf["id"] not in inside:
            rows.append((leaf, dict(score=None, rank=None, matched=[]))); inside.add(leaf["id"])
    for i, v in sorted((result.get("trigger_code") or {}).items()):
        if v is False and i not in inside and i in by_id:
            rows.append((by_id[i], dict(score=None, rank=None, matched=[]))); inside.add(i)
    cited, code, entries, lines = set(info.get("cited") or []), result.get("trigger_code") or {}, [], []
    for leaf, extra in rows:
        shown, how = status(leaf, result)
        e = dict(id=leaf["id"], name=leaf.get("name"), **{"class": leaf["class"]}, **extra, cost_tokens=leaf.get("cost_tokens"), shown=shown,
                 status=how, tag_match=tag_match(leaf, sig), source_match=retrieval.source_match(leaf, sig) or None,
                 trigger_code=code.get(leaf["id"]), cited=leaf["id"] in cited)
        if leaf["id"] not in seen(name):
            e["text"] = memory.render(leaf)
            seen(name).add(leaf["id"])
        entries.append(e)
        lines.append(f"  {'SHOWN ' if shown else 'not   '} {e['id']:5} {e['name']} ({e['class']}); "
                     + (f"score {e['score']}, rank {e['rank']}; " if e["rank"] else "") + f"{how}; tags: {e['tag_match']}"
                     + (f" ({', '.join(e['matched'])})" if e["matched"] else "")
                     + ("" if e["trigger_code"] is None else f"; trigger_code {'true' if e['trigger_code'] else 'FALSE'}")
                     + (f"; learned from this position ({e['source_match']})" if e["source_match"] else "") + ("; CITED" if e["cited"] else "")
                     + (f"\n         first time in this game, full text: {e['text']}" if "text" in e else ""))
    rec = dict(type="move", game=name, ply=len(board.move_stack) + 1, move_number=board.fullmove_number, san=san, phase=sig["phase"],
               tags=list(sig.get("tags") or []), memory=bool(info.get("memory", True)), shown=[e["id"] for e in entries if e["shown"]],
               cited=sorted(cited), entries=entries)
    write(name, rec, f"Move {rec['move_number']} {san} ({rec['phase']}); tags: {', '.join(rec['tags']) or '-'}; "
                     f"{len(rec['shown'])} entries in the prompt, {len(entries) - len(rec['shown'])} related but not shown; cited: {', '.join(rec['cited']) or '-'}\n"
                     + ("\n".join(lines) if lines else "  (no memory in this prompt)") + "\n")

def close(name, folder=None, since=None):
    """The end of the game: every changelog line the memory got since start(), and every entry those lines name, with
    its full text as it stands now. since: the changelog length to count from (default: what start() wrote)."""
    if not ENABLED:
        return None
    recs = records(name)
    if any(r.get("type") == "end" for r in recs):
        return None
    if since is None:
        since = next((r["changelog_len"] for r in recs if r.get("type") == "start"), None)
    if since is None:
        return None
    mem = memory.load(folder)
    new = (mem.get("changelog") or [])[since:]
    leaves = {l["id"]: l for l in memory.leaves(mem)}
    changed = []
    for line in new:
        text = line.get("change", "")
        added = set(re.findall(r"added ([A-Z]{1,2}\d{2,3})", text))
        for i in dict.fromkeys(IDS.findall(text)):
            if i in leaves and i not in {c["id"] for c in changed}:
                e = memory.find(mem, i)
                changed.append(dict(id=i, name=e.get("name"), **{"class": e["class"]}, change="created" if i in added else "changed",
                                    source=text, text=memory.render(leaves[i]), examples=len(e.get("examples") or []),
                                    last_example=((e.get("examples") or [{}])[-1].get("note") if e.get("examples") else None)))
    rec = dict(type="end", game=name, changelog=[l.get("change", "") for l in new], entries=changed)
    write(name, rec, f"\nAFTER THE GAME: {len(new)} changelog lines, {sum(c['change'] == 'created' for c in changed)} entries created, "
                     f"{sum(c['change'] == 'changed' for c in changed)} changed\n"
                     + "\n".join(f"  changelog: {l.get('change', '')}" for l in new) + "\n"
                     + "\n".join(f"  {c['change'].upper()} {c['id']} {c['name']} ({c['class']}), {c['examples']} examples\n         source: {c['source']}\n"
                                 f"         full text now: {c['text']}" + (f"\n         latest example: {c['last_example']}" if c["last_example"] else "")
                                 for c in changed))
    return rec
