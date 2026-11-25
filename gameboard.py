"""GameBoard: the decision maker. Owns the per-game state (games/state_<i>.yaml) and applies the knowledge in a fixed
order on every move: opportunity scan, invariant veto, transition check, plan direction, patterns, tie-break.
Code computes what it can with python-chess (never the engine); Claude does the rest from the prompt."""
import os, re
import chess
import yaml
import features, match, memory, phase as phases, retrieval

EFFORT = {"opening": "low", "middlegame": "medium", "endgame": "high"}
REPLY_TOKENS = {"opening": 250, "middlegame": 600, "endgame": 600}   # what the reply should stay under
PROMPT_TOKENS = 4000          # the move prompt stays under this (4 characters per token)
RECENT_MOVES = 15             # moves of history shown
PLAN_STALL = 6                # a plan active this many moves with no switch is flagged as stalled
MAX_LISTED = 8                # most moves listed per code check
MAX_NOTES = 5                 # commitments and watchlist entries kept
TAG = re.compile(r"<(scan|veto|imbalances|plan|patterns|candidates|state|cited|move)>(.*?)</\1>", re.S | re.I)
ASSESSMENT = re.compile(r"<assessment\b([^>]*)/?>", re.I)
ATTR = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
IMBALANCE_LINE = re.compile(r"(" + "|".join(memory.IMBALANCES) + r")\D*?([+-]?\d)\D+?([+-]?\d)\s*[:,-]?\s*(.*)", re.I)
IDS = re.compile(r"\b([A-Z]{1,2}\d{2,3})\b")

def new_state(i, color):
    return dict(game=i, color="white" if color == chess.WHITE else "black", move=0, phase="opening",
                imbalances=dict(me={d: 0 for d in memory.IMBALANCES}, them={d: 0 for d in memory.IMBALANCES}),
                active_plan=None, commitments=[], watchlist=[], assessments=[], phase_history=[])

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
    def __init__(self, i, color, retriever=None, resume=False):
        self.i, self.color = i, color
        self.retriever = retriever or retrieval.Retriever()
        self.state = new_state(i, color)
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

    def prompt(self, board, sig, packed):
        legal = [board.san(m) for m in board.legal_moves]
        sans = features.san_moves(board)
        start = max(0, len(sans) - 2 * RECENT_MOVES)
        recent = chess.Board().variation_san(board.move_stack) if start == 0 else \
            " ".join(f"{(k + 2) // 2}.{'' if k % 2 == 0 else '..'} {s}" for k, s in enumerate(sans) if k >= start)
        color = "White" if self.color == chess.WHITE else "Black"
        checks = [("opportunities from the opponent's last move", self.opportunities(board, sig)),
                  ("candidates that leave one of my pieces attacked and undefended (veto unless they win more)", self.vetoed(board)),
                  ("captures that change the phase (compare the imbalances after the trade)", self.transitions(board))]
        ph = sig["phase"]
        return (f"You are playing {color} against Stockfish at skill {match.STOCKFISH_SKILL}. It is strong but makes small "
                "inaccuracies; look to punish them.\n\n"
                f"Last moves: {recent or '(game start)'}\n"
                f"Board (uppercase = White, lowercase = Black):\n{board}\nFEN: {board.fen()}\n"
                f"Legal moves: {', '.join(legal)}\n\n"
                f"GAME STATE (move {board.fullmove_number}, {ph}: {sig['phase_reason']})\n{self.state_block(board)}\n\n"
                "CODE CHECKS (python-chess, no engine):\n" + "\n".join(f"- {name}: {', '.join(items) or 'none'}" for name, items in checks)
                + "\n\nKNOWLEDGE for this position (apply in this order: opportunities, invariant veto, transition, plan, patterns):\n"
                + ("\n".join(memory.render(l) for l in packed) or "(none)") + "\n\n"
                + PHASE_NOTES[ph] + "\n\n" + ANSWER.format(limit=REPLY_TOKENS[ph]))

    # --- one move -------------------------------------------------------------------------------------------
    def choose_move(self, board, tries=3):
        """Ask Claude for a move; returns (move or None, info for moves_<i>.jsonl)."""
        sig = features.signature(board, self.color)
        self.note_phase(board, sig)
        result = self.retriever.retrieve(sig)
        for line in retrieval.log_lines(result, sig):
            match.log_file(line)
        prompt = self.prompt(board, sig, result["packed"])
        prompt_tokens = memory.estimate_tokens(prompt)
        legal = [board.san(m) for m in board.legal_moves]
        spent = dict(seconds=0.0, tokens_in=0, tokens_out=0, cost=0.0)
        for attempt in range(1, tries + 1):
            match.log(f"\n--- Move {board.fullmove_number}, attempt {attempt} ({sig['phase']}, effort {EFFORT[sig['phase']]}, "
                      f"prompt ~{prompt_tokens} tokens) ---")
            reply = match.ask_claude(prompt, effort=EFFORT[sig["phase"]])
            spent = {k: spent[k] + match.last_call.get(k, 0) for k in spent}
            match.log(reply)
            san = reply_move(reply, legal)
            if san:
                parsed = parse_reply(reply)
                self.update(board, parsed)
                shown = {l["id"] for l in result["packed"]}
                cited = [x for x in dict.fromkeys(IDS.findall(parsed.get("cited", "") + " " + parsed.get("patterns", ""))) if x in shown]
                a = parsed.get("assessment") or {}
                plan = self.state.get("active_plan")
                info = dict(phase=sig["phase"], effort=EFFORT[sig["phase"]], attempts=attempt, prompt_tokens=prompt_tokens,
                            retrieved=[l["id"] for l in result["packed"]], cited=cited, self_eval=a.get("eval"),
                            trend=a.get("trend"), why=a.get("why"), plan=plan["id"] if plan else None, **spent)
                if spent["tokens_out"] > REPLY_TOKENS[sig["phase"]]:
                    match.log_file(f"[budget] reply used {spent['tokens_out']} output tokens (aim: {REPLY_TOKENS[sig['phase']]})")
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

PHASE_NOTES = {
    "opening": "OPENING: develop, fight for the centre, castle; no early material grabs; do not move a piece twice without a reason.",
    "middlegame": "MIDDLEGAME: follow or switch the plan; check every enemy forcing move; trade only when the imbalances favour you.",
    "endgame": "ENDGAME: activate the king; create, push or stop passed pawns; count tempi; rooks behind passed pawns.",
}

ANSWER = """Answer in this format, short (stay under {limit} tokens). Only <move> is required.
<scan>opportunities from the opponent's last move, or none</scan>
<veto>candidates rejected by invariants, or none</veto>
<imbalances>only the dimensions that changed, one per line: king_safety me +1 them -1: reason</imbalances>
<plan>keep | switch <plan id> | abandon, with a reason</plan>
<patterns>ids used, and how (exploit or defend)</patterns>
<candidates>2-3 moves, each with the opponent's best reply</candidates>
<state>commitments: ...; ... | watchlist: ...; ...</state>
<assessment eval="+0.5" trend="better|same|worse" why="one short reason"/>
<cited>ids of the knowledge entries you used</cited>
<move>SAN from the legal moves list</move>"""
