"""五子棋引擎单测：纯逻辑，不需要启动 PyQt。"""
import random

from tomatocat.games.gomoku import (
    BOARD_SIZE,
    CAT,
    EMPTY,
    HUMAN,
    LIVE_FOUR,
    Board,
    GomokuAI,
)


def test_horizontal_win():
    board = Board()
    for x in range(5, 10):
        assert board.place(x, 7, HUMAN)
    assert board.win_at(9, 7)
    assert board.outcome() == "human"


def test_vertical_win():
    board = Board()
    for y in range(4, 9):
        assert board.place(9, y, CAT)
    assert board.win_at(9, 8)
    assert board.outcome() == "cat"


def test_diagonal_wins_both_directions():
    board = Board()
    for i in range(5):
        board.place(2 + i, 2 + i, HUMAN)
        board.place(12 - i, 2 + i, CAT)
    assert board.outcome() == "human"
    # 清掉人类的斜线，猫猫的反向斜线才成为唯一结果
    for i in range(5):
        board.cells[2 + i][2 + i] = EMPTY
    assert board.outcome() == "cat"


def test_four_is_not_a_win():
    board = Board()
    for x in range(5, 9):
        board.place(x, 7, HUMAN)
    assert not board.win_at(8, 7)
    assert board.outcome() is None


def test_illegal_moves_are_rejected():
    board = Board()
    assert board.place(8, 8, HUMAN)
    assert not board.place(8, 8, CAT)  # 已占用
    assert not board.place(-1, 8, CAT)  # 越界
    assert not board.place(8, BOARD_SIZE, CAT)  # 越界
    assert not board.place(0, 0, EMPTY)  # 非法角色
    assert board.moves == 1


def test_full_board_is_draw():
    board = Board()
    # (2*x + y) % 4 的填色在四个方向都没有五连，可以凑出合法平局
    for y in range(board.size):
        for x in range(board.size):
            board.cells[y][x] = HUMAN if (2 * x + y) % 4 < 2 else CAT
    board.moves = board.size * board.size
    assert board.is_full()
    assert board.outcome() == "draw"


def test_first_candidate_is_center():
    board = Board()
    assert board.candidates() == [(BOARD_SIZE // 2, BOARD_SIZE // 2)]


def test_score_move_prefers_line_shapes():
    board = Board()
    for x in range(5, 9):
        board.place(x, 7, HUMAN)
    assert board.score_move(4, 7, HUMAN) >= LIVE_FOUR
    assert board.score_move(8, 8, HUMAN) < LIVE_FOUR
    assert board.score_move(5, 7, HUMAN) == 0  # 已占用不计分


def test_ai_takes_the_win():
    board = Board()
    for x in range(4, 8):
        board.place(x, 7, CAT)
    board.place(6, 6, HUMAN)
    board.place(7, 6, HUMAN)
    ai = GomokuAI(board)
    chosen = ai.choose()
    assert chosen in {(3, 7), (8, 7)}
    assert board.is_empty(*chosen)


def test_ai_blocks_an_open_three():
    board = Board()
    for x in range(6, 9):
        board.place(x, 7, HUMAN)
    board.place(0, 0, CAT)
    ai = GomokuAI(board, difficulty="normal")
    chosen = ai.choose()
    assert chosen in {(5, 7), (9, 7)}


def test_ai_moves_are_legal_for_every_difficulty():
    rng = random.Random(2026)
    board = Board()
    board.place(7, 7, HUMAN)
    board.place(7, 8, CAT)
    for difficulty in ("easy", "normal", "hard"):
        ai = GomokuAI(board, difficulty=difficulty, rng=rng)
        chosen = ai.choose()
        assert chosen is not None
        assert board.in_bounds(*chosen)
        assert board.is_empty(*chosen)


def test_ai_returns_none_on_full_board():
    board = Board()
    for y in range(board.size):
        for x in range(board.size):
            board.cells[y][x] = HUMAN if (2 * x + y) % 4 < 2 else CAT
    board.moves = board.size * board.size
    assert GomokuAI(board).choose() is None
