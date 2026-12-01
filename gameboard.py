"""GameBoard: the decision maker. Owns the per-game state (games/state_<i>.yaml) and applies the knowledge in a fixed
order on every move: opportunity scan, invariant veto, transition check, plan direction, patterns, tie-break.
Code computes what it can with python-chess (never the engine); Claude does the rest from the prompt."""
import os, re
import chess
import yaml
import examples, features, guard, match, memory, outcomes, phase as phases, proof, retrieval, safety, targets, twice

EFFORT = {"opening": "low", "middlegame": "medium", "endgame": "high"}
PROMPT_TOKENS = 4000          # the move prompt stays under this (4 characters per token)
RECENT_MOVES = 15             # moves of history shown
PLAN_STALL = 6                # a plan active this many moves with no switch is flagged as stalled
MAX_LISTED = 8                # most moves listed per code check
MAX_NOTES = 5                 # commitments and watchlist entries kept
TAG = re.compile(r"<(scan|veto|imbalances|plan|patterns|candidates|state|cited|reason|move)>(.*?)</\1>", re.S | re.I)
ASSESSMENT = re.compile(r"<assessment\b([^>]*)/?>", re.I)
ATTR = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
IMBALANCE_LINE = re.compile(r"(" + "|".join(memory.IMBALANCES) + r")\D*?([+-]?\d)\D+?([+-]?\d)\s*[:,-]?\s*(.*)", re.I)
IDS = re.compile(r"\b([A-Z]{1,2}\d{2,3})\b")

def new_state(i, color):
    return dict(game=i, color="white" if color == chess.WHITE else "black", move=0, phase="opening",
                imbalances=dict(me={d: 0 for d in memory.IMBALANCES}, them={d: 0 for d in memory.IMBALANCES}),
                active_plan=None, commitments=[], watchlist=[], assessments=[], phase_history=[], target=None)

# --- parsing Claude's reply ----------------------------------------------------------------------------------

def parse_reply(text):
    """{field: text} for every tag found, plus assessment {eval, trend, why}; missing fields are simply absent."""
    found = {m.group(1).lower(): m.group(2).strip() for m in TAG.finditer(text or "")}
    a = ASSESSMENT.search(text or "")
    if a:
        attrs = {k.lower(): v.strip() for k, v in ATTR.findall(a.group(1))}
        try:
            value = max(-5.0, min(5.0, float(attrs.get("eval", ""))))
        except ValueError:
            value = None
        trend = attrs.get("trend", "").lower()
        found["assessment"] = dict(eval=value, trend=trend if trend in ("better", "same", "worse") else None,
                                   why=attrs.get("why") or None)
    return found

def reply_move(reply, legal):   # <move>SAN</move>, else the old "MOVE: x" line; None if it isn't legal
    m = parse_reply(reply).get("move")
    if m:
        m = m.strip().strip("*`.").split()[0] if m.strip() else ""
        if m in legal:
            return m
    return match.parse_move(reply, legal)

def resigned(reply):   # did Claude answer <move>resign</move>?
    return (parse_reply(reply).get("move") or "").strip().strip("*`.").lower() in ("resign", "resigns")

def parse_imbalances(text):   # "king_safety me -1 them +1: reason" lines -> {dim: (me, them, reason)}
    found = {}
    for line in (text or "").splitlines():
        m = IMBALANCE_LINE.search(line)
        if m:
            found[m.group(1).lower()] = (max(-2, min(2, int(m.group(2)))), max(-2, min(2, int(m.group(3)))), m.group(4).strip())
    return found

def parse_notes(text):   # <state>commitments: a; b | watchlist: c; d</state>
    found = {"commitments": [], "watchlist": []}
    for part in re.split(r"[|\n]", text or ""):
        key, _, rest = part.partition(":")
        key = key.strip().lower()
        if key in found:
            found[key] += [x.strip() for x in rest.split(";") if x.strip() and x.strip().lower() != "none"]
    return found

