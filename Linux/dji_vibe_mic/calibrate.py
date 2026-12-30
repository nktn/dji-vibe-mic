"""押してから報告が届くまでの遅れを測る。

指定した操作を選んでもらい、前半 3 回で補正値を求め、後半 3 回で確かめる。
校正中はキー入力も Voxtype の操作もしない。
"""
from dataclasses import replace
from statistics import median

from .gestures import MAX_DELAY
from .radio import REPORT_MS

FAILURES = 6


class Calibration:
    """Interaction と同じ receive / reset を持ち、本体の受信処理にそのまま入る。"""

    def __init__(self, host, timing, now, labels):
        self.host, self.now, self.labels = host, now, labels
        self.timing = replace(timing, delay=0)
        first, second, third = timing.order
        self.targets = [first, second, third, second, third, first]
        self.samples, self.failures = [], 0
        self.delay = self.result = None
        self.reset()

    def reset(self):
        self.start = None
        self.down = False
        self.quiet_from = None
        self.last_ms = None
        self.asked = False

    def _ask(self):
        self.asked = True
        done = len(self.samples)
        target = self.targets[done]
        self.host.message(f"{done + 1}/6 「{self.labels[target]}」を選んでください。1回押し、"
                          "このアイコンが光ったらもう1回押します", icon=target)

    def _fail(self, reason):
        self.failures += 1
        self.host.message(reason, 1500)
        self.reset()
        if self.failures >= FAILURES:
            self.result = False

    def receive(self, signal, arrived):
        pressed = getattr(signal, "pressed", None)
        broken = (pressed is None or self.now() - arrived >= 170
                  or (self.last_ms is not None and signal.ms - self.last_ms != REPORT_MS))
        self.last_ms = signal.ms
        if broken:
            if self.start:
                self._fail("信号が途切れました。もう一度選びます")
            self.quiet_from = None
            return
        edge, self.down = pressed and not self.down, pressed
        if self.start is None:
            if pressed and not (edge and self.asked):
                self.quiet_from = None
            elif not pressed:
                self.quiet_from = self.quiet_from or arrived
                if not self.asked and arrived - self.quiet_from >= 2000:
                    self._ask()
            else:
                self.start = arrived
                self.host.show(arrived, self.timing)
            return
        elapsed = arrived - self.start
        if edge:
            self._record(elapsed)
        elif elapsed > self.timing.duration + MAX_DELAY:
            self._fail("時間切れです。もう一度選びます")

    def _record(self, elapsed):
        target = self.targets[len(self.samples)]
        low, high = self.timing.window(target)
        if self.delay is None:
            offset = elapsed - (low + high) / 2
            if not -REPORT_MS * 2 <= offset <= MAX_DELAY + REPORT_MS * 2:
                self._fail("指定と違う位置でした。もう一度選びます")
                return
            self.samples.append(offset)
            if len(self.samples) == 3:
                self.delay = round(max(0, median(self.samples)))
                margin = self.timing.slot / 2 - REPORT_MS
                if self.delay > MAX_DELAY or any(abs(s - self.delay) > margin for s in self.samples):
                    self.samples, self.delay = [], None
                    self._fail("押すタイミングがそろいませんでした。最初から測り直します")
                    return
        elif replace(self.timing, delay=self.delay).confirmed(elapsed) != target:
            self.samples, self.delay = [], None
            self._fail("確認で違う操作になりました。最初から測り直します")
            return
        else:
            self.samples.append(elapsed)
        self.host.message("記録しました", 1200)
        if len(self.samples) == 6:
            self.result = True
        self.reset()
