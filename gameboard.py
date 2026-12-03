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
TAG = re.compile(r"<(scan|veto|imbalances|plan|patterns|candidates|state|cited|reason|move|premoves|next|sure)>(.*?)</\1>", re.S | re.I)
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

def offered_draw(reply):   # did Claude answer <move>draw</move>?
    return (parse_reply(reply).get("move") or "").strip().strip("*`.").lower() == "draw"

def listed_premoves(text, board, san):
    """The premoves of a reply, read against the position after `san`: ([{reply, move, reply_uci, move_uci}], [what was listed but is not
    a legal reply with a legal answer]). The first MAX_PREMOVES pairs count; a reply listed twice keeps its first answer."""
    after, good, bad = board.copy(), [], []
    after.push_san(san)
    for item in [x.strip() for x in re.split(r"[;\n]", text or "") if x.strip()][:match.MAX_PREMOVES]:
        parts = [re.sub(r"^\d+\.*\s*", "", p.strip().strip("*`")).rstrip(".,") for p in item.split(":")]
        try:
            reply = after.parse_san(parts[0])
            then = after.copy()
            then.push(reply)
            answer = then.parse_san(parts[1])
            if any(p["reply_uci"] == reply.uci() for p in good) or len(parts) != 2:
                raise ValueError(item)
            good.append(dict(reply=after.san(reply), move=then.san(answer), reply_uci=reply.uci(), move_uci=answer.uci()))
        except (ValueError, IndexError):
            bad.append(item)
    return good, bad

def chosen_call(reply):   # the {effort, model} of a reply's <next> tag (a part it leaves out is the default's), or None: no tag or nothing valid in it
    text = (parse_reply(reply).get("next") or "").lower()
    effort, model = re.search(r"effort\s*[=:]\s*([a-z]+)", text), re.search(r"model\s*[=:]\s*([a-z]+)", text)
    effort = effort.group(1) if effort and effort.group(1) in match.CHOICE_EFFORTS else None
    model = model.group(1) if model and model.group(1) in match.CHOICE_MODELS else None
    return dict(effort=effort or match.CHOICE_DEFAULT["effort"], model=model or match.CHOICE_DEFAULT["model"]) if effort or model else None

def asked_escalation(reply):   # did Claude answer <move>escalate</move>?
    return (parse_reply(reply).get("move") or "").strip().strip("*`.").lower() == "escalate"

def choice_lines(call, escalated=False):   # the choice of the next move's call, what this call is, and the way up from it
    name = lambda c: f"effort {c['effort']} with {c['model'].capitalize()}"
    text = ("\n<next>effort=low|medium|high|max; model=opus|sonnet</next> (optional, after <move>): choose the effort and model for your next move: "
            "use more when the position is sharp or decisive, less when it is quiet or forced. "
            f"Opus ({match.CHOICE_MODELS['opus']}) is stronger; Sonnet ({match.CHOICE_MODELS['sonnet']}) is cheaper. "
            f"Without it your next move is asked at {name(match.CHOICE_DEFAULT)}."
            f"\nThis move is being decided at {name(call)}.")
    if escalated:
        return text + " You asked for that by escalating; answer with a move."
    if call != match.CHOICE_TOP:
        text += (" If the position needs more than that, answer <move>escalate</move>: the same position is then asked once more at the "
                 f"effort and model you name in <next>, or at {name(match.CHOICE_TOP)} if you name none.")
    return text

SURE_LINE = ("\n<sure>yes|no</sure> (after <move>): are you sure of this move? Answer no if the position is unclear to you or you cannot "
             "rule out that the move is a mistake; the position is then looked at once more with more thinking.")

def first_opinion(san, reason):   # what the second look is told about the first
    return (f"\n\nA first opinion on this position, from a quicker look: {san}. Its reason: {reason or '(none given)'}\n"
            "Treat it as an opinion to check, not as a decision; decide the move yourself.")

def is_sure(reply):   # <sure>yes</sure>; anything else, or no tag, is not sure
    return (parse_reply(reply).get("sure") or "").strip().strip("*`.").lower() == "yes"

