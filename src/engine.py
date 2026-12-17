"""文字 -> 单线笔画 -> G 代码 的核心引擎。"""
from __future__ import annotations

import gzip
import json
import math
import os
import random
import re
from dataclasses import dataclass, field

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

# 汉字笔画数据坐标系：1024 单位 = 1 em，y 轴向上，基线 y=0
HANZI_EM = 1024.0
HANZI_TOP = 0.88  # 汉字字形顶部相对 em 的大致比例
HANZI_ADVANCE = 0.90  # 汉字横向步进基准（em 的倍数，对应字高 50%）
HANZI_ADVANCE_SLOPE = 0.0027  # 字高每增大 1%，横向步进收紧的量（70%→约 0.846，100%→0.765），让大字号的绝对字间空隙不随字号变大


def hanzi_advance_factor(font_pct: float) -> float:
    """汉字横向步进系数：字越大自动越紧凑，避免大字号时字距显宽。"""
    return max(0.75, min(0.94, HANZI_ADVANCE - HANZI_ADVANCE_SLOPE * (font_pct - 50.0)))

# Hershey Simplex：大写字母高 21 单位，下伸 7 单位，按 28 单位 = 1 em 缩放
HERSHEY_EM = 28.0
HERSHEY_CAP = 21.0 / HERSHEY_EM

# 汉字笔画数据不含全角标点，映射到 Hershey 的单线标点
PUNCT_FALLBACK = {
    "，": ",", "。": ".", "！": "!", "？": "?", "；": ";", "：": ":",
    "、": ",", "（": "(", "）": ")", "【": "[", "】": "]", "《": "<",
    "》": ">", "“": '"', "”": '"', "‘": "'", "’": "'", "—": "-",
    "…": "...", "·": ".", "～": "~", "￥": "$",
}


