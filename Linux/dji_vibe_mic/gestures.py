"""ボタンの押し方から操作を決める。

Gestures.swift と Interaction.swift の Bluetooth 部分の移植。
1 回目の押下は選択バーを開くだけで、2 回目の押下、離した報告、続く待機の報告が
そろって初めて操作が決まる。少しでもあいまいなら、何も実行しない。
"""
from dataclasses import dataclass

from .radio import REPORT_MS, Discontinuity

DICTATE, SEND, UNDO = "dictate", "send", "undo"
ACTIONS = (DICTATE, SEND, UNDO)
PACES = {"fast": (770, 400), "normal": (880, 500), "relaxed": (1100, 650)}
MIN_SPACING, GAP, HOLD_LIMIT = 550, 150, 700
DEFAULT_DELAY, MAX_DELAY = 550, 1100
STALE = 170


@dataclass(frozen=True)
class Timing:
    """表示と判定が共有する時刻表。"""
    pace: str = "normal"
    order: tuple = ACTIONS
    delay: int = DEFAULT_DELAY
    radio: bool = True  # Bluetooth は報告が遅れるので、1 つを長く光らせる。レシーバーでは False

    @property
    def slot(self):
        return PACES[self.pace][1] + (350 if self.radio else 0)

    @property
    def quiet(self):
        return PACES[self.pace][0] + REPORT_MS

    @property
    def duration(self):
        return MIN_SPACING + 3 * self.slot + 2 * GAP

    def window(self, action):
        start = MIN_SPACING + self.order.index(action) * (self.slot + GAP)
        return start, start + self.slot

    def confirmed(self, elapsed):
        """2 回目の押下が届いた時刻から、押したときに光っていた操作を求める。"""
        for action in self.order:
            low, high = self.window(action)
            if low <= elapsed - self.delay < high:
                return action
        return None


class Clicks:
    def __init__(self, timing):
        self.timing = timing
        self.last_time, self.blocked_until = 0, -1
        self._clear()

    def _clear(self):
        self.start = self.selection = self.deadline = None
        self.direct = self.down = False

    def blocked(self, now):
        return now <= self.blocked_until

    def interrupt(self, now):
        self._clear()
        self.last_time = max(self.last_time, now)
        self.blocked_until = max(self.blocked_until, self.last_time + self.timing.quiet)

    def update(self, pressed, now, direct=False):
        if now < self.last_time:
            self.interrupt(self.last_time)
            return
        self.last_time = now
        if self.blocked(now):
            if pressed:
                self.interrupt(now)
            return
        if pressed == self.down:
            return
        if pressed:
            if self.start is None:
                self.start, self.direct = now, direct
                if direct:
                    self.selection = DICTATE
            else:
                action = self.timing.confirmed(now - self.start)
                if self.selection or not action:
                    self.interrupt(now)
                    return
                self.selection = action
            self.down, self.deadline = True, now + HOLD_LIMIT
        else:
            if self.start is None or now >= self.deadline:
                self.interrupt(now)
                return
            self.down = False
            self.deadline = (now + REPORT_MS if self.selection
                             else self.start + self.timing.duration + self.timing.delay)

    def resolve(self, now):
        if self.deadline is None or now < self.deadline:
            return None
        if now < self.last_time or self.down or now - self.deadline > 150:
            self.interrupt(now)
            return None
        self.last_time = now
        result = self.selection
        if self.direct:
            self.blocked_until = self.start + MIN_SPACING - 1
        self._clear()
        if result:
            self.blocked_until = max(self.blocked_until, now + REPORT_MS)
        return result


class RadioClicks:
    def __init__(self, timing):
        self.clicks, self.ready, self.last_time = Clicks(timing), False, 0

    def interrupt(self):
        self.clicks.interrupt(self.last_time)
        self.ready = False

    def consume(self, signal, direct=False):
        gap = self.last_time and signal.ms - self.last_time != REPORT_MS
        self.last_time = signal.ms
        if isinstance(signal, Discontinuity):
            self.interrupt()
            return None
        if gap:
            self.interrupt()
        if not self.ready:
            if signal.pressed:
                self.clicks.interrupt(signal.ms)
            self.ready = not signal.pressed
            return None
        if signal.pressed and self.clicks.down:
            # 長押しか 2 度押しか区別できない。
            self.interrupt()
            return None
        self.clicks.update(signal.pressed, signal.ms, direct)
        return self.clicks.resolve(signal.ms)


class Warmup:
    """接続直後や取り消し後に、機器と PC の両方の時計で静かな時間を確かめる。"""

    def __init__(self, quiet, until):
        self.quiet, self.until = quiet, until
        self.first = self.last = None

    def accepts(self, signal, arrived):
        if isinstance(signal, Discontinuity):
            self.first = self.last = None
            return False
        if self.last:
            host, device = arrived - self.last[0], signal.ms - self.last[1]
            if device != REPORT_MS or host < 0 or abs(host - REPORT_MS) >= STALE:
                self.first = None
        self.last = (arrived, signal.ms)
        if self.first:
            host, device = arrived - self.first[0], signal.ms - self.first[1]
            if abs(host - device) >= STALE:
                self.first = None
            elif not signal.pressed and arrived >= self.until and min(host, device) >= self.quiet:
                return True
        if signal.pressed:
            self.first = None
        elif not self.first:
            self.first = self.last
        return False


