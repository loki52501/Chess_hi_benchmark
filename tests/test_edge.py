"""The two edge facts (edge.py): a knight can jump to a hole, a move attacks the enemy queen with tempo. Engine-free."""
import chess
import edge, features, triggers

G24 = "r5k1/pprnqppp/8/3p4/1P1Pn3/1P1NP3/3N2PP/R2Q1RK1 b - - 7 20"   # game 24, move 20: c3 is a hole, Nc3 hits the queen

def sans(board, moves):
    return sorted(board.san(m) for m in moves)

def test_a_hole_is_a_square_no_enemy_pawn_can_ever_attack():
    b = chess.Board(G24)
    names = {chess.square_name(s) for s in edge.holes(b, chess.BLACK)}
    assert "c3" in names                       # White's b-pawns are past it and there is no d-pawn behind it
    assert "f3" not in names and "h3" not in names   # the g2 pawn attacks them
    assert "f4" not in names                   # the g2 pawn can still advance to g3 and attack it
    start = chess.Board()
    assert edge.holes(start, chess.WHITE) == [] and edge.holes(start, chess.BLACK) == []

def test_knight_to_hole_and_queen_tempo_in_the_game_24_position():
    b = chess.Board(G24)
    assert sans(b, edge.knight_to_hole_moves(b, chess.BLACK)) == ["Nc3"]
    assert sans(b, edge.queen_tempo_moves(b, chess.BLACK)) == ["Nc3"]

def test_a_knight_that_would_be_lost_on_the_hole_does_not_count():
    b = chess.Board("6k1/8/8/8/4n3/1P6/2PB2PP/6K1 b - - 0 1")   # c3 is a hole (no b2/d2 pawn), but the bishop on d2 takes there
    assert "c3" in {chess.square_name(s) for s in edge.holes(b, chess.BLACK)}
    assert "Nc3" not in sans(b, edge.knight_to_hole_moves(b, chess.BLACK))
    b.remove_piece_at(chess.D2)
    assert "Nc3" in sans(b, edge.knight_to_hole_moves(b, chess.BLACK))

def test_queen_tempo_needs_a_lower_piece_a_new_attack_and_no_loss():
    b = chess.Board("6k1/8/8/3q4/8/2N5/8/1B4K1 w - - 0 1")
    assert sans(b, edge.queen_tempo_moves(b, chess.WHITE)) == ["Ba2", "Be4"]   # the knight already attacks the queen: nothing new from it
    b = chess.Board("6k1/8/8/3q4/8/8/8/1B2Q1K1 w - - 0 1")
    assert all(b.piece_type_at(m.from_square) != chess.QUEEN for m in edge.queen_tempo_moves(b, chess.WHITE))   # a queen offering a trade is not tempo
    b = chess.Board("6k1/8/8/3q4/8/8/8/1B4K1 w - - 0 1")
    assert sans(b, edge.queen_tempo_moves(b, chess.WHITE)) == []               # Be4 and Ba2 are simply taken: a bishop for nothing

def test_plain_exchange_value():
    b = chess.Board("6k1/8/4p3/3p4/8/2N5/8/3R2K1 w - - 0 1")
    assert edge.see(b, b.parse_san("Nxd5")) == -1         # knight takes pawn, pawn takes knight, rook takes pawn: 1 - 3 + 1
    b = chess.Board("6k1/8/4p3/3p4/8/2N5/8/6K1 w - - 0 1")
    assert edge.see(b, b.parse_san("Nxd5")) == -2         # pawn for knight

def test_the_names_exist_only_when_switched_on(monkeypatch):
    b = chess.Board(G24)
    assert "can_knight_to_hole" not in triggers.vocabulary() and "can_knight_to_hole" not in triggers.facts(b)
    assert triggers.problems("can_knight_to_hole and can_attack_queen_with_tempo")
    monkeypatch.setattr(edge, "ENABLED", True)
    assert {"can_knight_to_hole", "can_attack_queen_with_tempo"} <= set(triggers.vocabulary())
    assert {"can_knight_to_hole", "can_attack_queen_with_tempo"} <= triggers.facts(b)
    assert not triggers.problems("can_knight_to_hole and can_attack_queen_with_tempo")
    assert {"can_knight_to_hole", "can_attack_queen_with_tempo"} <= set(features.signature(b)["predicates"])
    assert triggers.evaluate("can_knight_to_hole and not in_check", triggers.facts(b)) is True

def test_facts_are_from_my_side_also_when_it_is_not_my_move(monkeypatch):
    monkeypatch.setattr(edge, "ENABLED", True)
    b = chess.Board(G24)
    b.turn = chess.WHITE
    assert "can_knight_to_hole" in triggers.facts(b, chess.BLACK)