def _load_medians(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        raw = json.load(f)
    return {
        ch: [[(float(x), float(y)) for x, y in stroke] for stroke in strokes]
        for ch, strokes in raw.items()
    }


def _load_hershey(path):
    glyphs = {}
    with open(path, encoding="latin-1") as f:
        lines = [ln.rstrip("\r\n") for ln in f]
    for idx, ln in enumerate(lines):
        ch = chr(32 + idx)
        if ch > "~" or len(ln) < 10:
            continue
        left = ord(ln[8]) - 82
        right = ord(ln[9]) - 82
        s = ln[10:]
        paths, cur = [], []
        for i in range(0, len(s) - 1, 2):
            px, py = s[i], s[i + 1]
            if px == " " and py == "R":
                if cur:
                    paths.append(cur)
                    cur = []
                continue
            # 转为笛卡尔坐标（y 向上，基线 y=0）
            cur.append((float(ord(px) - 82), float(9 - (ord(py) - 82))))
        if cur:
            paths.append(cur)
        glyphs[ch] = (float(left), float(right), paths)
    return glyphs


class GlyphEngine:
    def __init__(self, data_dir=DATA_DIR):
        self.hanzi = _load_medians(os.path.join(data_dir, "medians.json.gz"))
        self.hershey = {"sans": _load_hershey(os.path.join(data_dir, "scripts.jhf"))}

    def has(self, ch):
        return ch in self.hanzi or ch in self.hershey["sans"]


@dataclass
class LayoutSettings:
    area_w: float = 180.0      # 书写区域宽 mm
    area_h: float = 250.0      # 书写区域高 mm
    line_h: float = 10.0       # 每行高度 mm
    font_pct: float = 80.0     # 字体占每行高度百分比
    jitter: float = 0.5        # 手写抖动强度 0~1（0 为完全工整）


@dataclass
class LayoutResult:
    strokes: list = field(default_factory=list)   # [[(x, y), ...], ...] 机器坐标 mm
    missing: set = field(default_factory=set)
    lines: int = 0
    width: float = 0.0
    height: float = 0.0
    overflow: bool = False


def layout_text_pages(engine: GlyphEngine, text: str, cfg: LayoutSettings) -> list[LayoutResult]:
    """把整段文字按书写区域排成多页；每页坐标原点都在第一行基线开头。

    单独一行的 ``---`` 强制换页（换页符 \\f 同样有效），即使当前页没写满。
    """
    pattern = re.compile(r"(?:^|\r?\n|\f)[ \t]*---[ \t]*(?:\r?\n|\f|$)")
    while True:
        new_text = pattern.sub("\f", text, count=1)
        if new_text == text:
            break
        text = new_text
    # 原点 (0,0) 在第一行文字下方的横线开头（第一行基线起点）：
    # X 向右为正，Y 向上为正，行基线在 0, -line_h, -2*line_h ...
    line_h = cfg.line_h
    max_w = max(cfg.area_w, 1.0)
    max_lines = max(1, int(cfg.area_h / line_h + 1e-6))
    fs = line_h * cfg.font_pct / 100.0       # 目标字高（视觉高度）mm
    em = fs / HANZI_TOP                      # 对应 em 大小
    hanzi_adv = hanzi_advance_factor(cfg.font_pct)
    J = max(0.0, min(1.0, cfg.jitter))
    hs = engine.hershey["sans"]

    pages = []
    page_no = 0
    strokes = []
    missing = set()
    line_no = 0
    baseline = 0.0
    line_drift = 0.0
    max_x = 0.0
    has_content = False
    rng = None
    x = 0.0

    def indent():
        return rng.uniform(0.0, 0.3) * fs * J if J > 0 else 0.0

    def begin_page(idx):
        nonlocal page_no, strokes, missing, line_no, baseline, line_drift, max_x, has_content, rng, x
        page_no = idx
        strokes = []
        missing = set()
        line_no = 0
        baseline = 0.0
        line_drift = 0.0
        max_x = 0.0
        has_content = False
        rng = random.Random(
            f"{text}|{cfg.area_w}|{cfg.area_h}|{cfg.line_h}|{cfg.font_pct}|{cfg.jitter}|{idx}"
        )
        x = indent()

    def finish_page():
        used = line_no + 1 if has_content else 0
        height = (used - 1) * line_h + fs if used else 0.0
        pages.append(
            LayoutResult(
                strokes=strokes,
                missing=set(missing),
                lines=used,
                width=max_x,
                height=height,
                overflow=False,
            )
        )

    def newline():
        nonlocal line_no, baseline, line_drift, x, has_content
        if line_no + 1 >= max_lines:
            finish_page()
            begin_page(page_no + 1)
            return
        line_no += 1
        baseline = -line_no * line_h
        line_drift = 0.0
        x = indent()

    def page_break():
        nonlocal line_no, baseline, line_drift, x, has_content
        if not has_content:
            return
        finish_page()
        begin_page(page_no + 1)

    def wrap(advance):
        if x > 0 and x + advance > max_w:
            newline()

    def emit(paths, x0, baseline0, advance):
        """把单个字的笔画按手写扰动（位置/旋转/缩放/笔画微抖/行漂移）写入 strokes。"""
        nonlocal line_drift
        if J <= 0:
            for path in paths:
                if len(path) >= 2:
                    strokes.append(path)
            return
        cx = x0 + advance * 0.5
        cy = baseline0 + fs * 0.38 + line_drift
        dx = rng.uniform(-1, 1) * 0.045 * fs * J
        dy = rng.uniform(-1, 1) * 0.035 * fs * J
        ang = math.radians(rng.uniform(-1, 1) * 2.0 * J)
        sc = 1.0 + rng.uniform(-1, 1) * 0.06 * J
        ca, sa = math.cos(ang), math.sin(ang)
        noise = 0.0025 * fs * J
        so = 0.004 * fs * J
        for path in paths:
            if len(path) < 2:
                continue
            sx = rng.uniform(-1, 1) * so
            sy = rng.uniform(-1, 1) * so
            out = []
            for px, py in path:
                ux = (px - cx) * sc
                uy = (py - cy) * sc
                rx = cx + ux * ca - uy * sa + dx + sx + rng.uniform(-1, 1) * noise
                ry = cy + ux * sa + uy * ca + dy + sy + rng.uniform(-1, 1) * noise
                out.append((rx, ry))
            strokes.append(out)
        line_drift = max(-0.03 * fs * J, min(0.03 * fs * J, line_drift + rng.uniform(-1, 1) * 0.005 * fs * J))

    begin_page(0)

    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            newline()
            continue
        if ch == "\f":
            page_break()
            continue

        spacing = 1.0 + rng.uniform(-1, 1) * 0.05 * J if J > 0 else 1.0
        if ch in engine.hanzi:
            scale = em / HANZI_EM
            advance = em * hanzi_adv * spacing
            wrap(advance)
            paths = engine.hanzi[ch]
            paths = [[(x + gx * scale, baseline + gy * scale) for gx, gy in path] for path in paths]
            emit(paths, x, baseline, advance)
            has_content = True
        elif ch in hs:
            left, right, paths = hs[ch]
            scale = em / HERSHEY_EM
            advance = (max(right - left, 1.0) * scale + em * 0.04) * spacing
            wrap(advance)
            offset = em * 0.02 - left * scale
            paths = [[(x + offset + gx * scale, baseline + gy * scale) for gx, gy in path] for path in paths]
            emit(paths, x, baseline, advance)
            has_content = True
        elif ch in PUNCT_FALLBACK and PUNCT_FALLBACK[ch] in hs:
            # 全角标点：借用 Hershey 标点并居中放在半个字宽的格子里
            mapped = PUNCT_FALLBACK[ch]
            left, right, paths = hs[mapped]
            scale = em / HERSHEY_EM
            glyph_w = max(right - left, 1.0) * scale
            advance = max(glyph_w + em * 0.1, em * 0.45) * spacing
            wrap(advance)
            offset = (advance - glyph_w) / 2 - left * scale
            paths = [[(x + offset + gx * scale, baseline + gy * scale) for gx, gy in path] for path in paths]
            emit(paths, x, baseline, advance)
            has_content = True
        else:
            if not ch.isspace():
                missing.add(ch)
                has_content = True
            advance = (em * 0.5 if not ch.isspace() else em * 0.3) * spacing
            wrap(advance)

        x += advance
        max_x = max(max_x, x)

    if has_content or line_no > 0 or not pages:
        finish_page()
    return pages


def layout_text(engine: GlyphEngine, text: str, cfg: LayoutSettings) -> LayoutResult:
    """兼容单页调用：返回第一页。"""
    pages = layout_text_pages(engine, text, cfg)
    return pages[0] if pages else LayoutResult()

@dataclass
class GcodeSettings:
    pen_up: str = "G1 Z0 F1200"    # 抬笔指令：Z 回 0，弹簧把笔抬起
    pen_down: str = "G1 Z5 F1200"  # 落笔指令：Z 正方向向下压笔（按纸面高度微调）
    draw_feed: float = 1200.0
    travel_feed: float = 4000.0
    rhythm: float = 0.0            # 运笔节奏 0~1：每条笔画速度轻微变化


def _fmt(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def park_point(lines: int, area_h: float, line_h: float) -> tuple[float, float]:
    """写完后停笔的位置：最后一行文字下方横线的开头；已是纸张最后一行则回原点。"""
    max_lines = max(1, int(area_h / line_h + 1e-6))
    if lines >= max_lines:
        return 0.0, 0.0
    return 0.0, -lines * line_h


def strokes_to_gcode(strokes, cfg: GcodeSettings, park_x: float = 0.0, park_y: float = 0.0) -> list[str]:
    pen_up = cfg.pen_up.strip()
    pen_down = cfg.pen_down.strip()
    rhythm = max(0.0, min(1.0, cfg.rhythm))
    rng = random.Random(len(strokes))
    lines = ["G21", "G90", "G94", pen_up]
    for path in strokes:
        if len(path) < 2:
            continue
        feed = cfg.draw_feed
        pd = pen_down
        if rhythm > 0:
            seg = sum(((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5 for (x1, y1), (x2, y2) in zip(path, path[1:]))
            chord = ((path[-1][0] - path[0][0]) ** 2 + (path[-1][1] - path[0][1]) ** 2) ** 0.5
            straight = chord / seg if seg > 1e-6 else 0.0
            factor = 1.0 + rhythm * (-0.08 * straight + rng.uniform(-0.08, 0.08))
            feed = cfg.draw_feed * max(0.75, min(1.10, factor))
            if "F" in pd:
                pd = re.sub(r"F[\d.]+", "F" + _fmt(feed), pd)
        x0, y0 = path[0]
        lines.append(f"G1 X{_fmt(x0)} Y{_fmt(y0)} F{_fmt(cfg.travel_feed)}")
        lines.append(pd)
        lines.append(f"G1 X{_fmt(path[1][0])} Y{_fmt(path[1][1])} F{_fmt(feed)}")
        prev_x, prev_y = path[1]
        for px, py in path[2:]:
            if abs(px - prev_x) < 1e-4 and abs(py - prev_y) < 1e-4:
                continue
            lines.append(f"G1 X{_fmt(px)} Y{_fmt(py)}")
            prev_x, prev_y = px, py
        lines.append(pen_up)
    # 写完后抬着笔停在最后一行下方横线开头（纸张最后一行则回原点）
    if strokes:
        lines.append(f"G1 X{_fmt(park_x)} Y{_fmt(park_y)} F{_fmt(cfg.travel_feed)}")
    lines.append("M2")
    return lines


def path_length(strokes) -> float:
    total = 0.0
    for path in strokes:
        for (x1, y1), (x2, y2) in zip(path, path[1:]):
            total += ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
    return total


def estimate_minutes(strokes, cfg: GcodeSettings) -> float:
    length = path_length(strokes)
    draw = length / max(cfg.draw_feed, 1.0) if cfg.draw_feed > 0 else 0.0
    # 每次抬落笔约 0.3 秒，空移距离粗估
    travel = 0.0
    last = None
    for path in strokes:
        if len(path) < 2:
            continue
        if last is not None:
            travel += ((path[0][0] - last[0]) ** 2 + (path[0][1] - last[1]) ** 2) ** 0.5
        last = path[-1]
    travel_min = travel / max(cfg.travel_feed, 1.0) if cfg.travel_feed > 0 else 0.0
    pen_min = len(strokes) * 0.15 / 60.0  # 每次抬落笔约 0.15 秒
    return draw + travel_min + pen_min
