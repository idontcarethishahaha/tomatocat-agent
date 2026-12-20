"""手绘风装饰图形（QPainter 版）。

从年终海报生成器里那套 canvas 画法移植而来：图形全部由数学路径画出，
不依赖图片素材，可以任意缩放、换色，适合做手账贴纸、便签装饰和空态插画。

用法::

    painter = QPainter(image)
    draw_doodle(painter, "heart", 32, 32, 20)
    draw_pattern(painter, QRectF(0, 0, 200, 120), "gingham")

    pixmap = doodle_pixmap("flower", 64)   # 直接拿去做按钮图标
"""

from __future__ import annotations

import math
import random

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

# 手账配色：米黄纸底 + 红/蓝/黄/粉
PAPER = "#FFFCEE"
DOODLE_PALETTE = {
    "red": "#E2554A",
    "blue": "#8FB9EC",
    "deep_blue": "#3E5FA8",
    "yellow": "#F5D46B",
    "gold": "#F3D26A",
    "pink": "#F4A9B8",
    "pink_line": "#D9748A",
    "ink": "#3B3226",
    "line": "#D9A62E",
}

DOODLE_KINDS = (
    "heart",
    "star",
    "flower",
    "bow",
    "swirl",
    # 扭蛋素材：贴纸
    "cat",
    "fish",
    "rice",
    "cloud",
    "rainbow",
    "candy",
    # 扭蛋素材：和纸胶带
    "tape_stripe",
    "tape_wave",
    "tape_dash",
)
PATTERN_KINDS = ("gingham", "dots", "stars")

# 手账印章：中文标签 + 墨水颜色，图案全部用路径画，不引入图片素材
STAMP_LABELS = {
    "done": "完成",
    "read": "已阅",
    "today": "今日",
    "love": "喜欢",
    "cheer": "加油",
    # 扭蛋素材
    "great": "绝赞",
    "sleepy": "困困",
    "foodie": "小吃货",
    "anniversary": "纪念日",
    "full": "满分",
    "lazy": "躺平",
}
STAMP_KINDS = tuple(STAMP_LABELS)
_STAMP_COLORS = {
    "done": "#D4544C",
    "read": "#3E5FA8",
    "today": "#C97068",
    "love": "#E2554A",
    "cheer": "#4E9C62",
    "great": "#D98324",
    "sleepy": "#6D7BB5",
    "foodie": "#C97A3E",
    "anniversary": "#B45E86",
    "full": "#D4A12E",
    "lazy": "#7C9B86",
}


def _pen(color: str, width: float) -> QPen:
    return QPen(
        QColor(color),
        width,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )


