import chess, chess.engine, chess.pgn, subprocess, shutil, re, datetime, os, json, sys, time

# Stockfish: the STOCKFISH environment variable, else "stockfish" on the PATH, else this Windows path
STOCKFISH = (os.environ.get("STOCKFISH") or shutil.which("stockfish")
             or r"E:\apps\stockfish-windows-x86-64-avx2\stockfish\stockfish-windows-x86-64-avx2.exe")
STOCKFISH_SKILL = 10                        # 0 (weakest) .. 20 (strongest)
STOCKFISH_ELO = None                        # the rating ladder: Stockfish plays at this UCI_Elo (UCI_LimitStrength); None = the Skill Level above
ELO_MIN, ELO_MAX = 1320, 3190               # what Stockfish's UCI_Elo accepts
STOCKFISH_MOVE_TIME = 1.0                   # seconds per Stockfish move. UCI_Elo is calibrated at about 60s+0.6s a game, so at 0.1 s
                                            # every level would play below its label
CLAUDE_COLOR = chess.WHITE                  # chess.WHITE or chess.BLACK
CLAUDE = shutil.which("claude")             # path to the Claude Code CLI
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")   # or sonnet / opus / haiku, or another full id
CLAUDE_EFFORT = "medium"                    # how hard Claude thinks: low / medium / high / xhigh / max (higher = slower)
CLAUDE_TIMEOUT = 300                        # seconds per answer; slower = attempt fails and Claude is asked again
TIMED_OUT = "(no answer - timed out)"       # what ask_claude returns when Claude Code took too long
GAMES_DIR = "games"                         # game_<i>.log (moves), game_<i>.pgn and claude_<i>.log (thinking) go here
PROTOCOL = os.environ.get("PROTOCOL", "full")   # "full": GameBoard + knowledge (gameboard.py); "basic": the plain prompt below
MEMORY = True                               # False = a control game: no retrieved entries and no examples in any prompt
SAFETY_CHECK = True                         # after choosing a move Claude is shown the opponent's forcing replies (safety.py)
PHASE = 3                                   # the experiment phase new games are played in (see PHASES)
PHASES = {1: "phase 1", 2: "phase 2: safety check",
          3: "phase 3: guarded safety check, matched-entry slot, reworded examples",
          "ladder": "ladder (phase 3 code)"}   # the rating ladder is its own phase: its metrics never mix with the skill-10 phases

def phase():   # the phase a game played now belongs to
    return "ladder" if STOCKFISH_ELO else PHASE
claude_log = None                           # Claude's thinking for the current game (opened in play_game)
models_used = set()                         # exact model ids Claude Code reported in this game
last_call = {}                              # seconds / tokens / cost of the latest ask_claude call
BIG_GAMES = (51, 52, 53)                       # series games whose move decisions get the larger allowance below (series.run_game)
BIG_EFFORT = {}                             # game: effort - a big game played at this effort instead of MOVE_BIG's (none now: game 52 is replayed at max)
MOVE_BIG = dict(effort="max", max_output=128_000, timeout=None)   # effort max; the output cap (thinking included) at the model's
                                            # ceiling - a ceiling, never mentioned in a prompt; timeout: seconds before an answer is
                                            # given up, None = never (user, game 52 from move 48 on: "no timeouts anymore"; it was 1800)
NO_TIMEOUT = "no timeout"                   # ask_claude(timeout=NO_TIMEOUT): wait for the answer however long it takes
RESIGN_FROM = {52: 61, 53: 1, **{g: 1 for g in range(54, 59)}}               # game: the first move at which Claude may resign (53: from the start; user, game 52: "if claude knows it's losing resign the game")
RESIGN = "resign"                           # <move>resign</move>: what choose_move returns in place of a move when Claude resigns
resign_from = None                          # RESIGN_FROM's move number while that game is being PLAYED, else None
DRAW_FROM = {53: 64, **{g: 1 for g in range(54, 59)}}                              # game: the first move at which Claude may offer a draw (user, game 53: "add a draw option too, if Claude thinks the game is draw")
DRAW = "draw"                               # <move>draw</move>: what choose_move returns in place of a move when Claude offers a draw
DRAW_EVERY = 5                              # at most one offer in this many moves
DRAW_ACCEPT_CP = 30                         # the opponent accepts when its own search puts its side at this many centipawns or less
draw_from = None                            # DRAW_FROM's move number while that game is being PLAYED, else None
RULE_DRAWS = (53, 54, 55, 56, 57, 58)                         # games that end by themselves on threefold repetition or the 50-move rule (user, game 53: standard rules)
rule_draws = False                          # True while a game of RULE_DRAWS is being PLAYED
PREMOVE_FROM = {53: 79, **{g: 1 for g in range(54, 59)}}                           # game: the first move at which Claude may list premoves (user: "if claude predicts i have to play these moves for
MAX_PREMOVES = 3                            # these responses then implement it in the game rather than calling claude again"); pairs read from one answer
premove_from = None                         # PREMOVE_FROM's move number while that game is being PLAYED, else None
CHOICE_GAMES = (54,)                        # games in which Claude chooses the effort and model of its next move (user: "claude can decide when to use effort
                                            # max medium or high, or if it has to change model like sonnet, opus")
