"""Stand-ins for the engine and for Claude in the puzzle-drill tests (no Stockfish, no Claude CLI)."""
import re
import chess
import review

class FakeAnalyst:
    """puzzle.Analyst with scripted answers. Unscripted positions: every legal move scores 0 (in SAN order), so any
    move passes the move check unless a test scripts otherwise; the opponent replies with its first legal move."""
    def __init__(self):
        self.table, self.replies, self.asked = {}, {}, []

    def set(self, board, lines):   # lines: [(cp from the side to move, "san san ...")], best first
        self.table[board.epd()] = lines
        return self

    def lines(self, board, n=1):
        self.asked.append(board.epd())
        if board.is_checkmate():
            return [(-review.MATE_CP, [])]
        if board.is_game_over():
            return [(0, [])]
        if board.epd() in self.table:
            found = []
            for cp, sans in self.table[board.epd()]:
                b, moves = board.copy(), []
                for san in sans.split():
                    moves.append(b.parse_san(san))
                    b.push(moves[-1])
                found.append((cp, moves))
            return found[:n]
        return [(0, [m]) for m in sorted(board.legal_moves, key=board.san)][:n]

    def reply(self, board):
        san = self.replies.get(board.epd())
        return board.parse_san(san) if san else sorted(board.legal_moves, key=board.san)[0]

    def close(self):
        pass

def after(fen_or_board, *sans):   # the board after some SAN moves ("--" = a null move)
    board = chess.Board(fen_or_board) if isinstance(fen_or_board, str) else fen_or_board.copy()
    for san in sans:
        board.push(chess.Move.null() if san == "--" else board.parse_san(san))
    return board

def legal_moves(prompt):   # the legal-move list of the LAST position in a move prompt
    return prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")

def claude_reply(move, reason="it is the most useful move", claims=None):
    claims = [(move, "material_gain 0")] if claims is None else claims   # true wherever nothing is lost; win_at_least alone would not count
    block = "".join(f'- line: "{line}"\n  expect: {expect}\n' for line, expect in claims)
    return (f'<plan>keep</plan><assessment eval="0" trend="same" why="fake"/><cited>I01</cited>'
            f"<move>{move}</move>\n<reason>{reason}</reason>\n<claims>\n{block}</claims>")

def judge_reply(verdict="good", idea="the best move wins a tempo", wrong="", hint="think about the centre", best_claims=""):
    return (f"<verdict>{verdict}</verdict>\n<correct_idea>{idea}</correct_idea>\n<what_was_wrong>{wrong}</what_was_wrong>\n"
            f"<hint>{hint}</hint>\n<best_claims>\n{best_claims}</best_claims>")

NO_CHANGES = "<per_lesson>\nL1: not - the test positions show the same mistake\n</per_lesson>\n<why>\nnot shown\n</why>\n<changes>\n[]\n</changes>"

class FakeClaude:
    """match.ask_claude: routes the three kinds of prompt. player(prompt) -> Claude's puzzle answer (default: the first
    legal move with a claim that holds); verdicts: the judge's verdicts in order (then 'good'); learning: the reply to
    the learning call after the drill."""
    def __init__(self, player=None, verdicts=(), learning="", judge=None, fix="", assessment=None, safety=None, veto=None):
        self.player = player or (lambda prompt: claude_reply(legal_moves(prompt)[0]))
        self.verdicts, self.learning, self.judge, self.fix = list(verdicts), learning, judge, fix
        self.assessment = assessment if assessment is not None else NO_CHANGES
        self.safety = safety          # prompt -> the reply to a safety-check follow-up (default: keep the move)
        self.veto, self.vetoed = veto, []   # prompt -> the reply to a refuted-move veto (default: keep the move)
        self.moves, self.judged, self.learned, self.tests, self.fixed, self.assessed, self.checked = [], [], [], [], [], [], []

    def __call__(self, prompt, timeout=None, effort=None):
        if prompt.startswith("You are a chess coach"):
            self.judged.append(prompt)
            if self.judge:
                return self.judge(prompt)
            return judge_reply(self.verdicts.pop(0) if self.verdicts else "good", wrong="the reason misses the threat")
        if prompt.startswith("PUZZLE DRILL REVIEW"):
            self.learned.append(prompt)
            return self.learning
        if prompt.startswith("TRANSFER ASSESSMENT"):    # the assessor, after a drill's gate has ended
            self.assessed.append(prompt)
            return self.assessment(prompt) if callable(self.assessment) else self.assessment
        if prompt.startswith("SAFETY CHECK"):           # the follow-up after a chosen move
            self.checked.append(prompt)
            chosen = prompt.split("You chose ")[1].split(".")[0]
            return self.safety(prompt) if self.safety else f"<check>nothing is lost</check><move>{chosen}</move>"
        if prompt.startswith("MOVE CHECK"):             # the refuted-move veto
            self.vetoed.append(prompt)
            chosen = prompt.split("You chose ")[1].split(".")[0]
            return self.veto(prompt) if self.veto else f"<differs>none</differs><move>{chosen}</move>"
        if prompt.startswith("TRANSFER TEST REVIEW"):   # the knowledge fix after a failed transfer test
            self.fixed.append(prompt)
            return self.fix(prompt) if callable(self.fix) else self.fix
        (self.tests if "TEST POSITION" in prompt else self.moves).append(prompt)
        return self.player(prompt)

def prompt_fen(prompt):   # the position a move prompt or a judge prompt is about
    return (prompt.split("Position (FEN): ")[1] if "Position (FEN): " in prompt else prompt.split("FEN: ")[1]).split("\n")[0]

def sure_claim(fen, san):   # a claim that holds with the unscripted FakeAnalyst: its best reply is the first legal move in SAN order
    board = chess.Board(fen)
    board.push_san(san)
    reply = sorted(board.san(m) for m in board.legal_moves)
    return (san, f"opponent_best_reply {reply[0]}") if reply else (san, "mate")
