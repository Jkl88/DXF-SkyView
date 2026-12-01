"""Анализ топологии чертежа: замкнутые контуры, заливка с вычетом отверстий и наложения.

Наложением считается только реальное пересечение или совпадение участков
геометрии разных объектов (или самопересечение одного контура). Стыки в
вершинах, касания и вложенные контуры (отверстия) наложением не являются.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainterPath, QPolygonF

_MAX_GRID_CELLS_PER_SEGMENT = 64
_MAX_GRID_DIM = 512

Point = tuple[float, float]


@dataclass
class Topology:
    """Результат анализа: что заливать и что подсветить красным."""

    fill_path: QPainterPath = field(default_factory=QPainterPath)
    overlap_segments: list[tuple[QPointF, QPointF]] = field(default_factory=list)
    overlap_points: list[QPointF] = field(default_factory=list)
    overlap_handles: set[str] = field(default_factory=set)
    bounds: QRectF = field(default_factory=QRectF)

    @property
    def has_overlaps(self) -> bool:
        return bool(self.overlap_segments or self.overlap_points)


@dataclass
class _Subpath:
    sid: int
    handle: str
    points: list[Point]
    closed: bool


@dataclass
class _Seg:
    ax: float
    ay: float
    bx: float
    by: float
    sid: int
    index: int
    count: int
    closed: bool
    handle: str


def _dist(ax: float, ay: float, bx: float, by: float) -> float:
    return math.hypot(ax - bx, ay - by)


def _records_bounds(records) -> QRectF:
    bounds = QRectF()
    for rec in records:
        if rec.path is None or rec.path.isEmpty():
            continue
        rect = rec.path.boundingRect()
        bounds = rect if bounds.isNull() else bounds.united(rect)
    return bounds


def _extract_subpaths(records, tol: float) -> list[_Subpath]:
    """Разбить пути записей на подпути в координатах сцены."""
    subpaths: list[_Subpath] = []
    sid = 0
    for rec in records:
        if rec.path is None or rec.path.isEmpty():
            continue
        for poly in rec.path.toSubpathPolygons():
            pts: list[Point] = []
            for p in poly:
                xy = (p.x(), p.y())
                if pts and _dist(pts[-1][0], pts[-1][1], xy[0], xy[1]) <= tol:
                    continue
                pts.append(xy)
            closed = len(pts) >= 3 and (
                poly.isClosed() or _dist(pts[0][0], pts[0][1], pts[-1][0], pts[-1][1]) <= tol
            )
            if closed:
                pts = pts[:-1]  # замыкающая точка совпадает с первой
            if len(pts) < 2 or (closed and len(pts) < 3):
                continue
            subpaths.append(_Subpath(sid, rec.handle, pts, closed))
            sid += 1
    return subpaths


def _chain_open_pieces(pieces: list[_Subpath], tol: float) -> list[list[Point]]:
    """Собрать замкнутые контуры из открытых кусков (линии и дуги, идущие встык)."""
    cell = max(tol * 4.0, 1e-9)
    index: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def key(x: float, y: float) -> tuple[int, int]:
        return (math.floor(x / cell), math.floor(y / cell))

    for i, piece in enumerate(pieces):
        for end, pt in ((0, piece.points[0]), (1, piece.points[-1])):
            index.setdefault(key(*pt), []).append((i, end))

    def near(x: float, y: float) -> list[tuple[int, int]]:
        cx, cy = key(x, y)
        found: list[tuple[int, int]] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i, end in index.get((cx + dx, cy + dy), ()):
                    pts = pieces[i].points
                    pt = pts[0] if end == 0 else pts[-1]
                    if _dist(x, y, pt[0], pt[1]) <= tol:
                        found.append((i, end))
        return found

    used = [False] * len(pieces)
    loops: list[list[Point]] = []
    for start in range(len(pieces)):
        if used[start]:
            continue
        used[start] = True
        members = [start]
        chain = list(pieces[start].points)
        head = chain[0]
        closed = False
        while True:
            cur = chain[-1]
            if len(members) >= 2 and _dist(cur[0], cur[1], head[0], head[1]) <= tol:
                closed = True
                break
            candidates = [(i, e) for i, e in near(*cur) if not used[i]]
            if len(candidates) != 1:
                break  # обрыв или неоднозначное соединение — контур не замкнут
            i, end = candidates[0]
            used[i] = True
            members.append(i)
            pts = pieces[i].points if end == 0 else list(reversed(pieces[i].points))
            chain.extend(pts[1:])
        if closed:
            loops.append(chain[:-1])
        else:
            for i in members[1:]:
                used[i] = False  # куски могут войти в другой контур
    return loops


def _side(seg: _Seg, x: float, y: float) -> float:
    """Знаковое расстояние точки до прямой сегмента (для проверки сторон)."""
    rx, ry = seg.bx - seg.ax, seg.by - seg.ay
    rl = math.hypot(rx, ry)
    return (rx * (y - seg.ay) - ry * (x - seg.ax)) / rl


def _overlap_segment(a: _Seg, b: _Seg, tol: float) -> tuple[QPointF, QPointF] | None:
    """Общий участок двух параллельных и совпадающих по прямой сегментов."""
    rx, ry = a.bx - a.ax, a.by - a.ay
    rl = math.hypot(rx, ry)
    if rl <= tol:
        return None
    if abs(_side(a, b.ax, b.ay)) > tol or abs(_side(a, b.bx, b.by)) > tol:
        return None
    t0 = ((b.ax - a.ax) * rx + (b.ay - a.ay) * ry) / (rl * rl)
    t1 = ((b.bx - a.ax) * rx + (b.by - a.ay) * ry) / (rl * rl)
    lo = max(0.0, min(t0, t1))
    hi = min(1.0, max(t0, t1))
    if (hi - lo) * rl <= tol:
        return None
    return (
        QPointF(a.ax + lo * rx, a.ay + lo * ry),
        QPointF(a.ax + hi * rx, a.ay + hi * ry),
    )


def _hit(a: _Seg, b: _Seg, tol: float):
    """Пересечение непараллельных сегментов: (t, u, точка) в допусках по концам."""
    rx, ry = a.bx - a.ax, a.by - a.ay
    sx, sy = b.bx - b.ax, b.by - b.ay
    rl = math.hypot(rx, ry)
    sl = math.hypot(sx, sy)
    if rl <= tol or sl <= tol:
        return None
    denom = rx * sy - ry * sx
    if abs(denom) <= 1e-10 * rl * sl:
        return None
    qpx, qpy = b.ax - a.ax, b.ay - a.ay
    t = (qpx * sy - qpy * sx) / denom
    u = (qpx * ry - qpy * rx) / denom
    mt, mu = tol / rl, tol / sl
    if not (-mt <= t <= 1.0 + mt and -mu <= u <= 1.0 + mu):
        return None
    return t, u, QPointF(a.ax + t * rx, a.ay + t * ry)


def _adjacent(a: _Seg, b: _Seg) -> bool:
    """Соседние сегменты одного подпути не считаются наложением."""
    if a.sid != b.sid:
        return False
    d = abs(a.index - b.index)
    return d <= 1 or (a.closed and d == a.count - 1)


def _find_overlaps(segs: list[_Seg], tol: float, topo: Topology) -> None:
    if len(segs) < 2:
        return
    minx = min(min(s.ax, s.bx) for s in segs)
    miny = min(min(s.ay, s.by) for s in segs)
    maxx = max(max(s.ax, s.bx) for s in segs)
    maxy = max(max(s.ay, s.by) for s in segs)
    span = max(maxx - minx, maxy - miny, tol)
    dim = max(1, min(_MAX_GRID_DIM, int(math.sqrt(len(segs)) * 2)))
    cell = span / dim

    boxes: list[tuple[int, int, int, int]] = []
    grid: dict[tuple[int, int], list[int]] = {}
    big: list[int] = []
    for i, s in enumerate(segs):
        x0 = math.floor((min(s.ax, s.bx) - minx - tol) / cell)
        x1 = math.floor((max(s.ax, s.bx) - minx + tol) / cell)
        y0 = math.floor((min(s.ay, s.by) - miny - tol) / cell)
        y1 = math.floor((max(s.ay, s.by) - miny + tol) / cell)
        boxes.append((x0, x1, y0, y1))
        if (x1 - x0 + 1) * (y1 - y0 + 1) > _MAX_GRID_CELLS_PER_SEGMENT:
            big.append(i)
            continue
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                grid.setdefault((cx, cy), []).append(i)

    order = {(s.sid, s.index): i for i, s in enumerate(segs)}
    crossed_keys: set[tuple[int, int]] = set()
    key_step = max(tol * 10.0, 1e-9)

    def boxes_touch(i: int, j: int) -> bool:
        bi, bj = boxes[i], boxes[j]
        return not (bi[1] < bj[0] or bj[1] < bi[0] or bi[3] < bj[2] or bj[3] < bi[2])

    def neighbour(i: int, end: int) -> int | None:
        """Соседний сегменте того же подпути в точке конца end (0 — начало, 1 — конец)."""
        s = segs[i]
        k = s.index - 1 if end == 0 else s.index + 1
        if k < 0 or k >= s.count:
            if not s.closed:
                return None
            k %= s.count
        return order.get((s.sid, k))

    def through(line_idx: int, seg_idx: int, end: int) -> bool:
        """Подпути seg касается прямой line в конце end и проходит через неё насквозь
        (соседний сегмент в той же вершине уходит на другую сторону прямой)."""
        nb = neighbour(seg_idx, end)
        if nb is None:
            return False
        line = segs[line_idx]
        seg = segs[seg_idx]
        nbr = segs[nb]
        far_seg = (seg.bx, seg.by) if end == 0 else (seg.ax, seg.ay)
        far_nbr = (nbr.ax, nbr.ay) if end == 0 else (nbr.bx, nbr.by)
        d1 = _side(line, *far_seg)
        d2 = _side(line, *far_nbr)
        return abs(d1) > tol and abs(d2) > tol and d1 * d2 < 0

    def add_point(p: QPointF) -> None:
        key = (round(p.x() / key_step), round(p.y() / key_step))
        if key in crossed_keys:
            return
        crossed_keys.add(key)
        topo.overlap_points.append(p)

    def test(i: int, j: int) -> None:
        a, b = segs[i], segs[j]
        if _adjacent(a, b):
            return
        hit = _hit(a, b, tol)
        if hit is None:
            seg = _overlap_segment(a, b, tol)
            if seg is not None:
                topo.overlap_segments.append(seg)
                topo.overlap_handles.update((a.handle, b.handle))
            return
        t, u, point = hit
        mt, mu = tol / max(math.hypot(a.bx - a.ax, a.by - a.ay), tol), tol / max(
            math.hypot(b.bx - b.ax, b.by - b.ay), tol
        )
        t_int = mt < t < 1.0 - mt
        u_int = mu < u < 1.0 - mu
        crossing = False
        if t_int and u_int:
            crossing = True
        elif t_int:
            # конец b лежит на a: считаем пересечением только сквозной проход через вершину
            crossing = through(i, j, 0 if u <= 0.5 else 1)
        elif u_int:
            crossing = through(j, i, 0 if t <= 0.5 else 1)
        if crossing:
            add_point(point)
            topo.overlap_handles.update((a.handle, b.handle))

    # Пара сравнивается только в канонической ячейке — так пары не повторяются.
    for (cx, cy), members in grid.items():
        for p, i in enumerate(members):
            bi = boxes[i]
            for j in members[p + 1 :]:
                bj = boxes[j]
                if cx != max(bi[0], bj[0]) or cy != max(bi[2], bj[2]):
                    continue
                if boxes_touch(i, j):
                    test(i, j)

    # Длинные сегменты не разбиты по сетке — сравниваем их со всеми.
    big_set = set(big)
    for i in big:
        for j in range(len(segs)):
            if j == i or (j in big_set and j < i):
                continue
            if boxes_touch(i, j):
                test(i, j)


_CLOSURE_REL_TOL = 1e-4  # допуск совпадения концов — доля от размера чертежа


def find_open_ends(records) -> list[QPointF]:
    """Концы разомкнутых контуров: точки, к которым не примыкает другой конец.

    Замкнутые объекты (окружности, замкнутые полилинии) не проверяются.
    Допуск — 1e-4 размера чертежа, чтобы не считать обрывом стыки с погрешностью.
    """
    if not records:
        return []
    bounds = _records_bounds(records)
    diag = math.hypot(bounds.width(), bounds.height())
    tol = max(diag * _CLOSURE_REL_TOL, 1e-9)

    ends: list[Point] = []
    for sp in _extract_subpaths(records, 1e-9):
        if not sp.closed:
            ends.append(sp.points[0])
            ends.append(sp.points[-1])

    cell = max(tol * 2.0, 1e-9)
    grid: dict[tuple[int, int], list[int]] = {}
    for k, (x, y) in enumerate(ends):
        grid.setdefault((math.floor(x / cell), math.floor(y / cell)), []).append(k)

    open_ends: list[QPointF] = []
    for k, (x, y) in enumerate(ends):
        cx, cy = math.floor(x / cell), math.floor(y / cell)
        matched = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((cx + dx, cy + dy), ()):
                    if j != k and _dist(x, y, ends[j][0], ends[j][1]) <= tol:
                        matched = True
                        break
                if matched:
                    break
            if matched:
                break
        if not matched:
            open_ends.append(QPointF(x, y))
    return open_ends


def _signed_area(pts: list[Point]) -> float:
    total = 0.0
    n = len(pts)
    for k in range(n):
        x1, y1 = pts[k]
        x2, y2 = pts[(k + 1) % n]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def _build_fill_path(polys: list[list[Point]]) -> QPainterPath:
    """Заливка контуров с вычетом отверстий.

    Контуры на чётной глубине вложенности — детали (положительная ориентация),
    на нечётной — отверстия (отрицательная). Ненулевое правило заливки тогда
    вычитает отверстия, а участки двух перекрывающихся деталей остаются залитыми.
    """
    valid = [pts for pts in polys if len(pts) >= 3]
    qpolys = [QPolygonF([QPointF(x, y) for x, y in pts]) for pts in valid]
    boxes = [q.boundingRect() for q in qpolys]

    # Сетка по bbox контуров: для точки проверяем только кандидатов из её ячейки.
    if boxes:
        minx = min(b.left() for b in boxes)
        miny = min(b.top() for b in boxes)
        maxx = max(b.right() for b in boxes)
        maxy = max(b.bottom() for b in boxes)
        span = max(maxx - minx, maxy - miny, 1e-9)
        dim = max(1, min(_MAX_GRID_DIM, int(math.sqrt(len(boxes)))))
        cell = span / dim
    grid: dict[tuple[int, int], list[int]] = {}
    for j, b in enumerate(boxes):
        x0 = math.floor((b.left() - minx) / cell)
        x1 = math.floor((b.right() - minx) / cell)
        y0 = math.floor((b.top() - miny) / cell)
        y1 = math.floor((b.bottom() - miny) / cell)
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                grid.setdefault((cx, cy), []).append(j)

    fill = QPainterPath()
    fill.setFillRule(Qt.FillRule.WindingFill)
    for k, pts in enumerate(valid):
        probe = QPointF((pts[0][0] + pts[1][0]) / 2.0, (pts[0][1] + pts[1][1]) / 2.0)
        depth = 0
        cell_key = (
            math.floor((probe.x() - minx) / cell),
            math.floor((probe.y() - miny) / cell),
        )
        for j in grid.get(cell_key, ()):
            if j != k and boxes[j].contains(probe) and qpolys[j].containsPoint(
                probe, Qt.FillRule.OddEvenFill
            ):
                depth += 1
        want_positive = depth % 2 == 0
        if (_signed_area(pts) > 0) != want_positive:
            pts = list(reversed(pts))
        fill.addPolygon(QPolygonF([QPointF(x, y) for x, y in pts]))
        fill.closeSubpath()
    return fill


def analyze_topology(records) -> Topology:
    """Посчитать заливку замкнутых деталей и наложения контуров."""
    topo = Topology()
    if not records:
        return topo

    bounds = _records_bounds(records)
    topo.bounds = bounds
    diag = math.hypot(bounds.width(), bounds.height())
    tol = max(diag * 1e-6, 1e-9)

    subpaths = _extract_subpaths(records, tol)

    closed_polys: list[list[Point]] = [sp.points for sp in subpaths if sp.closed]
    open_pieces = [sp for sp in subpaths if not sp.closed]
    closed_polys.extend(_chain_open_pieces(open_pieces, tol))

    topo.fill_path = _build_fill_path(closed_polys)

    segs: list[_Seg] = []
    for sp in subpaths:
        pts = sp.points
        count = len(pts) if sp.closed else len(pts) - 1
        for k in range(count):
            a = pts[k]
            b = pts[(k + 1) % len(pts)]
            segs.append(_Seg(a[0], a[1], b[0], b[1], sp.sid, k, count, sp.closed, sp.handle))
    _find_overlaps(segs, tol, topo)
    return topo
