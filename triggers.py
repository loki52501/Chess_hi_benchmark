"""Code-checked triggers. An entry may carry trigger_code: a boolean expression (and / or / not, brackets) over a small
vocabulary of facts code can check on the board without an engine - the tags of features.py plus a few primitives
below. Retrieval leaves an entry out where its trigger_code is false. The expression is written by Claude's own
learning calls (and once, for the entries that existed before, by a backfill call); code only parses it with its own
small parser (never eval), checks it against the entry's stored examples and evaluates it."""
import collections, glob, json, os, re
import chess
import features

ENABLED = True           # retrieval excludes entries whose trigger_code is false, and the learning prompts ask for one
MAX_CHARS = 300          # a longer expression is rejected
MAX_CLAUSES = 3          # names in one expression (each use counts): a longer one is fitted to its examples
MIN_RATE = 0.005         # an expression true in a smaller share of the logged positions is fitted to its examples
MIN_LOGGED = 200         # the share is only checked once this many logged positions exist
LIMITS = True            # the two limits above (off = only syntax, vocabulary and the entry's own examples are checked)
ARCHIVES = ("games_skill10",)
GOOD_LOSS = 2.0          # a followed lesson check on a move that lost less than this many win% is a good follow
MAX_FALSE = 0.10         # an expression false on a larger share of its entry's logged good follows is too narrow
MIN_FOLLOWS = 5          # ... checked once the entry has this many
HOLD_OUT = ()            # games whose rows the good-follow check does not look at (kept back to measure it)

# --- the primitives added to the tags (all engine-free) ---------------------------------------------------------------------

def forward(sq, color):
    return sq + (8 if color == chess.WHITE else -8)

def passer_can_advance(board, color):   # a passed pawn whose next square is empty and not attacked more than defended
    for sq in features.passed_pawns(board, color):
        nxt = forward(sq, color)
        if 0 <= nxt < 64 and board.piece_at(nxt) is None and len(board.attackers(not color, nxt)) <= len(board.attackers(color, nxt)):
            return True
    return False

def pinned_squares(board, color):   # color's pieces pinned to the king, or shielding the queen from a line piece
    return ({sq for sq, p in board.piece_map().items() if p.color == color and p.piece_type != chess.KING and board.is_pinned(color, sq)}
            | set(features.shields_queen(board, color)))

def pinned_piece_attacked(board, color):   # a pinned piece of color can be captured (the enemy attacks it)
    return any(board.is_attacked_by(not color, sq) for sq in pinned_squares(board, color))

def attacked_by_lower(board, color):   # a piece of color (not a pawn) is attacked by an enemy piece of lower value
    for sq, p in board.piece_map().items():
        if p.color == color and p.piece_type not in (chess.PAWN, chess.KING):
            if any(features.VALUES[board.piece_type_at(a)] < features.VALUES[p.piece_type] and board.piece_type_at(a) != chess.KING
                   for a in board.attackers(not color, sq)):
                return True
    return False

def heavy_on_king_file(board, color):   # a rook or queen of color stands on the file of the enemy king
    king = board.king(not color)
    return king is not None and any(chess.square_file(sq) == chess.square_file(king)
                                    for sq in board.pieces(chess.ROOK, color) | board.pieces(chess.QUEEN, color))

def to_move(board, color):   # the same position with color to move (for "can I ..." facts)
    if board.turn == color:
        return board
    b = board.copy(stack=False)
    b.turn = color
    b.ep_square = None
    return b

def can_give_check(board, color):
    b = to_move(board, color)
    return b.is_valid() and any(b.gives_check(m) for m in b.legal_moves)

PRIMITIVES = {
    "my_passer_can_advance": ("my passed pawn's next square is empty and not attacked more than defended", lambda b, me: passer_can_advance(b, me)),
    "enemy_passer_can_advance": ("an enemy passed pawn's next square is empty and not attacked more than defended", lambda b, me: passer_can_advance(b, not me)),
    "capture_of_pinned_piece": ("I attack an enemy piece that is pinned to its king or queen", lambda b, me: pinned_piece_attacked(b, not me)),
    "my_pinned_piece_attacked": ("the enemy attacks a piece of mine that is pinned to my king or queen", lambda b, me: pinned_piece_attacked(b, me)),
    "my_piece_attacked_by_lower": ("a piece of mine is attacked by an enemy piece of lower value", lambda b, me: attacked_by_lower(b, me)),
    "enemy_piece_attacked_by_lower": ("an enemy piece is attacked by a piece of mine of lower value", lambda b, me: attacked_by_lower(b, not me)),
    "my_heavy_on_enemy_king_file": ("my rook or queen stands on the file of the enemy king", lambda b, me: heavy_on_king_file(b, me)),
    "enemy_heavy_on_my_king_file": ("an enemy rook or queen stands on the file of my king", lambda b, me: heavy_on_king_file(b, not me)),
    "in_check": ("my king is in check", lambda b, me: to_move(b, me).is_check() if to_move(b, me).is_valid() else False),
    "can_give_check": ("I have a move that gives check", lambda b, me: can_give_check(b, me)),
}

