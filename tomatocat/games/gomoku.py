"""五子棋引擎：纯逻辑、无 UI、无第三方依赖。

界面在根目录 gomoku_window.py，用 QPainter 画棋盘。引擎单独拆出来的原因：
- 可以直接被单元测试覆盖，不需要启动 PyQt
- 难度调整、棋盘大小、AI 策略都能独立演进，不影响窗口代码
"""
from __future__ import annotations

import random

BOARD_SIZE = 15

EMPTY = 0
HUMAN = 1
CAT = 2

DIRECTIONS = ((1, 0), (0, 1), (1, 1), (1, -1))

# 棋形分值：活四已经接近必胜，所以和五连差一个量级
FIVE = 100000
LIVE_FOUR = 10000
RUSH_FOUR = 1000
LIVE_THREE = 100
SLEEP_THREE = 10
LIVE_TWO = 1

DIFFICULTIES = ("easy", "normal", "hard")


class Board:
    """棋盘状态。cells[y][x]，坐标原点在左上角。"""

    def __init__(self, size: int = BOARD_SIZE):
        if size < 5:
            raise ValueError("棋盘边长至少为 5")
        self.size = int(size)
        self.cells = [[EMPTY] * self.size for _ in range(self.size)]
        self.moves = 0

    # ── 基础查询 ───────────────────────────────────────

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.size and 0 <= y < self.size

    def get(self, x: int, y: int) -> int:
        """越界返回 -1，方便把边界当成"被堵住"。"""
        if not self.in_bounds(x, y):
            return -1
        return self.cells[y][x]

    def is_empty(self, x: int, y: int) -> bool:
        return self.in_bounds(x, y) and self.cells[y][x] == EMPTY

    def is_full(self) -> bool:
        return self.moves >= self.size * self.size

    # ── 落子 ───────────────────────────────────────────

    def place(self, x: int, y: int, player: int) -> bool:
        """成功落子返回 True；越界、非空点位、非法角色都返回 False。"""
        if player not in (HUMAN, CAT):
            return False
        if not self.in_bounds(x, y):
            return False
        if self.cells[y][x] != EMPTY:
            return False
        self.cells[y][x] = int(player)
        self.moves += 1
        return True

    # ── 胜负 ───────────────────────────────────────────

    def win_at(self, x: int, y: int) -> bool:
        """(x, y) 上的棋子是否已经连成五连。"""
        player = self.get(x, y)
        if player in (EMPTY, -1):
            return False
        return any(self._run(x, y, dx, dy, player)[0] >= 5 for dx, dy in DIRECTIONS)

    def outcome(self) -> str | None:
        """返回 'human' / 'cat' / 'draw'，未结束返回 None。"""
        for y in range(self.size):
            for x in range(self.size):
                player = self.cells[y][x]
                if player != EMPTY and self.win_at(x, y):
                    return "human" if player == HUMAN else "cat"
        if self.is_full():
            return "draw"
        return None

    def _run(self, x: int, y: int, dx: int, dy: int, player: int) -> tuple[int, int]:
        """沿一个方向统计连子：返回 (含中心点的连子数, 被堵住的端数)。"""
        count = 1
        blocked = 0
        for sign in (1, -1):
            nx, ny = x + dx * sign, y + dy * sign
            while self.in_bounds(nx, ny) and self.cells[ny][nx] == player:
                count += 1
                nx += dx * sign
                ny += dy * sign
            if not self.in_bounds(nx, ny) or self.cells[ny][nx] != EMPTY:
                blocked += 1
        return count, blocked

    # ── 评估 ───────────────────────────────────────────

    def score_move(self, x: int, y: int, player: int) -> int:
        """假设 player 落在空点 (x, y)，估算这个点在四个方向上形成的棋形总分。"""
        if not self.is_empty(x, y):
            return 0
        self.cells[y][x] = player
        try:
            total = 0
            for dx, dy in DIRECTIONS:
                count, blocked = self._run(x, y, dx, dy, player)
                if count >= 5:
                    total += FIVE
                elif count == 4:
                    total += LIVE_FOUR if blocked == 0 else RUSH_FOUR
                elif count == 3:
                    total += LIVE_THREE if blocked == 0 else SLEEP_THREE
                elif count == 2 and blocked == 0:
                    total += LIVE_TWO
            return total
        finally:
            self.cells[y][x] = EMPTY

    def candidates(self, radius: int = 2) -> list[tuple[int, int]]:
        """已有棋子周围 radius 格内的空点，空棋盘时只返回天元。"""
        if self.moves == 0:
            center = self.size // 2
            return [(center, center)]
        found: set[tuple[int, int]] = set()
        for y in range(self.size):
            for x in range(self.size):
                if self.cells[y][x] == EMPTY:
                    continue
                for ny in range(max(0, y - radius), min(self.size, y + radius + 1)):
                    for nx in range(max(0, x - radius), min(self.size, x + radius + 1)):
                        if self.cells[ny][nx] == EMPTY:
                            found.add((nx, ny))
        return list(found)


class GomokuAI:
    """启发式 AI：先算自己的棋形，再算对手在这个点上的棋形，取其大者。"""

    def __init__(
        self,
        board: Board,
        me: int = CAT,
        opponent: int = HUMAN,
        difficulty: str = "normal",
        rng: random.Random | None = None,
    ):
        self.board = board
        self.me = me
        self.opponent = opponent
        self.difficulty = difficulty if difficulty in DIFFICULTIES else "normal"
        self._rng = rng or random.Random()

    def choose(self) -> tuple[int, int] | None:
        """返回落子点；棋盘已满时返回 None。"""
        candidates = self.board.candidates()
        if not candidates:
            return None

        # 能直接赢就先赢，所有难度都保留这点常识
        for x, y in candidates:
            if self.board.score_move(x, y, self.me) >= FIVE:
                return (x, y)

        scored: list[tuple[tuple[int, int], int, int, float]] = []
        for x, y in candidates:
            attack = self.board.score_move(x, y, self.me)
            defend = self.board.score_move(x, y, self.opponent)
            scored.append(((x, y), attack, defend, attack + defend * 0.9))

        if self.difficulty == "easy":
            ranked = [
                (point, base * self._rng.uniform(0.7, 1.3))
                for point, _attack, _defend, base in scored
            ]
            ranked.sort(key=lambda item: item[1], reverse=True)
            window = ranked[: max(1, len(ranked) // 5)]
            return self._rng.choice(window)[0]

        if self.difficulty == "hard":
            return self._choose_hard(scored)

        return max(scored, key=lambda item: item[3])[0]

    def _choose_hard(
        self,
        scored: list[tuple[tuple[int, int], int, int, float]],
    ) -> tuple[int, int] | None:
        # 对手下一步就能拿五连或活四的点，必须先堵
        must = [item for item in scored if item[2] >= FIVE] or [
            item for item in scored if item[2] >= LIVE_FOUR
        ]
        if must:
            return max(must, key=lambda item: item[3])[0]

        # 只对前 12 个候选做一层反击评估，避免拖慢界面
        shortlist = sorted(scored, key=lambda item: item[3], reverse=True)[:12]
        best_point = None
        best_value = None
        for point, _attack, _defend, base in shortlist:
            x, y = point
            self.board.cells[y][x] = self.me
            reply = 0
            if not self.board.win_at(x, y):
                for nx, ny in self.board.candidates():
                    reply = max(reply, self.board.score_move(nx, ny, self.opponent))
            self.board.cells[y][x] = EMPTY

            value = base - reply * 0.6
            if best_value is None or value > best_value:
                best_value, best_point = value, point
        return best_point or shortlist[0][0]