CHOICE_EFFORTS = ("low", "medium", "high", "max")
CHOICE_MODELS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5"}
CHOICE_DEFAULT = dict(effort="medium", model="opus")   # move 1, a move after a premove, and after an answer with no valid choice
CHOICE_TOP = dict(effort="max", model="opus")          # an escalation that names nothing; no escalation from here
CONSULT_GAMES = range(55, 59)               # games played at CONSULT_BASE, with the top call when material is uneven or as a second look (user: "max will be
                                            # used when pieces are up, or like a consultation medium might consult max with some moves in the middle game,
                                            # and moves where the medium is not sure")
CONSULT_BASE = dict(effort="medium", model="opus")
CONSULT_UNEVEN = 1                          # material apart by this many points or more, either way (pawn 1, knight and bishop 3, rook 5, queen 9): the top call
CONSULT_SHARE = 4                           # at most one consultation for a critical position in this many middlegame moves
consult_on = False                          # True while a game of CONSULT_GAMES is being PLAYED
choice_on = False                           # True while a game of CHOICE_GAMES is being PLAYED
call_model = None                           # the model of the call being made when it is not CLAUDE_MODEL (set by ask_move only)
move_big = None                             # MOVE_BIG while a game of BIG_GAMES is being PLAYED, else None
output_cap = None                           # the output cap of the call being made (set by ask_move only)

class StopRequested(Exception):
    """games/STOP exists: stop cleanly between moves (the game can be resumed)."""

def stop_requested():
    return os.path.exists(games_file("STOP"))

def games_file(name):
    return os.path.join(GAMES_DIR, name)

def log(text):   # claude_<i>.log + screen (and GUI)
    log_file(text)   # the file first, so nothing is lost even if the screen can't show the text
    try:
        print(text)
    except UnicodeEncodeError:   # e.g. Claude wrote "→" and the output goes to a file in Windows' cp1252
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(encoding, errors="replace").decode(encoding))

def log_file(text):   # claude_<i>.log only - for long things like the full prompt
    if claude_log is None or claude_log.closed:
        return
    claude_log.write(text + "\n"); claude_log.flush()

def next_game_number():   # 1 + highest existing game_<i>.log
    os.makedirs(GAMES_DIR, exist_ok=True)
    numbers = [int(m.group(1)) for f in os.listdir(GAMES_DIR) if (m := re.fullmatch(r"game_(\d+)\.log", f))]
    return max(numbers, default=0) + 1

def opponent():   # "Elo 1320" on the ladder, "skill 10" otherwise
    return f"Elo {STOCKFISH_ELO}" if STOCKFISH_ELO else f"skill {STOCKFISH_SKILL}"

def configure_opponent(engine):   # the opponent's strength: a UCI_Elo level on the ladder, else the skill level
    if STOCKFISH_ELO:
        engine.configure({"UCI_LimitStrength": True, "UCI_Elo": max(ELO_MIN, min(ELO_MAX, int(STOCKFISH_ELO)))})
    else:
        engine.configure({"Skill Level": STOCKFISH_SKILL})

def opponent_limit():
    return chess.engine.Limit(time=STOCKFISH_MOVE_TIME)

