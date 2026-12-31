"""選択画面の枠の動きと色の計算。Beat.swift の移植。"""
import math

from .gestures import GAP


def ease(u):
    return u * u * (3 - 2 * u)


def luminance(rgb):
    def linear(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return sum(w * linear((rgb >> s & 255) / 255) for w, s in ((0.2126, 16), (0.7152, 8), (0.0722, 0)))


def highlight(windows, elapsed, selected, reduced):
    """元アプリの BeatHighlight.sample。(中心, 幅, 高さ, 塗り, 濃さ) を返す。

    150 ms の切り替わりでは枠が細くなって隣へ滑る。その間は選べない。
    """
    def center(i):
        return 22 + 34 * i

    if selected is not None:
        return center(selected), 36, 22, 1, 1
    for i, (low, high) in enumerate(windows):
        if low <= elapsed < high:
            return center(i), 36, 22, 1 if reduced else (elapsed - low) / (high - low), 1
    if reduced:
        return None
    for i in range(1, len(windows)):
        start = windows[i - 1][1]
        if start <= elapsed < windows[i][0]:
            u = (elapsed - start) / GAP
            travel, pinch = ease(u), math.sin(math.pi * u) ** 2
            left = center(i - 1)
            x, width = left + 34 * travel, 36 - 15 * pinch
            fill = min(1, max(0, 0.5 + (left + 18 - 2 * travel - x) / width))
            return x, width, 22 - 6 * pinch, fill, 1 - 0.37 * pinch
    start, end = windows[0][0], windows[-1][1]
    if start - 136 <= elapsed < start:
        a = ease((start - elapsed) / 136)
        return center(0) - a * 6, 36 - a * 18, 22 - a * 9, 0, (1 - a) ** 2
    if end <= elapsed < end + 164:
        a = ease((elapsed - end) / 164)
        return center(len(windows) - 1) + a * 10, 36 - a * 23, 22 - a * 11, 1, (1 - 0.6 * a) * (1 - a)
    return None
