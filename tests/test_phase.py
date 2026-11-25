import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import phase" finds the repo files
import chess, chess.pgn, io
import phase

def board(fen):
    return chess.Board(fen)

def test_opening_rules():
    assert phase.phase(chess.Board()) == "opening"
    b = chess.Board(); b.fullmove_number = 12
    assert phase.phase(b) == "opening"
    b.fullmove_number = 13
    assert phase.phase_and_reason(b) == ("middlegame", "past move 12")

def test_two_minors_traded_ends_the_opening():
    # White has lost a knight and a bishop by move 8
    b = board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/R1BQK1NR w KQkq - 0 8")   # Nb1 and Bf1 gone
    assert phase.minors_traded(b, chess.WHITE) == 2
    assert phase.phase(b) == "middlegame"

def test_king_under_attack_ends_the_opening():
    checked = board("rnb1kbnr/pppp1ppp/8/4p3/5PPq/8/PPPPP2P/RNBQKBNR w KQkq - 1 3")   # 2...Qh4+
    assert phase.phase_and_reason(checked) == ("middlegame", "a king is under attack")

def test_endgame_rules():
    assert phase.phase(board("rnb1kbnr/pppppppp/8/8/8/8/PPPPPPPP/RNB1KBNR w KQkq - 0 20")) == "endgame"            # no queens
    assert phase.phase(board("3qk2r/5ppp/8/8/8/8/5PPP/3QK2R w - - 0 30")) == "middlegame"                          # 14 each
    assert phase.phase_and_reason(board("3qkb2/5ppp/8/8/8/8/5PPP/3QKN2 w - - 0 30"))[0] == "endgame"               # 12 each

def test_transitions_are_logged():
    pgn = "1. e4 e5 2. d4 exd4 3. Qxd4 Nc6 4. Qe3 Nf6 5. Nc3 Bb4 6. Bd2 O-O 7. O-O-O Re8 8. Qg3 Rxe4 9. Nxe4 Nxe4 10. Bxb4 Nxg3"
    game = chess.pgn.read_game(io.StringIO(pgn))
    found = phase.transitions(game)
    assert found and found[0]["from"] == "opening" and found[0]["to"] == "middlegame" and found[0]["reason"]
    assert all(t["from"] != t["to"] for t in found)

def test_would_change_phase():
    assert phase.phase(board("3qk3/8/8/8/8/8/8/3QK3 w - - 0 30")) == "endgame"   # queens on, but only 9 each
    b = board("3qk2r/8/8/8/8/8/8/2BQK3 w - - 0 30")   # Black Q+R = 14: middlegame; Qxd8+ leaves 12 vs 5 -> endgame
    assert phase.phase(b) == "middlegame" and phase.would_change_phase(b, b.parse_san("Qxd8+"))
    assert not phase.would_change_phase(b, b.parse_san("Bd2"))