def save_pgn(i, board, result="*", termination=None):   # "*" = game still in progress
    game = chess.pgn.Game.from_board(board)
    claude, stockfish = f"Claude ({', '.join(sorted(models_used)) or CLAUDE_MODEL})", f"Stockfish ({opponent()})"
    white, black = (claude, stockfish) if CLAUDE_COLOR == chess.WHITE else (stockfish, claude)
    game.headers.update(Event="Claude vs Stockfish", Site="Local", Date=f"{datetime.date.today():%Y.%m.%d}",
                        Round=str(i), White=white, Black=black, Result=result)
    if termination:
        game.headers["Termination"] = termination
    game.headers["Memory"] = "on" if MEMORY else "off"            # "off" = a control game
    game.headers["SafetyCheck"] = "on" if SAFETY_CHECK and PROTOCOL == "full" else "off"
    game.headers["Phase"] = str(phase())
    if STOCKFISH_ELO:
        game.headers["StockfishElo"] = str(STOCKFISH_ELO)
    game.headers["StockfishMoveTime"] = str(STOCKFISH_MOVE_TIME)
    with open(games_file(f"game_{i}.pgn"), "w", encoding="utf-8") as f:
        f.write(str(game) + "\n")

def outcome(result, color=None):   # "win" / "draw" / "loss" from Claude's side, or the result itself (e.g. "*", "error: ...")
    color = CLAUDE_COLOR if color is None else color
    if result == "1/2-1/2":
        return "draw"
    if result in ("1-0", "0-1"):
        return "win" if (result == "1-0") == (color == chess.WHITE) else "loss"
    return result

def players():   # "Claude [opus] (White) vs Stockfish [skill 10] (Black)"
    claude, stockfish = f"Claude [{CLAUDE_MODEL}]", f"Stockfish [{opponent()}]"
    return f"{claude} (White) vs {stockfish} (Black)" if CLAUDE_COLOR == chess.WHITE else f"{stockfish} (White) vs {claude} (Black)"

ARG_LIMIT = 100_000   # bytes: a longer prompt goes to Claude Code on stdin instead of as an argument

def may_resign(board):   # is the resign option in this move's prompt? Claude's own decision: no engine, no eval is consulted
    return resign_from is not None and board.fullmove_number >= resign_from

def draw_answer(engine, board):   # the opponent decides as a player would, from its own search of the position; Claude is shown none of it
    cp = engine.analyse(board, opponent_limit())["score"].pov(not CLAUDE_COLOR).score(mate_score=100_000)
    return cp <= DRAW_ACCEPT_CP, cp

def rule_draw(board):   # the draw the standard rules give in this position, or None: the position stands for the third time, or 50 moves without a capture or pawn move
    if rule_draws and not board.is_game_over():
        return "Threefold repetition" if board.is_repetition(3) else "50-move rule" if board.is_fifty_moves() else None

def premoves_on(board):   # may Claude list premoves at this move, and may one listed before be played?
    return premove_from is not None and board.fullmove_number >= premove_from

def material_uneven(board, me):
    """'material' = the two sides' material is CONSULT_UNEVEN or more apart; 'recapture' = I am behind only because of the capture just made
    and can take back on that square, which brings me within CONSULT_UNEVEN again (that piece only, nothing deeper): a trade in progress;
    None = level."""
    import features
    diff = features.material_value(board, me) - features.material_value(board, not me)
    if abs(diff) < CONSULT_UNEVEN:
        return None
    if diff < 0 and board.move_stack:
        last, before = board.peek(), board.copy()
        before.pop()
        if (before.is_capture(last) and any(m.to_square == last.to_square for m in board.legal_moves)
                and -diff - features.VALUES[board.piece_at(last.to_square).piece_type] < CONSULT_UNEVEN):
            return "recapture"
    return "material"

def call_allowance(call):   # a chosen {effort, model} as a move allowance: no timeout at any effort (user: "no timeouts anymore"); max gets MOVE_BIG's cap, any other effort the usual one
    big = call["effort"] == MOVE_BIG["effort"]
    return dict(effort=call["effort"], max_output=MOVE_BIG["max_output"] if big else None, timeout=None,
                model=CHOICE_MODELS[call["model"]])

def big_allowance(i):   # MOVE_BIG for a game of BIG_GAMES (at the game's own effort when BIG_EFFORT names one), else None
    return dict(MOVE_BIG, effort=BIG_EFFORT.get(i, MOVE_BIG["effort"])) if i in BIG_GAMES else None