def _mid(a: QPointF, b: QPointF) -> QPointF:
    return QPointF((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0)


def _smooth_closed(points: list[QPointF]) -> QPainterPath:
    """把折线点列变成手绘感的平滑闭合路径（与 canvas 版一致）。"""
    path = QPainterPath()
    if len(points) < 3:
        return path
    start = _mid(points[-1], points[0])
    path.moveTo(start)
    for index, point in enumerate(points):
        end = _mid(point, points[(index + 1) % len(points)])
        path.quadTo(point, end)
    path.closeSubpath()
    return path


# ── 基础图形 ─────────────────────────────────────────────


def heart_path(cx: float, cy: float, size: float) -> QPainterPath:
    """心形路径，size 约为半宽。"""
    path = QPainterPath()
    path.moveTo(cx, cy + size * 0.8)
    path.cubicTo(
        cx - size * 1.25, cy - size * 0.1,
        cx - size * 0.6, cy - size * 0.95,
        cx, cy - size * 0.3,
    )
    path.cubicTo(
        cx + size * 0.6, cy - size * 0.95,
        cx + size * 1.25, cy - size * 0.1,
        cx, cy + size * 0.8,
    )
    path.closeSubpath()
    return path


def star_points(
    cx: float,
    cy: float,
    size: float,
    rotation: float = 0.0,
    jitter: float = 0.04,
    seed: int = 0,
) -> list[QPointF]:
    """五角星顶点，带轻微随机抖动，像手画的。"""
    rng = random.Random(seed)
    points: list[QPointF] = []
    for index in range(10):
        angle = rotation + index * math.pi / 5 - math.pi / 2
        radius = size if index % 2 == 0 else size * 0.5
        wobble = 1.0 + (rng.random() * 2 - 1) * jitter
        points.append(
            QPointF(cx + math.cos(angle) * radius * wobble,
                    cy + math.sin(angle) * radius * wobble)
        )
    return points


def star_path(
    cx: float,
    cy: float,
    size: float,
    rotation: float = 0.0,
    seed: int = 0,
) -> QPainterPath:
    return _smooth_closed(star_points(cx, cy, size, rotation, 0.04, seed))


def draw_heart(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    fill: str = DOODLE_PALETTE["pink"],
    line: str = DOODLE_PALETTE["pink_line"],
) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = heart_path(cx, cy, size)
    painter.fillPath(path, QBrush(QColor(fill)))
    painter.setPen(_pen(line, max(1.6, size * 0.16)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.restore()


def draw_star(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    fill: str = DOODLE_PALETTE["yellow"],
    line: str = DOODLE_PALETTE["line"],
    rotation: float = 0.0,
    seed: int = 0,
    pattern: str = "",
) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = star_path(cx, cy, size, rotation, seed)
    if pattern:
        painter.save()
        painter.setClipPath(path)
        draw_pattern(
            painter,
            path.boundingRect(),
            pattern,
            base="#FFFFFF",
            accent=fill,
            cell=max(6.0, size * 0.45),
        )
        painter.restore()
    else:
        painter.fillPath(path, QBrush(QColor(fill)))
    painter.setPen(_pen(line, max(1.6, size * 0.14)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.restore()


def draw_flower(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    rotation: float = 0.0,
) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(cx, cy)
    painter.rotate(math.degrees(rotation))

    petals = QPainterPath()
    for index in range(5):
        angle = index * math.pi * 2 / 5 - math.pi / 2
        px = math.cos(angle) * size * 0.62
        py = math.sin(angle) * size * 0.62
        petals.addEllipse(QPointF(px, py), size * 0.46, size * 0.46)

    painter.setPen(_pen(DOODLE_PALETTE["deep_blue"], max(2.0, size * 0.16)))
    painter.setBrush(QBrush(QColor("#A9CBF2")))
    painter.drawPath(petals)

    painter.setPen(_pen(DOODLE_PALETTE["deep_blue"], max(1.6, size * 0.09)))
    painter.setBrush(QBrush(QColor(DOODLE_PALETTE["yellow"])))
    painter.drawEllipse(QPointF(0, 0), size * 0.34, size * 0.34)
    painter.restore()


def draw_bow(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    color: str = DOODLE_PALETTE["red"],
) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(cx, cy)

    path = QPainterPath()
    path.moveTo(0, 0)
    path.cubicTo(-size * 0.4, -size * 0.75, -size * 1.25, -size * 0.55, -size * 1.05, 0)
    path.cubicTo(-size * 0.9, size * 0.45, -size * 0.35, size * 0.3, 0, 0)
    path.moveTo(0, 0)
    path.cubicTo(size * 0.4, -size * 0.75, size * 1.25, -size * 0.55, size * 1.05, 0)
    path.cubicTo(size * 0.9, size * 0.45, size * 0.35, size * 0.3, 0, 0)
    path.moveTo(-size * 0.05, size * 0.05)
    path.quadTo(QPointF(-size * 0.35, size * 0.6), QPointF(-size * 0.62, size * 1.05))
    path.moveTo(size * 0.05, size * 0.05)
    path.quadTo(QPointF(size * 0.3, size * 0.55), QPointF(size * 0.7, size * 0.95))

    painter.setPen(_pen(color, max(2.0, size * 0.15)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))
    painter.drawEllipse(QPointF(0, 0), size * 0.17, size * 0.14)
    painter.restore()


def draw_swirl(
    painter: QPainter,
    cx: float,
    cy: float,
    radius: float,
    color: str = DOODLE_PALETTE["blue"],
) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    step = 0.15
    total = math.pi * 4
    t = 0.0
    first = True
    while t <= total:
        current = radius * t / total
        x = cx + math.cos(t) * current
        y = cy + math.sin(t) * current
        if first:
            path.moveTo(x, y)
            first = False
        else:
            path.lineTo(x, y)
        t += step
    painter.setPen(_pen(color, max(1.4, radius * 0.09)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.restore()


def draw_cat(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    fill: str = "#F6C88A",
    line: str = "#8A5A3B",
) -> None:
    """橘色小猫贴纸。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = _pen(line, max(1.6, size * 0.12))
    painter.setPen(pen)
    painter.setBrush(QBrush(QColor(fill)))

    ears = QPainterPath()
    ears.moveTo(cx - size * 0.72, cy - size * 0.28)
    ears.lineTo(cx - size * 0.84, cy - size * 0.98)
    ears.lineTo(cx - size * 0.12, cy - size * 0.58)
    ears.closeSubpath()
    ears.moveTo(cx + size * 0.72, cy - size * 0.28)
    ears.lineTo(cx + size * 0.84, cy - size * 0.98)
    ears.lineTo(cx + size * 0.12, cy - size * 0.58)
    ears.closeSubpath()
    painter.drawPath(ears)
    painter.drawEllipse(QPointF(cx, cy), size * 0.82, size * 0.7)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(line)))
    painter.drawEllipse(QPointF(cx - size * 0.3, cy - size * 0.02), size * 0.09, size * 0.11)
    painter.drawEllipse(QPointF(cx + size * 0.3, cy - size * 0.02), size * 0.09, size * 0.11)

    blush = QColor("#E98B7A")
    blush.setAlpha(120)
    painter.setBrush(QBrush(blush))
    painter.drawEllipse(QPointF(cx - size * 0.48, cy + size * 0.22), size * 0.13, size * 0.08)
    painter.drawEllipse(QPointF(cx + size * 0.48, cy + size * 0.22), size * 0.13, size * 0.08)

    painter.setPen(_pen(line, max(1.2, size * 0.08)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(
        QRectF(cx - size * 0.18, cy + size * 0.1, size * 0.36, size * 0.26), 200 * 16, 140 * 16
    )
    for side in (-1, 1):
        for dy in (-0.08, 0.14):
            painter.drawLine(
                QPointF(cx + side * size * 0.5, cy + size * dy),
                QPointF(cx + side * size * 1.02, cy + size * (dy - 0.06)),
            )
    painter.restore()


def draw_fish(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    fill: str = "#A9CBF2",
    line: str = "#3E5FA8",
) -> None:
    """小蓝鱼贴纸。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_pen(line, max(1.5, size * 0.11)))
    painter.setBrush(QBrush(QColor(fill)))
    painter.drawEllipse(QPointF(cx - size * 0.1, cy), size * 0.72, size * 0.46)

    tail = QPainterPath()
    tail.moveTo(cx + size * 0.5, cy)
    tail.lineTo(cx + size * 0.95, cy - size * 0.34)
    tail.lineTo(cx + size * 0.95, cy + size * 0.34)
    tail.closeSubpath()
    painter.drawPath(tail)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(line)))
    painter.drawEllipse(QPointF(cx - size * 0.5, cy - size * 0.08), size * 0.07, size * 0.07)
    painter.setPen(_pen(line, max(1.0, size * 0.07)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for dx in (0.02, 0.28):
        painter.drawArc(
            QRectF(cx - size * 0.25 + size * dx, cy - size * 0.3, size * 0.34, size * 0.6),
            -70 * 16,
            140 * 16,
        )
    painter.restore()


def draw_rice(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    fill: str = "#FFFDF6",
    line: str = "#8A7A66",
) -> None:
    """饭团贴纸。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_pen(line, max(1.5, size * 0.1)))
    painter.setBrush(QBrush(QColor(fill)))
    body = QPainterPath()
    body.moveTo(cx, cy - size * 0.86)
    body.quadTo(cx + size * 0.92, cy - size * 0.1, cx + size * 0.66, cy + size * 0.6)
    body.lineTo(cx - size * 0.66, cy + size * 0.6)
    body.quadTo(cx - size * 0.92, cy - size * 0.1, cx, cy - size * 0.86)
    body.closeSubpath()
    painter.drawPath(body)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor("#4F6B4A")))
    painter.drawRoundedRect(
        QRectF(cx - size * 0.28, cy + size * 0.12, size * 0.56, size * 0.48),
        size * 0.1,
        size * 0.1,
    )
    painter.setBrush(QBrush(QColor(line)))
    painter.drawEllipse(QPointF(cx - size * 0.22, cy - size * 0.12), size * 0.06, size * 0.07)
    painter.drawEllipse(QPointF(cx + size * 0.22, cy - size * 0.12), size * 0.06, size * 0.07)
    painter.restore()


def draw_cloud(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    fill: str = "#EAF4FF",
    line: str = "#7EA6D6",
) -> None:
    """云朵贴纸。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_pen(line, max(1.4, size * 0.1)))
    painter.setBrush(QBrush(QColor(fill)))
    path = QPainterPath()
    path.addEllipse(QPointF(cx - size * 0.5, cy + size * 0.1), size * 0.42, size * 0.36)
    path.addEllipse(QPointF(cx + size * 0.5, cy + size * 0.12), size * 0.4, size * 0.34)
    path.addEllipse(QPointF(cx, cy - size * 0.22), size * 0.56, size * 0.48)
    painter.drawPath(path.simplified())
    painter.restore()


def draw_rainbow(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
) -> None:
    """小彩虹贴纸。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(
        QPen(
            QColor("#E2554A"),
            max(2.4, size * 0.2),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    rect = QRectF(cx - size, cy - size * 0.62, size * 2, size * 1.24)
    painter.drawArc(rect, 20 * 16, 140 * 16)
    painter.setPen(
        QPen(
            QColor("#E9B24C"),
            max(2.4, size * 0.2),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    rect2 = rect.adjusted(size * 0.22, size * 0.22, -size * 0.22, -size * 0.22)
    painter.drawArc(rect2, 20 * 16, 140 * 16)
    painter.restore()


def draw_candy(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    fill: str = "#F7B6C8",
    line: str = "#B45E86",
) -> None:
    """糖果贴纸。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_pen(line, max(1.4, size * 0.1)))
    painter.setBrush(QBrush(QColor(fill)))
    painter.drawEllipse(QPointF(cx, cy), size * 0.56, size * 0.56)
    for side in (-1, 1):
        wrap = QPainterPath()
        wrap.moveTo(cx + side * size * 0.5, cy - size * 0.2)
        wrap.lineTo(cx + side * size * 0.98, cy - size * 0.4)
        wrap.lineTo(cx + side * size * 0.92, cy)
        wrap.lineTo(cx + side * size * 0.98, cy + size * 0.4)
        wrap.lineTo(cx + side * size * 0.5, cy + size * 0.2)
        wrap.closeSubpath()
        painter.drawPath(wrap)
    painter.setPen(
        QPen(
            QColor("#FFFFFF"),
            max(1.4, size * 0.1),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(
        QRectF(cx - size * 0.34, cy - size * 0.34, size * 0.68, size * 0.68),
        30 * 16,
        220 * 16,
    )
    painter.restore()


def draw_tape(
    painter: QPainter,
    cx: float,
    cy: float,
    size: float,
    style: str = "stripe",
) -> None:
    """和纸胶带贴纸：斜纹 / 波浪 / 虚线三种。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(cx, cy)
    painter.rotate(-9)
    rect = QRectF(-size * 1.5, -size * 0.42, size * 3.0, size * 0.84)
    if style == "wave":
        base, accent = "#CFE6DA", "#5C8F76"
    elif style == "dash":
        base, accent = "#FBE3B8", "#B98A3E"
    else:
        base, accent = "#F7CFD8", "#C4708D"

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(base)))
    painter.drawRect(rect)

    color = QColor(accent)
    color.setAlpha(150)
    painter.setPen(QPen(color, max(1.2, size * 0.08)))
    if style == "wave":
        path = QPainterPath()
        step = size * 0.32
        x = rect.left()
        path.moveTo(x, 0)
        while x < rect.right():
            path.quadTo(x + step / 2, -step * 0.42, x + step, 0)
            x += step
        painter.drawPath(path)
    elif style == "dash":
        for y in (-size * 0.24, size * 0.24):
            draw_stitches(
                painter,
                rect.left() + 4,
                y,
                rect.right() - 4,
                y,
                color=accent,
                step=size * 0.3,
                length=size * 0.16,
                width=max(1.0, size * 0.06),
            )
    else:
        x = rect.left() - rect.height()
        while x < rect.right():
            painter.drawLine(
                QPointF(x, rect.top()),
                QPointF(x + rect.height(), rect.bottom()),
            )
            x += size * 0.36
    painter.restore()


# ── 手绘线条与缝线 ───────────────────────────────────────


def draw_wobbly_line(
    painter: QPainter,
    points: list[QPointF],
    color: str = DOODLE_PALETTE["ink"],
    width: float = 2.0,
    amplitude: float = 1.2,
    step: float = 24.0,
    closed: bool = False,
    seed: int = 0,
) -> None:
    """沿折线走一遍并加随机抖动，得到手画不直的线。"""
    if len(points) < 2:
        return
    rng = random.Random(seed)
    dense: list[QPointF] = []
    count = len(points) if closed else len(points) - 1
    for index in range(count):
        start = points[index]
        end = points[(index + 1) % len(points)]
        distance = math.hypot(end.x() - start.x(), end.y() - start.y())
        segments = max(1, int(round(distance / max(2.0, step))))
        for part in range(segments):
            t = part / segments
            dense.append(
                QPointF(
                    start.x() + (end.x() - start.x()) * t + (rng.random() * 2 - 1) * amplitude,
                    start.y() + (end.y() - start.y()) * t + (rng.random() * 2 - 1) * amplitude,
                )
            )
    if not closed:
        dense.append(
            QPointF(
                points[-1].x() + (rng.random() * 2 - 1) * amplitude,
                points[-1].y() + (rng.random() * 2 - 1) * amplitude,
            )
        )

    if closed:
        path = _smooth_closed(dense)
    else:
        path = QPainterPath(dense[0])
        for index in range(1, len(dense)):
            path.lineTo(dense[index])

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_pen(color, width))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.restore()


def draw_wobbly_rect(
    painter: QPainter,
    rect: QRectF,
    color: str = DOODLE_PALETTE["ink"],
    width: float = 2.0,
    amplitude: float = 1.2,
    seed: int = 0,
) -> None:
    draw_wobbly_line(
        painter,
        [
            QPointF(rect.left(), rect.top()),
            QPointF(rect.right(), rect.top()),
            QPointF(rect.right(), rect.bottom()),
            QPointF(rect.left(), rect.bottom()),
        ],
        color=color,
        width=width,
        amplitude=amplitude,
        closed=True,
        seed=seed,
    )


def draw_stitches(
    painter: QPainter,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    color: str = DOODLE_PALETTE["ink"],
    step: float = 12.0,
    length: float = 8.0,
    width: float = 2.0,
    seed: int = 0,
) -> None:
    """虚线缝线，用于票根、便签边缘。"""
    distance = math.hypot(x2 - x1, y2 - y1)
    if distance < 1:
        return
    ux, uy = (x2 - x1) / distance, (y2 - y1) / distance
    nx, ny = -uy, ux
    rng = random.Random(seed)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_pen(color, width))
    offset = step / 2
    while offset < distance:
        cx = x1 + ux * offset
        cy = y1 + uy * offset
        half = length * (0.85 + rng.random() * 0.3) / 2
        painter.drawLine(
            QPointF(cx - nx * half + (rng.random() * 2 - 1) * 0.8,
                    cy - ny * half + (rng.random() * 2 - 1) * 0.8),
            QPointF(cx + nx * half + (rng.random() * 2 - 1) * 0.8,
                    cy + ny * half + (rng.random() * 2 - 1) * 0.8),
        )
        offset += step
    painter.restore()


# ── 图案纸与颗粒 ─────────────────────────────────────────


def draw_pattern(
    painter: QPainter,
    rect: QRectF,
    kind: str = "gingham",
    base: str = PAPER,
    accent: str = DOODLE_PALETTE["gold"],
    cell: float = 16.0,
    alpha: int = 76,
) -> None:
    """格纹 / 圆点 / 星星纸纹，铺满给定矩形。"""
    if kind not in PATTERN_KINDS:
        raise ValueError(f"未知图案：{kind}，可选 {', '.join(PATTERN_KINDS)}")
    cell = max(4.0, cell)
    color = QColor(accent)
    color.setAlpha(alpha)

    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setClipRect(rect)
    painter.fillRect(rect, QBrush(QColor(base)))

    if kind == "gingham":
        painter.setBrush(QBrush(color))
        x = rect.left()
        while x < rect.right():
            painter.drawRect(QRectF(x, rect.top(), cell, rect.height()))
            x += cell * 2
        y = rect.top()
        while y < rect.bottom():
            painter.drawRect(QRectF(rect.left(), y, rect.width(), cell))
            y += cell * 2
    elif kind == "dots":
        painter.setBrush(QBrush(color))
        row = 0
        y = rect.top() + cell / 2
        while y < rect.bottom() + cell:
            x = rect.left() + (cell if row % 2 else cell / 2)
            while x < rect.right() + cell:
                painter.drawEllipse(QPointF(x, y), cell * 0.12, cell * 0.12)
                x += cell
            y += cell
            row += 1
    else:
        painter.setBrush(QBrush(color))
        row = 0
        y = rect.top() + cell / 2
        while y < rect.bottom() + cell:
            x = rect.left() + (cell if row % 2 else cell / 2)
            while x < rect.right() + cell:
                painter.drawPath(star_path(x, y, cell * 0.2, seed=row))
                x += cell
            y += cell
            row += 1
    painter.restore()


def draw_speckle(
    painter: QPainter,
    rect: QRectF,
    color: str = "#000000",
    density: float = 0.12,
    max_alpha: int = 60,
    seed: int = 0,
) -> None:
    """蜡笔颗粒：随机小点，叠在图形上增加纸质感。"""
    rng = random.Random(seed)
    count = int(rect.width() * rect.height() * density / 40)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setClipRect(rect)
    for _ in range(max(0, count)):
        dot = QColor(color)
        dot.setAlpha(rng.randint(12, max_alpha))
        painter.setBrush(QBrush(dot))
        x = rect.left() + rng.random() * rect.width()
        y = rect.top() + rng.random() * rect.height()
        painter.drawEllipse(QPointF(x, y), rng.uniform(0.4, 1.4), rng.uniform(0.4, 1.4))
    painter.restore()


# ── 贴纸分发 ─────────────────────────────────────────────


def draw_doodle(
    painter: QPainter,
    kind: str,
    cx: float,
    cy: float,
    size: float,
    seed: int = 0,
) -> None:
    """按名字画一个贴纸：heart / star / flower / bow / swirl。"""
    if kind == "heart":
        draw_heart(painter, cx, cy, size)
    elif kind == "star":
        draw_star(painter, cx, cy, size, seed=seed)
    elif kind == "flower":
        draw_flower(painter, cx, cy, size, rotation=seed * 0.13)
    elif kind == "bow":
        draw_bow(painter, cx, cy, size)
    elif kind == "swirl":
        draw_swirl(painter, cx, cy, size)
    elif kind == "cat":
        draw_cat(painter, cx, cy, size)
    elif kind == "fish":
        draw_fish(painter, cx, cy, size)
    elif kind == "rice":
        draw_rice(painter, cx, cy, size)
    elif kind == "cloud":
        draw_cloud(painter, cx, cy, size)
    elif kind == "rainbow":
        draw_rainbow(painter, cx, cy, size)
    elif kind == "candy":
        draw_candy(painter, cx, cy, size)
    elif kind in ("tape_stripe", "tape_wave", "tape_dash"):
        draw_tape(painter, cx, cy, size, style=kind.split("_", 1)[1])
    else:
        raise ValueError(f"未知贴纸：{kind}，可选 {', '.join(DOODLE_KINDS)}")


def doodle_pixmap(kind: str, size: int = 64, scale: int = 2, seed: int = 0) -> QPixmap:
    """把贴纸渲染成透明底 QPixmap，可直接做按钮图标。"""
    image = QImage(
        max(1, size * scale),
        max(1, size * scale),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    draw_doodle(painter, kind, size / 2, size / 2, size * 0.34, seed=seed)
    painter.end()
    return QPixmap.fromImage(image)


def draw_stamp(
    painter: QPainter, kind: str, cx: float, cy: float, radius: float
) -> None:
    """画一枚橡皮印章：双圈 + 中文 + 小星，带一点缺墨斑驳。"""
    if kind not in STAMP_LABELS:
        raise ValueError(f"未知印章：{kind}，可选 {', '.join(STAMP_KINDS)}")
    label = STAMP_LABELS[kind]
    ink = QColor(_STAMP_COLORS[kind])
    ink.setAlpha(212)

    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # 外圈错开一点再描一遍，模拟橡皮章压下去墨色不匀
        painter.setPen(
            QPen(
                ink,
                max(2.0, radius * 0.065),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawEllipse(QPointF(cx, cy), radius * 0.94, radius * 0.94)
        faded = QColor(ink)
        faded.setAlpha(120)
        painter.setPen(QPen(faded, max(1.0, radius * 0.03)))
        painter.drawEllipse(
            QPointF(cx + radius * 0.012, cy + radius * 0.01),
            radius * 0.955,
            radius * 0.955,
        )
        painter.setPen(QPen(ink, max(1.0, radius * 0.022)))
        painter.drawEllipse(QPointF(cx, cy), radius * 0.78, radius * 0.78)

        # 中间的字
        font = QFont()
        font.setFamilies(["KaiTi", "STKaiti", "Microsoft YaHei"])
        font.setPixelSize(max(10, int(radius * (0.62 if len(label) <= 2 else 0.46))))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(ink)
        painter.drawText(
            QRectF(cx - radius * 0.72, cy - radius * 0.5, radius * 1.44, radius),
            Qt.AlignmentFlag.AlignCenter,
            label,
        )

        # 字上下的小星
        half = radius * 0.075
        for y, factor in ((cy - radius * 0.61, 1.0), (cy + radius * 0.61, 0.78)):
            path = QPainterPath()
            path.moveTo(cx, y - half * factor)
            path.quadTo(cx + half * factor * 0.24, y - half * factor * 0.24,
                        cx + half * factor, y)
            path.quadTo(cx + half * factor * 0.24, y + half * factor * 0.24,
                        cx, y + half * factor)
            path.quadTo(cx - half * factor * 0.24, y + half * factor * 0.24,
                        cx - half * factor, y)
            path.quadTo(cx - half * factor * 0.24, y - half * factor * 0.24,
                        cx, y - half * factor)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            painter.drawPath(path)

        # 缺墨的小斑点：固定种子，每次渲染一致
        rnd = random.Random(sum(ord(ch) for ch in kind) * 131 + 7)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        for _ in range(int(radius * 1.8)):
            angle = rnd.uniform(0.0, math.tau)
            dist = radius * math.sqrt(rnd.uniform(0.02, 0.98))
            painter.drawEllipse(
                QPointF(cx + math.cos(angle) * dist, cy + math.sin(angle) * dist),
                rnd.uniform(0.3, 1.0),
                rnd.uniform(0.3, 1.0),
            )
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    finally:
        painter.restore()


def stamp_pixmap(kind: str, size: int = 160, scale: int = 2) -> QPixmap:
    """把手账印章渲染成透明底 QPixmap。"""
    image = QImage(
        max(1, size * scale),
        max(1, size * scale),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.scale(scale, scale)
        draw_stamp(painter, kind, size / 2, size / 2, size / 2 - 4)
    finally:
        painter.end()
    return QPixmap.fromImage(image)