def primitives():   # the primitives above, and the edge facts when edge.py is switched on
    import edge
    return {**PRIMITIVES, **edge.primitives()}

def vocabulary():   # name -> what it means: every tag, then the primitives
    return {**features.TAGS, **{name: text for name, (text, _) in primitives().items()}}

def facts(board, me=None, tags=None):
    """The names that are true in this position from me's side (default: the side to move). tags: features.tags if at hand."""
    me = board.turn if me is None else me
    return set(features.tags(board, me) if tags is None else tags) | {name for name, (_, test) in primitives().items() if test(board, me)}

def facts_at(fen):   # from the side to move; None if the FEN does not parse
    try:
        board = chess.Board(fen)
    except ValueError:
        return None
    return facts(board)

# --- the expression: a small parser, no eval --------------------------------------------------------------------------------

TOKEN = re.compile(r"\s*(?:(\(|\))|([A-Za-z_][A-Za-z0-9_]*))")

class TriggerError(ValueError):
    """The expression does not parse."""

def tokens(expr):
    out, pos, expr = [], 0, expr.strip()
    while pos < len(expr):
        m = TOKEN.match(expr, pos)
        if not m:
            raise TriggerError(f"unexpected character {expr[pos:pos + 10].strip()[:1]!r}")
        out.append(m.group(1) or m.group(2))
        pos = m.end()
    return out

def parse(expr):
    """The expression as a tree: a name, ("not", x), ("and", a, b) or ("or", a, b). not binds tightest, then and, then or."""
    if not isinstance(expr, str) or not expr.strip():
        raise TriggerError("empty expression")
    toks, pos = tokens(expr), 0
    def peek():
        return toks[pos] if pos < len(toks) else None
    def take():
        nonlocal pos
        pos += 1
        return toks[pos - 1]
    def atom():
        t = peek()
        if t is None:
            raise TriggerError("the expression ends too early")
        take()
        if t == "(":
            node = either()
            if peek() != ")":
                raise TriggerError("a bracket is not closed")
            take()
            return node
        if t == ")" or t.lower() in ("and", "or"):
            raise TriggerError(f"unexpected {t!r}")
        if t.lower() == "not":
            return ("not", atom())
        return t
    def both():
        node = atom()
        while peek() is not None and peek().lower() == "and":
            take()
            node = ("and", node, atom())
        return node
    def either():
        node = both()
        while peek() is not None and peek().lower() == "or":
            take()
            node = ("or", node, both())
        return node
    tree = either()
    if pos != len(toks):
        raise TriggerError(f"unexpected {toks[pos]!r}")
    return tree

def names(tree):
    return {tree} if isinstance(tree, str) else set().union(*(names(t) for t in tree[1:]))

def clauses(tree):   # how many names the expression uses, each use counted
    return 1 if isinstance(tree, str) else sum(clauses(t) for t in tree[1:])

def value(tree, true):
    if isinstance(tree, str):
        return tree in true
    if tree[0] == "not":
        return not value(tree[1], true)
    if tree[0] == "and":
        return value(tree[1], true) and value(tree[2], true)
    return value(tree[1], true) or value(tree[2], true)

def problems(expr):
    """Why the expression cannot be used ([] = fine): it must parse and use only names of the vocabulary."""
    if not isinstance(expr, str):
        return ["trigger_code must be one line of text"]
    if len(expr) > MAX_CHARS:
        return [f"trigger_code is longer than {MAX_CHARS} characters"]
    try:
        tree = parse(expr)
    except TriggerError as e:
        return [f"trigger_code does not parse: {e}"]
    unknown = sorted(names(tree) - set(vocabulary()))
    if unknown:
        return [f"trigger_code uses names that do not exist ({', '.join(unknown)})"]
    if LIMITS and clauses(tree) > MAX_CLAUSES:
        return [f"trigger_code has {clauses(tree)} clauses (at most {MAX_CLAUSES}): shorten it to the few facts that matter most"]
    return []

_logged = {}

