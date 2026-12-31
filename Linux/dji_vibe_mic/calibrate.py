"""押してから報告が届くまでの遅れを測る。Calibration.swift の移植。

前半 3 回で補正値を求め、後半 3 回はその値を使った本番と同じ判定で確かめる。
最後に 1 回だけ押し、何も選ばれないことを確かめる。1 つでも外れたら保存しない。
調整中はキー入力も Voxtype の操作もしない。
"""
from dataclasses import replace

from .gestures import MAX_DELAY, MIN_SPACING, STALE, RadioClicks
from .radio import REPORT_MS

FIRST_QUIET, QUIET, GIVE_UP = 1000, 2000, 60000


class Calibration:
    """Interaction と同じ receive / reset を持ち、本体の受信処理にそのまま入る。"""

    def __init__(self, host, timing, now, labels):
        self.host, self.now, self.labels = host, now, labels
        self.timing = replace(timing, delay=MAX_DELAY)
        order = list(timing.order)
        self.targets = [*order, *order[1:], order[0], None]
        self.samples, self.round = [], 0
        self.delay = self.result = None
        self.previous = self.quiet = self.start = self.press = None
        self.asked_at, self.reason = None, ""
        self.verifier = self.recognized = None
        self.host.message("準備中。ボタンから手を離してください")

    def reset(self):
        """通信が途切れたら、測り直さずに終える。"""
        if self.previous:
            self._stop("信号が途切れました")

    def _stop(self, reason):
        self.result = False
        self.reason = reason

    def _ask(self, arrived):
        self.asked_at = arrived
        step, target = f"{self.round + 1}/7", self.targets[self.round]
        if target:
            self.host.message(f"{step} 「{self.labels[target]}」を選択してください。ペアリングボタンを一度押し、"
                              "このアイコンが光ったらもう一度押します", icon=target)
        else:
            self.host.message(f"{step} 表示だけで、選択しないでください。一度押し、バーが消えるのを待ちます")

    def _fits(self, times, target):
        low, high = self.timing.window(target)
        return all(low + REPORT_MS <= t - self.delay < high - REPORT_MS for t in times)

    def receive(self, signal, arrived):
        if self.result is not None:
            return
        time, pressed = self.now(), getattr(signal, "pressed", None)
        last, self.previous = self.previous, (arrived, signal.ms, pressed)
        if (pressed is None or not 0 <= time - arrived < REPORT_MS or last and (
                signal.ms - last[1] != REPORT_MS or not 0 <= arrived - last[0] < REPORT_MS + STALE)):
            self._stop("信号が途切れました")
            return
        if self.verifier:
            self.recognized = self.verifier.consume(signal) or self.recognized
        if self.asked_at is None:
            if pressed:
                self.quiet = None
                return
            self.quiet = self.quiet or (arrived, signal.ms)
            wait = FIRST_QUIET if self.round == 0 else QUIET
            if min(arrived - self.quiet[0], signal.ms - self.quiet[1]) >= wait:
                self.recognized = None
                self._ask(arrived)
            return
        if self.start is None:
            if pressed:
                self.start = (arrived, signal.ms)
                self.host.show(arrived, self.timing)
            elif arrived - self.asked_at > GIVE_UP:
                self._stop("操作がないため終了しました")
            return
        host, device = arrived - self.start[0], signal.ms - self.start[1]
        if abs(host - device) >= STALE or pressed and last[2]:
            self._stop("押し方を読み取れませんでした")
            return
        target = self.targets[self.round]
        end = self.timing.duration + self.timing.delay
        if pressed:
            if not target or self.press or min(host, device) < MIN_SPACING or max(host, device) >= end:
                self._stop("指示と違う押し方でした")
                return
            self.press = (device, host, time - self.start[0])
            self.host.select(target)
        elif self.press:
            if last[2]:
                return  # 離した直後。もう 1 回の待機報告で確定する。
            self._judge(target)
        elif device >= end:
            if target or self.recognized:
                self._stop("時間切れです")
            else:
                self.host.hide()
                self.result = True

    def _judge(self, target):
        if self.delay is None:
            self.samples.append(self.press)
            if len(self.samples) == 3:
                # 押した位置と、光っていた時間の中央との差。3 回の中央値を使う。
                offsets = [sample[1] - (sum(self.timing.window(t)) // 2)
                           for sample, t in zip(self.samples, self.targets)]
                self.delay = max(0, sorted(offsets)[1])
                if self.delay > MAX_DELAY or not all(
                        self._fits(sample, t) for sample, t in zip(self.samples, self.targets)):
                    self._stop("タイミングを確認できませんでした")
                    return
                self.timing = replace(self.timing, delay=self.delay)
                self.verifier = RadioClicks(self.timing)
        elif self.recognized != target or not self._fits(self.press, target):
            self._stop("確認で違う操作になりました")
            return
        self.host.message("記録しました")
        self.round += 1
        self.start = self.press = self.quiet = self.asked_at = None