class GameBoard:
    def __init__(self, i, color, retriever=None, resume=False, memory_on=None):
        self.i, self.color = i, color
        self.memory_on = match.MEMORY if memory_on is None else memory_on   # False = a control game: no entries, no examples
        self.retriever = retriever or retrieval.Retriever()
        self.state = new_state(i, color)
        self.lessons = None   # the game whose lesson log (lessons.py) gets a record per move; set by match.play_game for a real game
        if resume and os.path.exists(self.state_path()):
            with open(self.state_path(), encoding="utf-8") as f:
                self.state = yaml.safe_load(f) or self.state

    def state_path(self):
        return match.games_file(f"state_{self.i}.yaml")

    def save_state(self):
        with open(self.state_path(), "w", encoding="utf-8") as f:
            yaml.safe_dump(self.state, f, sort_keys=False, allow_unicode=True, width=110)

    # --- 1-3: what code can check ------------------------------------------------------------------------
    def opportunities(self, board, sig):   # step 1: what the opponent's last move gave me (python-chess only)
        found = [features.TAGS[t] for t in ("last_move_loosened", "defender_removed", "enemy_king_newly_exposed") if t in sig["tags"]]
        loose = [f"{chess.piece_name(board.piece_type_at(sq))} on {chess.square_name(sq)}" for sq in features.hanging(board, not self.color)]
        if loose:
            found.append("enemy pieces attacked and undefended: " + ", ".join(loose))
        return found

    def vetoed(self, board):   # step 2: candidates that leave one of my pieces attacked and undefended (or newly so)
        before = set(features.hanging(board, self.color))
        bad = []
        for move in board.legal_moves:
            after = board.copy()
            after.push(move)
            if after.is_checkmate():
                continue
            new = [sq for sq in features.hanging(after, self.color) if sq not in before and after.piece_type_at(sq) != chess.PAWN]
            if new:
                bad.append(f"{board.san(move)} (leaves {chess.square_name(new[0])})")
        return bad[:MAX_LISTED]

    def transitions(self, board):   # step 3: moves that change the phase (usually trades)
        now = phases.phase(board)
        found = []
        for move in board.legal_moves:
            if board.is_capture(move) and phases.would_change_phase(board, move):
                after = board.copy()
                after.push(move)
                found.append(f"{board.san(move)} ({now} -> {phases.phase(after)})")
        return found[:MAX_LISTED]

    # --- the prompt ----------------------------------------------------------------------------------------
    def state_block(self, board):
        s, lines = self.state, []
        plan = s.get("active_plan")
        if plan:
            age = board.fullmove_number - plan["since_move"]
            stalled = f" - STALLED ({age} moves): switch unless it is clearly progressing" if age >= PLAN_STALL else ""
            lines.append(f"active plan: {plan['id']} since move {plan['since_move']}, progress: {plan.get('progress') or '-'}{stalled}")
        else:
            lines.append("active plan: none yet - pick one")
        changed = [f"{d} {s['imbalances']['me'][d]:+d}/{s['imbalances']['them'][d]:+d}" for d in memory.IMBALANCES
                   if s["imbalances"]["me"][d] or s["imbalances"]["them"][d]]
        lines.append("imbalances me/them: " + (", ".join(changed) or "all 0"))
        if s["commitments"]:
            lines.append("my commitments: " + "; ".join(s["commitments"]))
        if s["watchlist"]:
            lines.append("watchlist (opponent's threats and ideas): " + "; ".join(s["watchlist"]))
        if s["assessments"]:
            lines.append("my own last assessments: " + " | ".join(
                f"{a['move']}. {'?' if a['eval'] is None else format(a['eval'], '+.1f')} {a['trend'] or '?'} - {a['why'] or '-'}"
                for a in s["assessments"]))
        return "\n".join(lines)

    def knowledge(self, board, sig, exclude_exact=False):
        """What memory adds to a move prompt: (retrieval result, similar examples). A control game gets neither."""
        if not self.memory_on:
            return dict(packed=[], tokens=0, top=[], from_cache=False, crowded=[]), []
        result = self.retriever.retrieve(sig)
        for line in retrieval.log_lines(result, sig):
            match.log_file(line)
        shown = examples.similar(self.retriever.memory, board, exclude_exact=exclude_exact)
        if shown:
            match.log_file("[examples] " + ", ".join(examples.label(shown)))
        return result, shown

    def prompt(self, board, sig, packed, shown=(), slot=(), ahead=""):
        """slot: the ids holding a reserved place - each gets a lesson check line (guard.request) if it is in packed.
        ahead: the lookahead section (outcomes.block), or nothing."""
        legal = [board.san(m) for m in board.legal_moves]
        start = max(0, len(board.move_stack) - 2 * RECENT_MOVES)   # the last 15 moves, numbered from the real position
        before = board.root()
        for move in board.move_stack[:start]:
            before.push(move)
        recent = before.variation_san(board.move_stack[start:])
        color = "White" if self.color == chess.WHITE else "Black"
        checks = [("opportunities from the opponent's last move", self.opportunities(board, sig)),
                  ("candidates that leave one of my pieces attacked and undefended (veto unless they win more)", self.vetoed(board)),
                  ("captures that change the phase (compare the imbalances after the trade)", self.transitions(board))]
        ph = sig["phase"]
        return (f"You are playing {color} against Stockfish at {match.opponent()}. It is strong but makes small "
                "inaccuracies; look to punish them.\n\n"
                f"Last moves: {recent or '(game start)'}\n"
                f"Board (uppercase = White, lowercase = Black):\n{board}\nFEN: {board.fen()}\n"
                f"Legal moves: {', '.join(legal)}\n\n"
                f"GAME STATE (move {board.fullmove_number}, {ph}: {sig['phase_reason']})\n{self.state_block(board)}\n"
                f"{material_line(board, self.color)}\n\n"
                "CODE CHECKS (python-chess, no engine):\n" + "\n".join(f"- {name}: {', '.join(items) or 'none'}" for name, items in checks)
                + "\n\nKNOWLEDGE for this position (apply in this order: opportunities, invariant veto, transition, plan, patterns):\n"
                + ("\n".join(memory.render(l) for l in packed) or "(none)") + "\n\n"
                + examples.block(shown) + ahead
                + PHASE_NOTES[ph] + "\n\n" + ANSWER + (RESIGN_LINE if match.may_resign(board) else "")
                + guard.request([x for x in slot if x in {l["id"] for l in packed}]))

    def look_ahead(self, board):
        """Where each legal move leads, judged by the labelled stored positions (outcomes.py): the moves to show, or None
        when the lookahead is off, in a control game, or when it has nothing to say. Never stops a move."""
        if not outcomes.ENABLED or not self.memory_on:
            return None
        try:
            found = outcomes.lookahead(board, self.color, self.retriever.leaves)
        except Exception as e:   # a hint must never cost a move
            match.log_file(f"[lookahead] failed: {type(e).__name__}: {e}")
            return None
        found["target"] = self.target_plan(board)
        if found["toward"] or found["away"]:
            match.log_file("[lookahead] " + "; ".join(f"{part}: " + ", ".join(f"{m['san']} ({m['score']}, {m['n']} near, {m['source']}, like {m['like']})" for m in found[part])
                                                    for part in ("toward", "away") if found[part]))
        return found

    def target_plan(self, board):
        """The target lines for this move (targets.py), or None. A target Claude accepted is kept in the state and checked
        against the board every move: its steps left are shown again, and it is dropped when it is reached, can no longer
        be reached, or has not come closer for targets.STALL moves. Without one, the nearest target is proposed."""
        if not targets.ENABLED:
            return None
        kept, note = targets.follow(self.state.get("target"), board, self.color)
        if note:
            match.log_file(f"[target] {note}")
        self.state["target"] = kept
        self.target_event = note
        if kept:
            steps = targets.steps(targets.kind(board, self.color), kept["kind"]) or []
            move = targets.search(board, self.color, kept["kind"])[0]
            return dict(type=kept["type"], kind=kept["kind"], record=kept["record"], steps=steps, move=move, entry=kept.get("entry"), kept=True)
        found = targets.plan(board, self.color, self.retriever.leaves)
        if found:
            match.log_file(f"[target] proposed: {found['type']} ({found['record']}); steps: {'; '.join(found['steps'])}; first move: {found['move']}")
        return found

    def accept_target(self, shown, reply):
        """Claude's <target>accept</target> under a proposed target puts it into the state (and the commitments), so it is
        carried across moves. Returns what the move row records."""
        if not shown:
            return dict(target=None, target_event=getattr(self, "target_event", "") or None)
        said = re.search(r"<target>\s*(\w+)", reply or "", re.I)
        accepted = bool(said and said.group(1).lower() == "accept")
        if accepted and not shown.get("kept"):
            self.state["target"] = dict(kind=shown["kind"], type=shown["type"], record=shown["record"], entry=shown.get("entry"),
                                        left=len(shown["steps"]), best=len(shown["steps"]), stalled=0)
            self.state["commitments"] = (self.state["commitments"] + [f"target: {shown['type']}"])[-MAX_NOTES:]
            match.log_file(f"[target] accepted: {shown['type']}")
        return dict(target=dict(type=shown["type"], steps=len(shown["steps"]), move=shown["move"], kept=bool(shown.get("kept")), accepted=accepted),
                    target_event=getattr(self, "target_event", "") or None)

    # --- one move -------------------------------------------------------------------------------------------
    def choose_move(self, board, tries=3):
        """Ask Claude for a move; returns (move or None, info for moves_<i>.jsonl)."""
        sig = features.signature(board, self.color)
        self.note_phase(board, sig)
        result, shown = self.knowledge(board, sig)
        ahead = self.look_ahead(board)
        target = (ahead or {}).get("target")
        prompt = self.prompt(board, sig, result["packed"], shown, result.get("slot") or (), outcomes.block(ahead, targets.block(target)))
        if target and not target.get("kept"):
            prompt += "\n<target>accept, to keep the target above as your plan across the next moves; or decline</target>"
        prompt_tokens = memory.estimate_tokens(prompt)
        legal = [board.san(m) for m in board.legal_moves]
        spent = dict(seconds=0.0, tokens_in=0, tokens_out=0, cost=0.0)
        for attempt in range(1, tries + 1):
            match.log(f"\n--- Move {board.fullmove_number}, attempt {attempt} ({sig['phase']}, effort {match.move_effort(EFFORT[sig['phase']])}, "
                      f"prompt ~{prompt_tokens} tokens) ---")
            reply = match.ask_move(prompt, effort=EFFORT[sig["phase"]])
            spent = {k: spent[k] + match.last_call.get(k, 0) for k in spent}
            match.log(reply)
            if match.may_resign(board) and resigned(reply):   # nothing else looks at a resignation: the game ends (match.play_game)
                parsed = parse_reply(reply)
                a = parsed.get("assessment") or {}
                match.log_file(f"[resign] {parsed.get('reason') or '(no reason given)'}")
                return match.RESIGN, dict(phase=sig["phase"], effort=match.move_effort(EFFORT[sig["phase"]]), attempts=attempt, prompt_tokens=prompt_tokens,
                                          resigned=True, self_eval=a.get("eval"), trend=a.get("trend"), why=a.get("why"),
                                          reason=parsed.get("reason") or None, memory=self.memory_on, **spent)
            san = reply_move(reply, legal)
            if san:
                settled = None
                if twice.live(sig["phase"]):   # the same question once more; two different moves are settled before anything else looks at the move
                    try:
                        settled = twice.settle(board, prompt, reply, san, legal, EFFORT[sig["phase"]], reply_move)
                    except Exception as e:   # the second question must never cost a move
                        match.log_file(f"[twice] failed: {type(e).__name__}: {e}")
                    if settled:
                        spent = {k: spent[k] + settled["spent"].get(k, 0) for k in spent}
                        san, reply = settled["final"], settled["reply"]
                parsed = parse_reply(reply)
                self.update(board, parsed)
                ids = {l["id"] for l in result["packed"]}
                cited = [x for x in dict.fromkeys(IDS.findall(parsed.get("cited", "") + " " + parsed.get("patterns", ""))) if x in ids]
                a = parsed.get("assessment") or {}
                plan = self.state.get("active_plan")
                checked = None
                lesson = guard.checks(board, reply, result.get("slot"), san, code=result.get("trigger_code"))   # one outcome per reserved entry; never blocks the move
                bad = guard.refuted(self.retriever.memory, board) if self.memory_on else {}
                vetoed = guard.veto(board, san, bad)   # a move already refuted here or in a similar position goes back once
                if vetoed["fired"]:
                    spent = {k: spent[k] + match.last_call.get(k, 0) for k in spent}
                    san = vetoed["final"]
                if match.SAFETY_CHECK:   # the opponent's forcing replies to the chosen move; Claude keeps or changes it
                    checked = safety.check(board, san, effort="low", avoid=tuple(bad))
                    spent = {k: spent[k] + (match.last_call.get(k, 0) if checked["asked"] else 0) for k in spent}
                    san = checked["final"]
                proved = None
                if proof.live(sig["phase"]):   # the move must hold against every reply: Claude is asked only about a threat code has proven
                    try:
                        proved = proof.check(board, san, reply)
                    except Exception as e:   # the check must never cost a move
                        match.log_file(f"[proof] failed: {type(e).__name__}: {e}")
                    if proved and proved["fired"]:
                        spent = {k: spent[k] + match.last_call.get(k, 0) for k in spent}
                        san = proved["final"]
                info = dict(phase=sig["phase"], effort=match.move_effort(EFFORT[sig["phase"]]), attempts=attempt, prompt_tokens=prompt_tokens,
                            retrieved=[l["id"] for l in result["packed"]], cited=cited, self_eval=a.get("eval"),
                            trend=a.get("trend"), why=a.get("why"), reason=parsed.get("reason") or None, plan=plan["id"] if plan else None,
                            crowded=result.get("crowded") or [], missed_matches=result.get("missed_matches") or [],
                            slot=result.get("slot") or [], slot_source=result.get("slot_source") or {}, slot_lesson=result.get("slot_lesson") or [], core_added=result.get("core_added") or [], trigger_code=result.get("trigger_code") or {},
                            neighbours=[f"{n['id']}@g{n['game']}m{n['move']}:{n['score']}" for n in result.get("neighbours") or []], evicted=result.get("evicted") or [],
                            examples=examples.label(shown),
                            example_moves=[dict(played=x["played"], right=x["right"]) for x in shown],
                            lesson_checks=lesson, **guard.veto_fields(vetoed), **outcomes.fields(ahead, san), **self.accept_target(target, reply), memory=self.memory_on, **spent)
                if settled:
                    info.update(twice.fields(settled))
                if proved:
                    info.update(proof.fields(proved))
                elif proof.SHADOW and not proof.live(sig["phase"]):   # logged only: nothing above this line depends on it
                    try:
                        info.update(proof.shadow(board, san, reply))
                        if info.get("proof_shadow_fired"):
                            match.log_file(f"[proof shadow] {san}: {info['proof_shadow_threat']} (not shown to Claude)")
                    except Exception as e:   # the shadow check must never cost a move
                        match.log_file(f"[proof shadow] failed: {type(e).__name__}: {e}")
                if checked:
                    info.update(first_move=checked["first"], safety_changed=checked["changed"], safety_forcing=checked["forcing"],
                                safety_asked=checked["asked"], safety_danger=checked["danger"])
                match.log_file(f"[reason] {info['reason'] or '(none given)'}")
                if self.lessons is not None:
                    try:
                        import lessons
                        lessons.record(self.lessons, board, san, sig, result, info, self.retriever.leaves if self.memory_on else ())
                    except Exception as e:   # the log must never cost a move
                        match.log_file(f"[lessons] failed: {type(e).__name__}: {e}")
                self.save_state()
                return board.parse_san(san), info
            if reply == match.TIMED_OUT:
                prompt += "\n\nYour previous answer took too long. Think briefly and answer quickly."
            else:
                prompt += "\n\nYour answer had no legal move in <move></move>. Pick one from the legal moves list."
        return None, dict(phase=sig["phase"], attempts=tries, **spent)

    def note_phase(self, board, sig):   # log every phase change with its cause
        if sig["phase"] != self.state["phase"]:
            change = dict(move=board.fullmove_number, **{"from": self.state["phase"]}, to=sig["phase"], reason=sig["phase_reason"])
            self.state["phase_history"].append(change)
            match.log_file(f"[phase] move {board.fullmove_number}: {change['from']} -> {change['to']} ({change['reason']})")
            self.state["phase"] = sig["phase"]

    def update(self, board, parsed):   # fold Claude's reply into the state; missing fields keep the previous state
        s = self.state
        s["move"] = board.fullmove_number
        for dim, (me, them, _) in parse_imbalances(parsed.get("imbalances")).items():
            s["imbalances"]["me"][dim], s["imbalances"]["them"][dim] = me, them
        plan_text = (parsed.get("plan") or "").strip()
        first = re.match(r"[a-zA-Z]+", plan_text)   # "keep, ..." / "switch P05 ..." / "abandon - ..."
        word = first.group(0).lower() if first else ""
        if word == "switch":
            new = IDS.search(plan_text)
            if new:
                s["active_plan"] = dict(id=new.group(1), since_move=board.fullmove_number, progress=plan_text)
        elif word == "abandon":
            s["active_plan"] = None
        elif word == "keep" and s.get("active_plan"):
            s["active_plan"]["progress"] = plan_text
        notes = parse_notes(parsed.get("state"))
        for key in ("commitments", "watchlist"):
            if notes[key]:
                s[key] = (s[key] + notes[key])[-MAX_NOTES:]
        a = parsed.get("assessment")
        if a:
            s["assessments"] = (s["assessments"] + [dict(move=board.fullmove_number, **a)])[-5:]