def logged_facts(games_dir=None):
    """The facts of every logged position where Claude was to move (this run's reviews and the archived runs'), as a
    list of sets; read again only when a review file grows or is added."""
    import match
    games_dir = os.path.abspath(games_dir or match.GAMES_DIR)
    if os.path.basename(games_dir) == "drills":
        games_dir = os.path.dirname(games_dir)
    files = sorted(f for d in [games_dir] + [os.path.join(os.path.dirname(games_dir), a) for a in ARCHIVES]
                   for f in glob.glob(os.path.join(d, "review_*.jsonl")))
    key = (games_dir, len(files), sum(os.path.getsize(f) for f in files))
    if key not in _logged:
        found = []
        for f in files:
            try:
                rows = [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
            except (OSError, ValueError):
                continue
            for r in rows:
                true = facts_at(r["fen_before"]) if r.get("player") == "Claude" and r.get("fen_before") else None
                if true is not None:
                    found.append(frozenset(true))
        _logged.clear()
        _logged[key] = found
    return _logged[key]

_follows = {}

def good_follows(games_dir=None):
    """{entry id: [(game, the facts of the position)]} for every logged move where Claude's lesson check said it followed
    the entry and the review rated the move within GOOD_LOSS of the best. From moves_<g>.jsonl, review_<g>.jsonl and
    the game's PGN (for the move history); read again only when a moves file grows or is added."""
    import match
    import chess.pgn
    games_dir = os.path.abspath(games_dir or match.GAMES_DIR)
    if os.path.basename(games_dir) == "drills":
        games_dir = os.path.dirname(games_dir)
    files = sorted(glob.glob(os.path.join(games_dir, "moves_*.jsonl")))
    key = (games_dir, len(files), sum(os.path.getsize(f) for f in files))
    if key not in _follows:
        found = {}
        for f in files:
            g = os.path.basename(f)[len("moves_"):-len(".jsonl")]
            try:
                moves = [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
                review = {r["ply"]: r for r in (json.loads(l) for l in open(os.path.join(games_dir, f"review_{g}.jsonl"), encoding="utf-8") if l.strip())}
                game = chess.pgn.read_game(open(os.path.join(games_dir, f"game_{g}.pgn"), encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if game is None or not any(m.get("lesson_checks") for m in moves):
                continue
            boards, board = {}, game.board()
            for ply, move in enumerate(game.mainline_moves(), 1):
                boards[ply] = board.copy()
                board.push(move)
            for m in moves:
                r = review.get(m.get("ply"))
                ids = [c["id"] for c in m.get("lesson_checks") or [] if c.get("outcome") == "followed"]
                if not ids or r is None or r.get("loss") is None or r["loss"] >= GOOD_LOSS or m["ply"] not in boards:
                    continue
                true = frozenset(facts(boards[m["ply"]]))
                for i in ids:
                    found.setdefault(i, []).append((int(g) if g.isdigit() else g, true))
        _follows.clear()
        _follows[key] = found
    return _follows[key]

def too_narrow(entry_id, expr, games_dir=None):
    """Why the expression is too narrow for its entry's logged good follows, or None: false on more than MAX_FALSE of
    them (games in HOLD_OUT are not looked at; fewer than MIN_FOLLOWS: not checked)."""
    rows = [true for g, true in good_follows(games_dir).get(entry_id, ()) if g not in HOLD_OUT]
    if len(rows) < MIN_FOLLOWS or problems(expr):
        return None
    tree = parse(expr)
    false = [true for true in rows if not value(tree, true)]
    if len(false) <= MAX_FALSE * len(rows):
        return None
    missing = collections.Counter(n for true in false for n in names(tree) if n not in true)
    return (f"it is false in {len(false)} of the {len(rows)} logged positions where you followed this entry and the move was good "
            f"(most often not true there: {', '.join(n for n, _ in missing.most_common(3))}): it is too narrow - widen it")

def rate(expr, games_dir=None):   # the share of logged positions where the expression is true; None with too few positions
    positions = logged_facts(games_dir)
    if len(positions) < MIN_LOGGED or problems(expr):
        return None
    tree = parse(expr)
    return sum(value(tree, true) for true in positions) / len(positions)

def evaluate(expr, true):   # the expression's value where these names are true; None if it cannot be used
    if problems(expr):
        return None
    return value(parse(expr), set(true))

# --- an entry's trigger_code against its own examples ------------------------------------------------------------------------

def proving(entry):
    """The stored positions the expression must be true in: the entry's examples with a move that worked there (right);
    if none has one yet (a new entry), every example with a position."""
    exs = [ex for ex in entry.get("examples") or [] if isinstance(ex, dict) and ex.get("fen")]
    return [ex for ex in exs if ex.get("right")] or exs

def rejection(entry, expr=None):
    """Why the entry's trigger_code is rejected, or None: it must be usable and true in every proving position."""
    expr = entry.get("trigger_code") if expr is None else expr
    found = problems(expr)
    if found:
        return found[0]
    tree = parse(expr)
    for ex in proving(entry):
        true = facts_at(ex["fen"])
        if true is not None and not value(tree, true):
            missing = sorted(n for n in names(tree) if n not in true)
            return (f"it is false in the entry's own example (game {ex.get('game', '?')}, move {ex.get('move', '?')}); "
                    f"not true there: {', '.join(missing) or '-'}")
    share = rate(expr) if LIMITS else None
    if share is not None and share < MIN_RATE:
        return (f"it is true in only {round(100 * share, 2)}% of the logged positions (under {100 * MIN_RATE}%): it is fitted to its "
                "examples - generalise it")
    if LIMITS and entry.get("id"):
        return too_narrow(entry["id"], expr)
    return None

def check_all(mem, entries, ask_again=()):
    """Drop every rejected trigger_code from these entries (the entry itself stays). Returns (log lines, problems):
    a rejected expression of an entry in ask_again is not dropped but reported as a problem, so the learning call is
    asked once to shorten or generalise it."""
    lines, problems = [], []
    for e in entries:
        if e.get("trigger_code") is None:
            continue
        why = rejection(e)
        if why and (e.get("id") in ask_again):
            problems.append(f"trigger_code of {e.get('id') or e.get('name')} ({e['trigger_code']!r}) is rejected: {why}. "
                            "Give one that holds, or leave trigger_code out")
        elif why:
            lines.append(f"trigger_code of {e.get('id') or e.get('name')} rejected ({e['trigger_code']!r}): {why}")
            del e["trigger_code"]
    return lines, problems

def applies(leaf, true):
    """Does the entry's trigger_code allow it here? True without one (or with one that cannot be used); else its value."""
    expr = leaf.get("trigger_code")
    if not expr:
        return True
    v = evaluate(expr, true)
    return True if v is None else v

def prompt_rules(fens=()):
    """What a learning prompt says about trigger_code. fens: the lessons' positions - the names true in each are listed."""
    here = ""
    for k, fen in enumerate(fens, 1):
        true = facts_at(fen)
        if true is not None:
            here += f"True in the position of lesson {k}: {', '.join(sorted(true)) or '(none)'}\n"
    return ("TRIGGER CODE. Every entry you add, and every entry you reword, also gets trigger_code: one line that code checks on the board "
            "before the entry is shown. It is a yes/no expression over the names below, joined with and / or / not and brackets, for "
            "example: enemy_piece_pinned and capture_of_pinned_piece and not material_down. Make it true exactly where the entry "
            "applies: it must be true in the entry's own example positions (code checks this and drops an expression that is "
            f"not), and false in positions where the entry would only distract. Use at most {MAX_CLAUSES} names: an expression "
            "that lists everything true in one example fits only that example and is rejected. Only these names exist:\n"
            + "\n".join(f"  {name}: {text}" for name, text in vocabulary().items()) + "\n"
            + "An entry's index (tags_required, tags_boost) takes tags only. These names are for trigger_code only and are not "
            "index tags: " + ", ".join(primitives()) + ".\n" + here)

# --- the one-time backfill: Claude writes a trigger_code for the entries that existed before -------------------------------

BACKFILL_SKIP = ("I01", "I08")   # the always-present general checks (retrieval.CORE) never get one
BACKFILL_EXAMPLES = 6            # of an entry's examples shown in the call, the most recent

BACKFILL_PROMPT = """You are Claude. This is one entry of your own chess memory. Before a move, code decides whether to show you
the entry. Write its trigger_code: one yes/no expression that code can check on the board, true exactly where this
entry applies and false where it would only distract.

THE ENTRY
{entry}

ITS STORED EXAMPLE POSITIONS (the names that are true in each, from the side to move)
{examples}

THE NAMES (join them with and / or / not and brackets; nothing else exists)
{names}

The expression must be true in every example position above that has a move that worked: code checks this and
rejects an expression that is not. Use at most {clauses} names: an expression that lists everything true in one
example fits only that example, and one that is true in almost no position is rejected as well. If no expression over these names describes where the entry applies, answer none.
{note}Answer with exactly:
<trigger_code>the expression, or none</trigger_code>"""

def backfill_prompt(leaf, entry, note=""):
    import memory
    shown = []
    for ex in [x for x in entry.get("examples") or [] if isinstance(x, dict) and x.get("fen")][-BACKFILL_EXAMPLES:]:
        true = facts_at(ex["fen"])
        if true is None:
            continue
        shown.append(f"- game {ex.get('game', '?')}, move {ex.get('move', '?')}"
                     + (f", the move that worked: {ex['right']}" if ex.get("right") else "")
                     + (f", the move that failed: {ex['played']}" if ex.get("played") and ex.get("played") != ex.get("right") else "")
                     + f"\n  true there: {', '.join(sorted(true)) or '(none)'}"
                     + (f"\n  note: {str(ex['note']).strip()[:300]}" if ex.get("note") else ""))
    index = entry.get("index") or {}
    text = (memory.render(leaf) + f"\n(phases: {', '.join(entry['phase'])}; index tags required: {index.get('tags_required') or []}, "
            f"boost: {index.get('tags_boost') or []})")
    return BACKFILL_PROMPT.format(entry=text, examples="\n".join(shown) or "(none stored)", note=note, clauses=MAX_CLAUSES,
                                  names="\n".join(f"  {name}: {what}" for name, what in vocabulary().items()))

def read_backfill(reply):   # the expression in the reply; "" for none; None if there is no answer to read
    m = re.search(r"<trigger_code>(.*?)</trigger_code>", reply or "", re.S | re.I)
    if not m:
        return None
    expr = " ".join(m.group(1).split()).strip("`")
    return "" if expr.lower() in ("none", "") else expr

def backfill(mem_folder=None, only=None, ask=None, save_every=10):
    """Ask Claude once per entry without a trigger_code (not the core entries) for one; a rejected expression is asked
    again once with the reason. Saved through memory.save with a changelog line. Returns {written, none, rejected}."""
    import match, memory
    ask = ask or (lambda prompt: match.ask_claude(prompt, effort="low"))
    mem = memory.load(mem_folder)
    out = dict(written=[], none=[], rejected=[])
    def store():
        if out["written"]:
            memory.save(mem, mem_folder, change="trigger_code backfill (written by Claude from each entry's text and examples): "
                                                 + ", ".join(out["written"][-save_every:] if save_every else out["written"]))
    todo = [e for e in memory.entries(mem) if not e.get("trigger_code") and e["id"] not in BACKFILL_SKIP and (only is None or e["id"] in only)]
    for n, e in enumerate(todo, 1):
        leaf, note, done = memory.resolve(mem, e), "", False
        for attempt in (1, 2):
            expr = read_backfill(ask(backfill_prompt(leaf, e, note)))
            if expr == "":
                out["none"].append(e["id"])
                match.log(f"trigger_code backfill {e['id']}: none")
                done = True
                break
            why = "no <trigger_code> answer" if expr is None else rejection(e, expr)
            if not why:
                e["trigger_code"] = expr
                out["written"].append(e["id"])
                match.log(f"trigger_code backfill {e['id']}: {expr}")
                done = True
                break
            match.log(f"trigger_code backfill {e['id']} rejected (attempt {attempt}, {expr!r}): {why}")
            note = f"YOUR LAST ANSWER WAS REJECTED: {expr!r} - {why}. Write one that holds, or none.\n"
        if not done:
            out["rejected"].append(e["id"])
        if save_every and n % save_every == 0:
            store()
    store()
    return out

def adopt(source_folder, mem_folder=None):
    """Take over the trigger_code expressions Claude wrote in an earlier backfill (another knowledge folder, e.g. the copy
    the offline measurement used): each one is checked again against the entry as it is now (its examples, the limits,
    its good follows) and stored only if it holds. Saved through memory.save with a changelog line. Returns
    {adopted, rejected}; entries without one afterwards are left to backfill()."""
    import match, memory
    source, mem = memory.load(source_folder), memory.load(mem_folder)
    out = dict(adopted=[], rejected=[])
    for e in memory.entries(mem):
        old = memory.find(source, e["id"])
        expr = (old or {}).get("trigger_code")
        if e.get("trigger_code") or not expr or e["id"] in BACKFILL_SKIP:
            continue
        why = rejection(e, expr)
        if why:
            out["rejected"].append(e["id"])
            match.log(f"trigger_code of {e['id']} not taken over ({expr!r}): {why}")
        else:
            e["trigger_code"] = expr
            out["adopted"].append(e["id"])
    if out["adopted"]:
        memory.save(mem, mem_folder, change="trigger_code backfill (written by Claude from each entry's text and examples; taken over from the measured "
                                            "offline backfill after re-checking): " + ", ".join(out["adopted"]))
    return out
