"""Examples as teaching material. An entry's rule text is general; its examples are the concrete positions behind
it: the move Claude played, what punished it, the right move and why. This module (1) fills every stored example with
what code can compute (tags, material, pawn structure) and what the puzzle, transfer and review files recorded about
that position, and (2) finds, for the position on the board, the few stored examples that are similar enough to be
worth showing in the prompt, each with its entry's rule under it."""
import glob, json, os
import chess
import features, match, memory, neighbours, phase as phases, tuning

W_TAGS, W_MATERIAL, W_PAWNS = 0.5, 0.2, 0.3   # how the similarity score is made up
RULE_TEXT = 170                               # characters kept of the entry's rule under an example
TEXT = 260                                    # characters kept of a punishment line or a reason

# --- what code can say about a position -------------------------------------------------------------------------------

def pawn_structure(board):   # "P:a2,b2,c3|p:a7,b6": both sides' pawns, from White's side
    side = lambda color: ",".join(sorted(chess.square_name(sq) for sq in board.pieces(chess.PAWN, color)))
    return f"P:{side(chess.WHITE)}|p:{side(chess.BLACK)}"

def describe(fen):
    """{mover, phase, tags, material, pawns} for the side to move, or None if the FEN does not parse."""
    try:
        board = chess.Board(fen)
    except ValueError:
        return None
    return dict(mover="white" if board.turn == chess.WHITE else "black", phase=phases.phase(board),
                tags=features.tags(board, board.turn), material=features.material_signature(board, board.turn),
                pawns=pawn_structure(board), fen=fen)

def jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a | b else 1.0

def pieces(material):   # "KQRRBP-KQRBNP" -> the multiset of pieces as numbered names, so two rooks differ from one
    out = []
    for side, part in enumerate(material.split("-")):
        seen = {}
        for letter in part:
            seen[letter] = seen.get(letter, 0) + 1
            out.append(f"{side}{letter}{seen[letter]}")
    return out

def similarity(a, b):
    """0..1 between two described positions: tag overlap, material signature and pawn-structure overlap."""
    return round(W_TAGS * jaccard(a["tags"], b["tags"]) + W_MATERIAL * jaccard(pieces(a["material"]), pieces(b["material"]))
                 + W_PAWNS * jaccard(a["pawns"].replace("|", ",").split(","), b["pawns"].replace("|", ",").split(",")), 3)

def likeness(here, ex):
    """How alike two described positions are, for source matches, the veto and the examples shown: the nearest-neighbour
    measure when neighbours.py is switched on, else similarity(). Thresholds go through neighbours.threshold()."""
    return neighbours.similarity(here, ex) if neighbours.ENABLED else similarity(here, ex)

def same_position(fen_a, fen_b):   # the same position, ignoring the move counters
    return " ".join(fen_a.split()[:4]) == " ".join(fen_b.split()[:4])

# --- filling the stored examples ----------------------------------------------------------------------------------------