def move_effort(effort):   # the effort a move decision is really asked at
    return move_big["effort"] if move_big else effort

def ask_move(prompt, effort=None):
    """A move decision: the move prompt and the move-proof re-ask. As ask_claude, except while a game of BIG_GAMES is
    played: then at MOVE_BIG's effort, output cap and timeout. The prompt is the same either way."""
    global output_cap, call_model
    if not move_big:
        return ask_claude(prompt, effort=effort)
    output_cap, call_model = move_big["max_output"], move_big.get("model")
    try:
        return ask_claude(prompt, timeout=move_big["timeout"] or NO_TIMEOUT, effort=move_big["effort"])
    finally:
        output_cap = call_model = None

def ask_claude(prompt, timeout=None, effort=None):   # timeout: seconds (default CLAUDE_TIMEOUT) or NO_TIMEOUT; effort: default CLAUDE_EFFORT
    global last_call
    timeout, effort = timeout or CLAUDE_TIMEOUT, effort or CLAUDE_EFFORT
    timeout = None if timeout == NO_TIMEOUT else timeout
    last_call = dict(seconds=timeout or 0, tokens_in=0, tokens_out=0, cost=0.0)
    # -p = answer once and exit, --tools "" = no tools (so it can't run Stockfish itself)
    # --strict-mcp-config + --setting-sources "" = skip MCP servers/plugins/hooks (~5s instead of ~37s per move)
    # --output-format json = reply comes with extra info, including the exact model id that answered
    log_file(f">>> REQUEST ({datetime.datetime.now():%H:%M:%S})\n{prompt}")
    start = time.time()
    try:
        long = len(prompt.encode("utf-8")) > ARG_LIMIT   # one argument may not be longer than ~128 KB on Linux: send it on stdin
        result = subprocess.run([CLAUDE, "-p"] + ([] if long else [prompt]) + ["--tools", "", "--model", call_model or CLAUDE_MODEL, "--effort", effort,
                                 "--output-format", "json",
                                 "--no-session-persistence", "--strict-mcp-config", "--setting-sources", ""],
                                input=prompt if long else None, stdin=None if long else subprocess.DEVNULL,
                                capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                                env=dict(os.environ, CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(output_cap)) if output_cap else None,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no pop-up console on Windows
    except subprocess.TimeoutExpired:   # Claude Code is killed and this attempt counts as failed
        log_file(f"<<< RESPONSE: none, timed out after {timeout}s")
        return TIMED_OUT
    seconds = time.time() - start
    last_call = dict(seconds=seconds, tokens_in=0, tokens_out=0, cost=0.0)
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:   # e.g. Claude Code printed an error instead of JSON
        log_file(f"<<< RESPONSE: not JSON after {seconds:.0f}s, exit code {result.returncode}\n"
                 f"stdout: {result.stdout.strip()}\nstderr: {result.stderr.strip()}")
        return result.stdout.strip()
    models_used.update(data.get("modelUsage", {}))   # e.g. {"claude-sonnet-5-5": {...}}
    usage = data.get("usage", {})
    tokens_in = usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
    last_call = dict(seconds=seconds, tokens_in=tokens_in, tokens_out=usage.get("output_tokens", 0), cost=data.get("total_cost_usd", 0))
    log_file(f"<<< RESPONSE [{', '.join(data.get('modelUsage', {}))}] {seconds:.0f}s, "
             f"{tokens_in} in / {usage.get('output_tokens', 0)} out tokens, ${data.get('total_cost_usd', 0):.4f}, "
             f"stop: {data.get('stop_reason')}{', ERROR' if data.get('is_error') else ''}")
    return data.get("result", "").strip()

def move_prompt(board):
    legal = [board.san(m) for m in board.legal_moves]
    history = board.root().variation_san(board.move_stack) or "(none - game start)"
    color = "White" if board.turn == chess.WHITE else "Black"
    return (f"You are playing {color} in a chess game against Stockfish (skill {STOCKFISH_SKILL}).\n"
            f"Moves so far: {history}\n"
            f"Board (uppercase = White, lowercase = Black):\n{board}\n"
            f"FEN: {board.fen()}\n"
            f"Legal moves: {', '.join(legal)}\n\n"
            "First think: describe the position and what you should do.\n"
            "Then finish with one last line in exactly this format:\n"
            "MOVE: <move>\n"
            "where <move> is copied exactly from the legal moves list.")

def parse_move(reply, legal):   # the last "MOVE: xxx" (or <move>xxx</move>) in the reply, or None if it isn't a legal move
    found = re.findall(r"MOVE:\s*([^\s*`]+)|<move>\s*([^\s<*`]+)", reply, re.I)
    found = [a or b for a, b in found]
    move = found[-1].strip(".") if found else None
    return move if move in legal else None

def claude_move(board, tries=3):
    legal = [board.san(m) for m in board.legal_moves]
    prompt = move_prompt(board)
    for attempt in range(1, tries + 1):
        log(f"\n--- Move {board.fullmove_number}, attempt {attempt} ---")
        reply = ask_claude(prompt)   # writes the request + response details to claude_<i>.log
        log(reply)
        move = parse_move(reply, legal)
        if move:
            return board.parse_san(move)
        if reply == TIMED_OUT:
            log(f"[!] Claude took longer than {CLAUDE_TIMEOUT}s, asking again for a quicker answer")
            prompt += "\n\nYour previous answer took too long. Think briefly and answer quickly."
        else:
            log("[!] no legal move in the answer, asking again")
            prompt += "\n\nYour answer did not end with a move from the legal moves list. Try again."
    return None  # gave up after all tries

def unfinished_moves(i):   # the moves of game i if its PGN says it is still in progress ("*"), else []
    path = games_file(f"game_{i}.pgn")
    if not os.path.exists(path):
        return []
    game = chess.pgn.read_game(open(path, encoding="utf-8"))
    return list(game.mainline_moves()) if game and game.headers.get("Result") == "*" else []

def play_game(on_move=lambda board: None, i=None, resume=False, start_fen=None, max_claude_moves=None, notes=None):
    """Play game i (default: the next free number). resume=True continues game i from its PGN if it was stopped halfway.
    For drills: start_fen starts from a position, max_claude_moves stops early (result "*"), notes seed the game state
    ({"commitments": [...], "watchlist": [...]}). on_move is called after every move (used by the GUI)."""
    global claude_log
    engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH)
    configure_opponent(engine)
    files = []   # closed in finally, also when the game is stopped with Ctrl+C
    try:
        board = chess.Board(start_fen) if start_fen else chess.Board()
        models_used.clear()
        i = i or next_game_number()
        os.makedirs(GAMES_DIR, exist_ok=True)
        earlier = unfinished_moves(i) if resume else []
        mode = "a" if earlier else "w"   # a resumed game adds to its logs
        claude_log = open(games_file(f"claude_{i}.log"), mode, encoding="utf-8")
        game_log = open(games_file(f"game_{i}.log"), mode, encoding="utf-8")
        if earlier and os.path.exists(games_file(f"moves_{i}.jsonl")):   # keep only the lines for moves that are in the PGN
            keep = [l for l in open(games_file(f"moves_{i}.jsonl"), encoding="utf-8") if l.strip() and json.loads(l)["ply"] <= len(earlier)]
            with open(games_file(f"moves_{i}.jsonl"), "w", encoding="utf-8") as f:
                f.writelines(keep)
        moves_log = open(games_file(f"moves_{i}.jsonl"), mode, encoding="utf-8")   # one line per Claude move, read by review.py
        files += [claude_log, game_log, moves_log]
        for move in earlier:
            board.push(move)
        gb = None
        if PROTOCOL == "full":
            import gameboard   # here, not at the top: gameboard imports match
            gb = gameboard.GameBoard(i, CLAUDE_COLOR, resume=bool(earlier))
            for key, values in (notes or {}).items():
                gb.state[key] = list(values)
            if not start_fen:   # a real game, not a drill: its lesson log
                try:
                    import lessons
                    lessons.start(i)
                    gb.lessons = i
                except Exception as e:
                    log_file(f"[lessons] failed: {type(e).__name__}: {e}")
        header = (f"Game {i} - {datetime.datetime.now():%Y-%m-%d %H:%M} - "
                  f"{players()}" + (f" - resumed after {len(earlier)} half-moves" if earlier else "")
                  + (f" - {PHASES[phase()]}" if PROTOCOL == "full" else "") + ("" if SAFETY_CHECK else " (safety check off)")
                  + ("" if MEMORY else " - CONTROL GAME: no memory"))
        game_log.write(header + "\n\n")
        log(f"===== {header} =====")

        result, reason = None, None
        claude_moves = 0
        while not board.is_game_over():
            if rule_draw(board):
                result, reason = "1/2-1/2", rule_draw(board)
                break
            if stop_requested():
                raise StopRequested(f"games/STOP found at move {board.fullmove_number}")
            if max_claude_moves is not None and claude_moves >= max_claude_moves and board.turn == CLAUDE_COLOR:
                result, reason = "*", f"stopped after {max_claude_moves} Claude moves"
                break
            if board.turn == CLAUDE_COLOR:
                claude_moves += 1
                move, info = (gb.premove(board) or gb.choose_move(board)) if gb else (claude_move(board), {})   # a listed answer to this reply: no call
                player = "Claude"
                if move == RESIGN:   # Claude's own decision (match.may_resign): the game ends here, with the resignation on record
                    moves_log.write(json.dumps(dict(ply=len(board.move_stack) + 1, move_number=board.fullmove_number, san=RESIGN, **info)) + "\n")
                    moves_log.flush()
                    side = "White" if CLAUDE_COLOR == chess.WHITE else "Black"
                    result, reason = "0-1" if CLAUDE_COLOR == chess.WHITE else "1-0", f"{side} resigns"
                    log(">> Claude resigns")
                    game_log.write(f"{board.fullmove_number}.{'' if board.turn == chess.WHITE else '..'} resigns  (Claude)\n")
                    break
                if move == DRAW:   # Claude's own offer (gameboard.draw_open); the opponent accepts or declines
                    accepted, cp = draw_answer(engine, board)
                    moves_log.write(json.dumps(dict(ply=len(board.move_stack) + 1, move_number=board.fullmove_number, san=DRAW, draw_accepted=accepted,
                                                    opponent_eval=round(cp / 100, 2), **info)) + "\n")   # opponent_eval: for the record only
                    moves_log.flush()
                    log_file(f"[draw offer] move {board.fullmove_number}: {'accepted' if accepted else 'declined'} - {info.get('reason') or '(no reason given)'}")
                    if accepted:
                        result, reason = "1/2-1/2", "Draw agreed"
                        log(">> Claude offers a draw; Stockfish accepts")
                        game_log.write(f"{board.fullmove_number}.{'' if board.turn == chess.WHITE else '..'} draw agreed  (offered by Claude)\n")
                        break
                    log(">> Claude offers a draw; Stockfish declines")
                    claude_moves -= 1   # the same position is asked again: an offer is not a move
                    continue
                if move is not None:
                    moves_log.write(json.dumps(dict(ply=len(board.move_stack) + 1, move_number=board.fullmove_number,
                                                    san=board.san(move), **info)) + "\n")
                    moves_log.flush()
                if move is None: result, reason = "0-1" if CLAUDE_COLOR == chess.WHITE else "1-0", "Claude forfeits: no legal move"; break
            else:
                player, move = "Stockfish", engine.play(board, opponent_limit()).move
            san = board.san(move)
            log(f">> {player} plays {san}")
            game_log.write(f"{board.fullmove_number}.{'' if board.turn == chess.WHITE else '..'} {san}  ({player})\n")
            game_log.flush()   # saved after every move, even if the game is stopped halfway
            board.push(move)
            save_pgn(i, board)
            on_move(board)

        result = result or board.result()
        save_pgn(i, board, result, reason)
        summary = (f"\nResult: {result}{f' ({reason})' if reason else ''}\n"
                   f"Claude model: {', '.join(sorted(models_used)) or CLAUDE_MODEL}\n"
                   f"Stockfish: {opponent()}, {STOCKFISH_MOVE_TIME} s per move\n\n"
                   f"{board}\n\nPGN: {board.root().variation_san(board.move_stack)}")
        log(summary)
        game_log.write(summary + "\n")
        return result
    finally:   # Stockfish and the log files are closed even when the game is interrupted
        engine.quit()
        for f in files:
            f.close()

if __name__ == "__main__":   # only runs with "python match.py", not when gui.py imports this file
    play_game()
