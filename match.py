import chess, chess.engine, chess.pgn, subprocess, shutil, re, datetime, os, json, sys, time

# Stockfish: the STOCKFISH environment variable, else "stockfish" on the PATH, else this Windows path
STOCKFISH = (os.environ.get("STOCKFISH") or shutil.which("stockfish")
             or r"E:\apps\stockfish-windows-x86-64-avx2\stockfish\stockfish-windows-x86-64-avx2.exe")
STOCKFISH_SKILL = 10                        # 0 (weakest) .. 20 (strongest)
CLAUDE_COLOR = chess.WHITE                  # chess.WHITE or chess.BLACK
CLAUDE = shutil.which("claude")             # path to the Claude Code CLI
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")   # or sonnet / opus / haiku, or another full id
CLAUDE_EFFORT = "medium"                    # how hard Claude thinks: low / medium / high / xhigh / max (higher = slower)
CLAUDE_TIMEOUT = 300                        # seconds per answer; slower = attempt fails and Claude is asked again
TIMED_OUT = "(no answer - timed out)"       # what ask_claude returns when Claude Code took too long
GAMES_DIR = "games"                         # game_<i>.log (moves), game_<i>.pgn and claude_<i>.log (thinking) go here
PROTOCOL = os.environ.get("PROTOCOL", "full")   # "full": GameBoard + knowledge (gameboard.py); "basic": the plain prompt below
claude_log = None                           # Claude's thinking for the current game (opened in play_game)
models_used = set()                         # exact model ids Claude Code reported in this game
last_call = {}                              # seconds / tokens / cost of the latest ask_claude call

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

def save_pgn(i, board, result="*", termination=None):   # "*" = game still in progress
    game = chess.pgn.Game.from_board(board)
    claude, stockfish = f"Claude ({', '.join(sorted(models_used)) or CLAUDE_MODEL})", f"Stockfish (skill {STOCKFISH_SKILL})"
    white, black = (claude, stockfish) if CLAUDE_COLOR == chess.WHITE else (stockfish, claude)
    game.headers.update(Event="Claude vs Stockfish", Site="Local", Date=f"{datetime.date.today():%Y.%m.%d}",
                        Round=str(i), White=white, Black=black, Result=result)
    if termination:
        game.headers["Termination"] = termination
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
    claude, stockfish = f"Claude [{CLAUDE_MODEL}]", f"Stockfish [skill {STOCKFISH_SKILL}]"
    return f"{claude} (White) vs {stockfish} (Black)" if CLAUDE_COLOR == chess.WHITE else f"{stockfish} (White) vs {claude} (Black)"

def ask_claude(prompt, timeout=None, effort=None):   # timeout: seconds (default CLAUDE_TIMEOUT); effort: default CLAUDE_EFFORT
    global last_call
    timeout, effort = timeout or CLAUDE_TIMEOUT, effort or CLAUDE_EFFORT
    last_call = dict(seconds=timeout, tokens_in=0, tokens_out=0, cost=0.0)
    # -p = answer once and exit, --tools "" = no tools (so it can't run Stockfish itself)
    # --strict-mcp-config + --setting-sources "" = skip MCP servers/plugins/hooks (~5s instead of ~37s per move)
    # --output-format json = reply comes with extra info, including the exact model id that answered
    log_file(f">>> REQUEST ({datetime.datetime.now():%H:%M:%S})\n{prompt}")
    start = time.time()
    try:
        result = subprocess.run([CLAUDE, "-p", prompt, "--tools", "", "--model", CLAUDE_MODEL, "--effort", effort,
                                 "--output-format", "json",
                                 "--no-session-persistence", "--strict-mcp-config", "--setting-sources", ""],
                                capture_output=True, text=True, encoding="utf-8", timeout=timeout,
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
    engine.configure({"Skill Level": STOCKFISH_SKILL})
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
        header = (f"Game {i} - {datetime.datetime.now():%Y-%m-%d %H:%M} - "
                  f"{players()}" + (f" - resumed after {len(earlier)} half-moves" if earlier else ""))
        game_log.write(header + "\n\n")
        log(f"===== {header} =====")

        result, reason = None, None
        claude_moves = 0
        while not board.is_game_over():
            if stop_requested():
                raise StopRequested(f"games/STOP found at move {board.fullmove_number}")
            if max_claude_moves is not None and claude_moves >= max_claude_moves and board.turn == CLAUDE_COLOR:
                result, reason = "*", f"stopped after {max_claude_moves} Claude moves"
                break
            if board.turn == CLAUDE_COLOR:
                claude_moves += 1
                move, info = gb.choose_move(board) if gb else (claude_move(board), {})
                player = "Claude"
                if move is not None:
                    moves_log.write(json.dumps(dict(ply=len(board.move_stack) + 1, move_number=board.fullmove_number,
                                                    san=board.san(move), **info)) + "\n")
                    moves_log.flush()
                if move is None: result, reason = "0-1" if CLAUDE_COLOR == chess.WHITE else "1-0", "Claude forfeits: no legal move"; break
            else:
                player, move = "Stockfish", engine.play(board, chess.engine.Limit(time=0.1)).move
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
                   f"Stockfish skill: {STOCKFISH_SKILL}\n\n"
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