class Interaction:
    """外部とのやりとりは host に任せる。host が持つもの:

    single (音声入力のみのモードか)、
    dictation() -> "idle" | "recording" | "busy" | "locked"、focus() -> 比較できる値か None、
    selector_visible() -> bool、show(start, timing)、select(action)、hide()、
    perform(action, focus)
    """

    def __init__(self, host, timing, now):
        self.host, self.timing, self.now = host, timing, now
        self.shown = False
        self.reset()

    def reset(self):
        """操作を捨て、静かな時間が確認できるまで受け付けない。"""
        self.radio = RadioClicks(self.timing)
        self.warmup = Warmup(self.timing.quiet, self.now() + self.timing.quiet)
        self.start = self.focus = None
        self.direct = None
        self._hide()

    def _hide(self):
        if self.shown:
            self.host.hide()
        self.shown = False

    def receive(self, signal, arrived):
        if abs(self.now() - arrived) >= STALE:
            self.reset()
            return
        if self.warmup:
            if not self.warmup.accepts(signal, arrived):
                self.radio = RadioClicks(self.timing)
                if not isinstance(signal, Discontinuity) and not signal.pressed:
                    self.radio.consume(signal)
                return
            self.warmup = None
        clicks = self.radio.clicks
        first = clicks.deadline is None
        pressed = getattr(signal, "pressed", False)
        if first:
            self.direct, self.start = None, None
            if pressed and self.radio.ready and not clicks.blocked(signal.ms):
                state = self.host.dictation()
                if state not in ("idle", "recording"):
                    # 文字起こし中に送信すると、文章より先に送られてしまう。画面ロック中も受け付けない。
                    self.reset()
                    return
                # メニューを出さずに決まる押下。押した時点の状態を覚え、変わったら取り消す。
                self.direct = state if state == "recording" or self.host.single else None
                self.start = (arrived, signal.ms)
                self.focus = None if self.direct else self.host.focus()
        elif self.start:
            host, device = arrived - self.start[0], signal.ms - self.start[1]
            if pressed:
                # 届くのが遅れた押下を、隣の操作として扱わない。
                choice = self.timing.confirmed(device)
                if (self.direct or not self.host.selector_visible()
                        or self.host.dictation() != "idle"
                        or self.timing.confirmed(host) != choice
                        or self.timing.confirmed(self.now() - self.start[0]) != choice):
                    self.reset()
                    return
            if abs(host - device) >= STALE:
                self.reset()
                return
        action = self.radio.consume(signal, self.direct is not None)
        clicks = self.radio.clicks
        if action:
            self._finish(action)
        elif clicks.start is None:
            self._hide()
            if clicks.deadline is None:
                self.start = self.focus = None
        elif not clicks.direct:
            if not self.shown:
                self.shown = True
                self.host.show(self.start[0], self.timing)
            if clicks.selection:
                self.host.select(clicks.selection)

    def tick(self):
        """Bluetooth では、時間ではなく届いた報告だけで決める。"""

    def _finish(self, action):
        direct, focus = self.direct, self.focus
        valid = self.host.dictation() == (direct or "idle")
        if not direct:
            valid = valid and self.host.selector_visible()
        if not valid:
            self.reset()
            return
        self._hide()
        self.start = self.focus = None
        self.direct = None
        self.host.perform("stop" if direct == "recording" else action, focus)


class TimedInteraction(Interaction):
    """レシーバー経由の操作。Interaction.swift の usb と timedEdge の移植。

    押した、離したという変化だけが時刻つきで届くので、締め切りは時計で待つ。
    報告の遅れがないため、調整は要らない。
    """

    def reset(self):
        self.clicks = Clicks(self.timing)
        self.quiet_until = self.now() + self.timing.quiet
        self.start = self.focus = None
        self.direct = None
        self._hide()

    def _cancel(self):
        pending = self.clicks.deadline is not None
        self.reset()
        if not pending:
            self.quiet_until = 0

    def receive(self, signal, arrived):
        """signal は押されているかどうか、arrived はその変化が起きた時刻。"""
        pressed = bool(signal)
        if arrived <= self.quiet_until:
            if pressed:
                self.reset()
            return
        if abs(self.now() - arrived) >= STALE:
            self.reset()
            return
        clicks = self.clicks
        first = clicks.deadline is None
        if pressed and clicks.start is not None:
            elapsed = arrived - clicks.start
            if (self.direct or not self.host.selector_visible() or self.host.dictation() != "idle"
                    or self.timing.confirmed(elapsed) != self.timing.confirmed(self.now() - clicks.start)):
                self.reset()
                return
        if first:
            self.direct = None
            if pressed and not clicks.blocked(arrived):
                state = self.host.dictation()
                if state not in ("idle", "recording"):
                    self.reset()
                    return
                self.direct = state if state == "recording" or self.host.single else None
                self.focus = None if self.direct else self.host.focus()
        clicks.update(pressed, arrived, self.direct is not None)
        if clicks.start is None:
            self._hide()
        elif not clicks.direct:
            if not self.shown:
                self.shown = True
                self.host.show(clicks.start, self.timing)
            if clicks.selection:
                self.host.select(clicks.selection)

    def tick(self):
        """締め切りを過ぎていたら、選んだ操作を実行するか、何もせずに閉じる。"""
        deadline = self.clicks.deadline
        if deadline is None or self.now() < deadline + 18:
            return
        action = self.clicks.resolve(self.now())
        if action:
            self._finish(action)
        else:
            self._cancel()