def critical(board, san, me):
    """Why this middlegame move deserves a second look, by code (python-chess and the move-proof search, no engine): 'capture' = it
    changes the material count (a capture or a promotion); 'en_prise' = the piece it moves can be taken on its new square for free or
    by something worth less; 'proof' = the move-proof search finds a forcing reply against it that another move avoids; else None."""
    move = board.parse_san(san)
    if board.is_capture(move) or move.promotion:
        return "capture"
    after = board.copy()
    after.push(move)
    piece, attackers = after.piece_at(move.to_square), after.attackers(not me, move.to_square)
    if piece and attackers and (not after.attackers(me, move.to_square)
                                or min(features.VALUES[after.piece_type_at(sq)] for sq in attackers) < features.VALUES[piece.piece_type]):
        return "en_prise"
    try:
        if proof.shadow(board, san)["proof_shadow_fired"]:
            return "proof"
    except Exception as e:
        match.log_file(f"[consult] proof search failed: {type(e).__name__}: {e}")
    return None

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
                + PHASE_NOTES[ph] + "\n\n" + ANSWER + (PREMOVE_LINE if match.premoves_on(board) else "") + (RESIGN_LINE if match.may_resign(board) else "") + (DRAW_LINE if self.draw_open(board) else "")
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

    def premove(self, board):
        """The answer Claude listed for the reply just played, as (move, info for moves_<i>.jsonl) - played without a call - or None:
        nothing listed for it, or the answer must be asked for after all (not legal, a draw claim in reach, the move proof
        or the veto would send it back). A premoved move lists nothing itself, so the next move is always asked."""
        listed, self.state["premoves"] = self.state.get("premoves"), None
        if not listed or not match.premoves_on(board) or match.SAFETY_CHECK or listed["ply"] + 1 != len(board.move_stack):
            return None
        pair = next((p for p in listed["pairs"] if p["reply_uci"] == board.peek().uci()), None)   # compared as moves, not as text
        if not pair:
            return None
        move, why = chess.Move.from_uci(pair["move_uci"]), None
        sig = features.signature(board, self.color)
        if match.consult_on and match.material_uneven(board, self.color) == "material":
            why = "material is uneven: this move is asked"
        elif move not in board.legal_moves:
            why = "not legal here"
        else:
            san, after = board.san(move), board.copy()
            after.push(move)
            try:
                if board.can_claim_draw() or after.can_claim_draw() or after.is_game_over():
                    why = "a draw claim or the end of the game is in reach: Claude decides"
                elif proof.live(sig["phase"]) and proof.shadow(board, san)["proof_shadow_fired"]:
                    why = "the move proof would send it back"
                elif self.memory_on and san in guard.refuted(self.retriever.memory, board):
                    why = "the veto would send it back"
            except Exception as e:   # a check that cannot be made: ask
                why = f"check failed ({type(e).__name__}: {e})"
        if why:
            match.log_file(f"[premove] {pair['reply']} -> {pair['move']} (from move {listed['move']}) not played: {why}")
            self.state["premove_skipped"] = dict(move=board.fullmove_number, reply=pair["reply"], san=pair["move"], why=why)
            return None
        match.move_phase = sig["phase"]
        self.note_phase(board, sig)
        match.log(f"\n--- Move {board.fullmove_number}: premove, no call ---")
        match.log_file(f"[premove] {pair['reply']} -> {san} (from move {listed['move']})")
        self.state["premove_played"] = dict(ply=len(board.move_stack) + 1, move=board.fullmove_number, reply=pair["reply"], san=san)
        self.save_state()
        plan = self.state.get("active_plan")
        return move, dict(phase=sig["phase"], effort=None, attempts=0, prompt_tokens=0, retrieved=[], cited=[], self_eval=None, trend=None, why=None,
                          reason=f"premove: listed at move {listed['move']} as the answer to {pair['reply']}", plan=plan["id"] if plan else None,
                          premove=True, premove_from_ply=listed["ply"], premove_from_move=listed["move"], premove_reply=pair["reply"],
                          memory=self.memory_on, seconds=0.0, tokens_in=0, tokens_out=0, cost=0.0)

    def next_call(self, board):   # the {effort, model} Claude chose for this move at its last asked move, else the default
        chosen = self.state.get("next_call")
        if chosen and chosen["ply"] + 2 == len(board.move_stack) + 1:
            return dict(effort=chosen["effort"], model=chosen["model"])
        return dict(match.CHOICE_DEFAULT)

    def consult_reason(self, board, sig, san, reply):
        """Why the medium answer `san` gets a second look at the top call, or None: 'not_sure' = it does not say <sure>yes</sure>;
        'middlegame_critical' = a middlegame move that critical() names, while fewer than one in CONSULT_SHARE middlegame moves
        have been consulted for that (self.consult_what = what it named; self.consult_skipped = named, but over that share)."""
        self.consult_what = self.consult_skipped = None
        if not is_sure(reply):
            return "not_sure"
        if sig["phase"] != "middlegame":
            return None
        count = self.state.setdefault("consult", dict(middlegame=0, critical=0))
        count["middlegame"] += 1
        what = critical(board, san, self.color)
        if not what:
            return None
        if count["critical"] >= (count["middlegame"] + match.CONSULT_SHARE - 1) // match.CONSULT_SHARE:   # one in CONSULT_SHARE, rounded up
            self.consult_skipped = what
            return None
        count["critical"] += 1
        self.consult_what = what
        return "middlegame_critical"

    def draw_open(self, board):   # may Claude offer a draw at this move? (the named game, from the named move, one offer in DRAW_EVERY moves)
        last = self.state.get("draw_offered")
        return (match.draw_from is not None and board.fullmove_number >= match.draw_from
                and (last is None or board.fullmove_number - last >= match.DRAW_EVERY))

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
        played = self.state.get("premove_played")
        if played and played["ply"] + 2 == len(board.move_stack) + 1:   # my last move was a premove: say so
            prompt += f"\n\nYour premove {played['san']} was played against {played['reply']} without asking you."
        may_draw = self.draw_open(board)
        if self.state.get("draw_offered") == board.fullmove_number:   # the offer made in this position was declined (match.play_game asks again)
            prompt += DRAW_DECLINED
        call, escalated, calls, base = None, None, [], prompt
        if match.choice_on:   # this call is the one Claude chose (match.call_allowance); the same prompt, plus the lines about the choice
            call = self.next_call(board)
            match.move_big = match.call_allowance(call)
            prompt = base + choice_lines(call)
        consulted = uneven = None
        self.consult_what = self.consult_skipped = None
        if match.consult_on:   # medium first; the top call instead when material is uneven, or after it when the answer or the position asks for it
            uneven = match.material_uneven(board, self.color)
            call = dict(match.CHOICE_TOP) if uneven == "material" else dict(match.CONSULT_BASE)
            match.move_big = match.call_allowance(call)
            prompt = base + ("" if uneven == "material" else SURE_LINE)
        prompt_tokens = memory.estimate_tokens(prompt)
        legal = [board.san(m) for m in board.legal_moves]
        spent = dict(seconds=0.0, tokens_in=0, tokens_out=0, cost=0.0)
        for attempt in range(1, tries + 1 + bool(call)):   # an escalation is one more question, not a failed attempt
            match.log(f"\n--- Move {board.fullmove_number}, attempt {attempt} ({sig['phase']}, effort {match.move_effort(EFFORT[sig['phase']])}"
                      + (f", {call['model']}" if call else "") + ", "
                      f"prompt ~{prompt_tokens} tokens) ---")
            reply = match.ask_move(prompt, effort=EFFORT[sig["phase"]])
            spent = {k: spent[k] + match.last_call.get(k, 0) for k in spent}
            match.log(reply)
            if call:
                calls.append(dict(call, **{k: match.last_call.get(k, 0) for k in ("seconds", "tokens_out", "cost")}))
                if match.choice_on and not escalated and call != match.CHOICE_TOP and asked_escalation(reply):   # the same position, once, at what Claude names
                    to = chosen_call(reply)
                    to = dict(match.CHOICE_TOP) if not to or to == call else to
                    escalated, call = {"from": call, "to": to}, to
                    match.move_big = match.call_allowance(call)
                    prompt = base + choice_lines(call, escalated=True)
                    match.log_file(f"[escalate] move {board.fullmove_number}: {escalated['from']['effort']}/{escalated['from']['model']} -> {to['effort']}/{to['model']}")
                    continue
            if match.consult_on and not consulted and call != match.CHOICE_TOP:   # the medium answer: does it stand, or does the top call look again?
                first = "resign" if match.may_resign(board) and resigned(reply) else "draw" if may_draw and offered_draw(reply) else reply_move(reply, legal)
                why = "resign_or_draw" if first in ("resign", "draw") else self.consult_reason(board, sig, first, reply) if first else None
                if why:
                    consulted = dict(why=why, what=self.consult_what, first=first, first_reason=parse_reply(reply).get("reason") or None)
                    call = dict(match.CHOICE_TOP)
                    match.move_big = match.call_allowance(call)
                    prompt = base + first_opinion(first, consulted["first_reason"])
                    match.log_file(f"[consult] move {board.fullmove_number}: {why}" + (f" ({self.consult_what})" if self.consult_what else "") + f"; first opinion {first}")
                    continue
            if match.may_resign(board) and resigned(reply):   # nothing else looks at a resignation: the game ends (match.play_game)
                parsed = parse_reply(reply)
                a = parsed.get("assessment") or {}
                match.log_file(f"[resign] {parsed.get('reason') or '(no reason given)'}")
                return match.RESIGN, dict(phase=sig["phase"], effort=match.move_effort(EFFORT[sig["phase"]]), attempts=attempt, prompt_tokens=prompt_tokens,
                                          resigned=True, self_eval=a.get("eval"), trend=a.get("trend"), why=a.get("why"),
                                          reason=parsed.get("reason") or None, memory=self.memory_on, **spent)
            if may_draw and offered_draw(reply):   # nothing else looks at an offer: the opponent answers it (match.play_game)
                parsed = parse_reply(reply)
                a = parsed.get("assessment") or {}
                self.state["draw_offered"] = board.fullmove_number
                self.save_state()
                return match.DRAW, dict(phase=sig["phase"], effort=match.move_effort(EFFORT[sig["phase"]]), attempts=attempt, prompt_tokens=prompt_tokens,
                                        draw_offered=True, self_eval=a.get("eval"), trend=a.get("trend"), why=a.get("why"),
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
                if match.consult_on:   # how this move was decided: at medium, at the top call by rule, or by the top call after a first opinion
                    info.update(model=call["model"], calls=calls, consult="forced_material" if uneven == "material" else consulted["why"] if consulted else None)
                    if consulted:
                        info.update(consult_what=consulted["what"], consult_first=consulted["first"], consult_first_reason=consulted["first_reason"],
                                    consult_move=reply_move(reply, legal), consult_agreed=consulted["first"] == reply_move(reply, legal))
                    if uneven == "recapture":
                        info["consult_not_forced"] = uneven
                    if self.consult_skipped:
                        info["consult_skipped"] = self.consult_skipped
                if call and match.choice_on:   # the call this move was decided with, and Claude's choice for its next move
                    chosen = chosen_call(reply)
                    info.update(model=call["model"], next_call=chosen, escalated=escalated, calls=calls)
                    self.state["next_call"] = dict(ply=len(board.move_stack) + 1, **chosen) if chosen else None
                    match.log_file(f"[next call] {chosen['effort']}/{chosen['model']}" if chosen else "[next call] none chosen: default")
                if match.premoves_on(board):   # what Claude listed for the opponent's replies to this move, used or not (state: for the next move)
                    good, bad = listed_premoves(parsed.get("premoves"), board, san) if reply_move(reply, legal) == san else ([], ["(the move was changed)"])
                    info.update(premoves=[dict(reply=p["reply"], move=p["move"]) for p in good], premoves_not_valid=bad)
                    self.state["premoves"] = dict(ply=len(board.move_stack) + 1, move=board.fullmove_number, pairs=good) if good else None
                    if good or bad:
                        match.log_file("[premoves listed] " + ("; ".join(f"{p['reply']}: {p['move']}" for p in good) or "none valid")
                                       + (f" | not valid: {'; '.join(bad)}" if bad else ""))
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

DRAW_LINE = ("\nYou may offer a draw instead of moving: answer <move>draw</move> if you believe the position is a draw with correct "
             "play. Say why in <reason>. If the offer is declined you will be asked for a move in the same position.")
DRAW_DECLINED = "\n\nYour draw offer was declined; play a move."

PREMOVE_LINE = ("\n<premoves>OPP_REPLY: MY_MOVE; OPP_REPLY: MY_MOVE</premoves> (optional, after <move>; SAN, at most 3 pairs): if you have "
                "already decided your answer to specific opponent replies, list them here; that answer will be played without "
                "asking you again. List only answers you are sure of.")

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