def sources(games_dir=None):
    """What the run's files recorded per position (keyed by the FEN without counters): the move Claude played and its
    win%, the punishment line, the right move and its win%, and the verified reason."""
    games_dir = games_dir or match.GAMES_DIR
    key = lambda fen: " ".join(fen.split()[:4])
    found = {}
    def put(fen, **fields):
        slot = found.setdefault(key(fen), {})
        for k, v in fields.items():
            if v not in (None, "", []) and k not in slot:
                slot[k] = v
    read = lambda p: [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
    for p in sorted(glob.glob(os.path.join(games_dir, "drills", "puzzle_*.jsonl"))):   # the best source: a judged reason
        rows = [r for r in read(p) if r.get("kind") in ("try", "reveal") and r.get("fen")]
        for r in sorted(rows, key=lambda r: not (r.get("accepted") or r.get("revealed"))):   # the accepted answer's reason comes first
            proof = "; ".join(f"{c.get('line') or r.get('move')} -> {c['expect']}: {c['why']}" for c in r.get("claim_results") or []
                              if c.get("ok") and c.get("expect") != "win_at_least")
            if r.get("accepted") or r.get("revealed"):
                put(r["fen"], right=r.get("move"), right_win=r.get("win"),
                    reason=" ".join(x for x in [(r.get("correct_idea") or "").strip(), f"Verified: {proof}" if proof else ""] if x))
            elif r.get("move"):
                put(r["fen"], played=r["move"], played_win=r.get("win"), punishment=(r.get("punishment") or "").split(": win%")[0],
                    right=r.get("best_move"), right_win=r.get("best_win"), reason=(r.get("correct_idea") or "").strip())
    for p in sorted(glob.glob(os.path.join(games_dir, "drills", "transfer_*.jsonl"))):
        for r in read(p):
            if r.get("fen") and r.get("move") and not r.get("passed"):
                put(r["fen"], played=r["move"], played_win=r.get("win"), right=r.get("best_move"), right_win=r.get("best_win"),
                    reason=(r.get("correct_idea") or "").strip())
    for p in sorted(glob.glob(os.path.join(games_dir, "review_*.jsonl")) + glob.glob(os.path.join(games_dir, "drills", "review_*.jsonl"))):
        for r in read(p):
            if r.get("player") == "Claude" and r.get("fen_before") and r.get("cls") in ("Inaccuracy", "Mistake", "Miss", "Blunder"):
                put(r["fen_before"], played=r["san"], played_win=r.get("win_after"), punishment=f"after {r['line_after']}" if r.get("line_after") else None,
                    right=r.get("best_san"), right_win=r.get("win_before"), reason=f"engine line: {r['best_pv_san']}" if r.get("best_pv_san") else None)
    return found

def enrich(mem, found=None):
    """Fill every example with what is missing: the position's tags, material signature, pawn structure, phase and side
    to move (by code), and the teaching fields the run's files have for that position. Returns how many changed."""
    changed = 0
    for e in memory.entries(mem):
        for ex in e.get("examples") or []:
            if not isinstance(ex, dict) or not ex.get("fen"):
                continue
            before = dict(ex)
            if "tags" not in ex or "pawns" not in ex:
                d = describe(ex["fen"])
                if d:
                    ex.update(mover=d["mover"], phase=d["phase"], tags=d["tags"], material=d["material"], pawns=d["pawns"])
            known = (found or {}).get(" ".join(ex["fen"].split()[:4])) or {}
            for k in ("played", "played_win", "punishment", "right", "right_win", "reason"):
                if k not in ex and known.get(k) not in (None, ""):
                    ex[k] = known[k][:TEXT * 2] if isinstance(known[k], str) else known[k]
            changed += ex != before
    return changed

def backfill(mem_folder=None, games_dir=None):
    """Enrich the stored memory from the run's files and save it (through memory.save, with a changelog line)."""
    mem = memory.load(mem_folder)
    n = enrich(mem, sources(games_dir))
    if n:
        memory.save(mem, mem_folder, change=f"examples: filled position data and teaching fields for {n} examples from the puzzle, transfer and review files")
    return n

# --- finding the similar examples for a prompt -----------------------------------------------------------------------------

def usable(ex):   # has a position description and something to teach
    return isinstance(ex, dict) and ex.get("tags") is not None and ex.get("pawns") and (ex.get("right") or ex.get("note"))

def key_feature(ex, here=None):
    """What makes the example's position the same kind of position as the one on the board: the tags both have (or the
    example's own tags when there is no board), in words."""
    tags = [t for t in ex.get("tags") or [] if here is None or t in here["tags"]]
    return "; ".join(features.TAGS.get(t, t) for t in tags[:3])

def render(entry, ex, here=None, board=None):
    """Three plain statements and the rule: the feature the two positions share, the move that WORKED there and why,
    and the move that FAILED there with its refutation. If the failed move is legal on the board now, that is said."""
    where = f"Similar position (game {ex.get('game', '?')}, move {ex.get('move', '?')})"
    feature = key_feature(ex, here)
    lines = [where + (f" - what it shares with this one: {feature}" if feature else "")]
    if ex.get("right"):
        lines.append(f"  WORKED: {ex['right']}" + (f" (win% {ex['right_win']})" if ex.get("right_win") is not None else "")
                     + f" - {(ex.get('reason') or ex.get('note') or 'see the rule below').strip()[:TEXT]}")
        if ex.get("played") and ex.get("played") != ex.get("right"):
            refuted = f", refuted {ex['punishment'].strip()[:TEXT]}" if ex.get("punishment") else ""
            drop = f" (win% fell to {ex['played_win']})" if ex.get("played_win") is not None else ""
            legal = ""
            if board is not None:
                try:
                    board.parse_san(ex["played"])
                    legal = f" {ex['played']} is legal here too: do not play it unless you can show why this position differs."
                except ValueError:
                    pass
            lines.append(f"  FAILED: {ex['played']}{refuted}{drop}.{legal}")
    else:
        lines.append(f"  {ex['note'].strip()[:TEXT * 2]}")
    text = "\n".join(lines)
    how = entry["how_to_use"]
    how = "; ".join(f"{k}: {memory.text(v)}" for k, v in how.items()) if isinstance(how, dict) else memory.text(how)
    return f"{text}\n  Rule [{entry['id']}] {entry.get('name', entry['id'])}: {how[:RULE_TEXT]}"

def similar(mem, board, exclude_exact=False, folder=None):
    """The stored examples most like this position: same phase and side to move, similarity at least
    example_min_similarity, at most examples_shown, inside example_budget tokens. exclude_exact (transfer tests): never an
    example from this very position. Returns [{id, game, move, score, played, right, text}]."""
    t = tuning.load(folder)
    if t["examples_shown"] <= 0 or t["example_budget"] <= 0:
        return []
    here = describe(board.fen())
    scored = []
    for e in memory.entries(mem):
        for ex in e.get("examples") or []:
            if not usable(ex) or ex.get("phase") != here["phase"] or ex.get("mover") != here["mover"]:
                continue
            exact = same_position(ex["fen"], board.fen())
            if exact and exclude_exact:
                continue
            score = 1.0 if exact else likeness(here, ex)
            if score >= neighbours.threshold(t["example_min_similarity"]):
                scored.append((score, e, ex))
    scored.sort(key=lambda x: (-x[0], x[1]["id"], str(x[2].get("game")), str(x[2].get("move"))))
    shown, used, seen = [], 0, set()
    for score, e, ex in scored:
        fen_key = " ".join(ex["fen"].split()[:4])
        text = render(e, ex, here, board)
        cost = memory.estimate_tokens(text)
        if fen_key in seen or len(shown) >= t["examples_shown"] or used + cost > t["example_budget"]:
            continue
        seen.add(fen_key)
        used += cost
        shown.append(dict(id=e["id"], game=ex.get("game"), move=ex.get("move"), score=score, played=ex.get("played"), right=ex.get("right"),
                          text=text))
    return shown

def block(shown):   # the prompt section
    if not shown:
        return ""
    return "SIMILAR POSITIONS FROM YOUR OWN GAMES (the feature shared, the move that worked, the move that failed, and the rule):\n" + "\n".join(x["text"] for x in shown) + "\n\n"

def label(shown):   # for the logs: ["P26@g6m26:0.71", ...]
    return [f"{x['id']}@g{x['game']}m{x['move']}:{x['score']}" for x in shown]