def material_line(board, me):
    """The material count by code (pawn 1, knight and bishop 3, rook 5, queen 9), so it is not counted by hand."""
    total = {c: features.material_value(board, c) for c in (chess.WHITE, chess.BLACK)}
    diff = total[me] - total[not me]
    queens = [name for c, name in ((chess.WHITE, "White"), (chess.BLACK, "Black")) if board.pieces(chess.QUEEN, c)]
    return (f"material by code (pawn = 1): White {total[chess.WHITE]}, Black {total[chess.BLACK]} - you are "
            f"{'level' if diff == 0 else format(diff, '+d')}" + (f"; only {queens[0]} has a queen" if len(queens) == 1 else ""))

PHASE_NOTES = {
    "opening": "OPENING: develop, fight for the centre, castle; no early material grabs; do not move a piece twice without a reason.",
    "middlegame": "MIDDLEGAME: follow or switch the plan; check every enemy forcing move; trade only when the imbalances favour you.",
    "endgame": "ENDGAME: activate the king; create, push or stop passed pawns; count tempi; rooks behind passed pawns.",
}

RESIGN_LINE = ("\nYou may resign instead of moving: answer <move>resign</move> if you believe the position is lost, with no "
               "realistic draw or perpetual check. The decision is yours; say why in <reason>.")

ANSWER = """Answer in this format. Only <move> is required.
<scan>opportunities from the opponent's last move, or none</scan>
<veto>candidates rejected by invariants, or none</veto>
<imbalances>only the dimensions that changed, one per line: king_safety me +1 them -1: reason</imbalances>
<plan>keep | switch <plan id> | abandon, with a reason</plan>
<patterns>ids used, and how (exploit or defend)</patterns>
<candidates>2-3 moves, each with the opponent's best reply</candidates>
<state>commitments: ...; ... | watchlist: ...; ...</state>
<assessment eval="+0.5" trend="better|same|worse" why="reason"/> (eval: in pawns, from your own side; + means you are better)
<cited>ids of the knowledge entries you used</cited>
<reason>why this move: what it does, what you rejected and why, and what position or ending it heads for</reason>
<move>SAN from the legal moves list</move>"""
