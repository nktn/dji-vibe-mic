"""シリアル通信のバイト列を音声フレームとボタン報告に分ける。

Sources/RemoteCore/Radio.swift の移植。報告が欠けたり壊れたりしたときは
Discontinuity を出し、進行中の操作を取り消させる。
"""
from typing import NamedTuple

FRAME_MS, REPORT_FRAMES, VOICE_BYTES = 5, 22, 111
REPORT_MS = FRAME_MS * REPORT_FRAMES
MAX_FRAMES = 8


class Button(NamedTuple):
    pressed: bool
    ms: int


class Discontinuity(NamedTuple):
    ms: int


def checksum(data):
    crc = 0x77
    for octet in data:
        crc ^= octet
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8C if crc & 1 else 0)
    return crc


class Radio:
    def __init__(self):
        self.buf, self.status = bytearray(), bytearray()
        self.previous = self.last_control = None
        self.synchronized = False
        self.elapsed = self.reports = self.interruptions = 0

    def feed(self, data):
        """[(sequence, voice bytes)] と [Button | Discontinuity] を返す。"""
        voice, signals = [], []
        buf = self.buf
        buf += data
        i = 0
        while i < len(buf):
            if buf[i] != 0xAA:
                self._invalidate(signals)
                i += 1
                continue
            if len(buf) - i < 3:
                break
            word = buf[i + 1] << 8 | buf[i + 2]
            count = word >> 10
            if count > MAX_FRAMES:
                self._invalidate(signals)
                i += 1
                continue
            end = i + 3 + 125 * count + (word & 0x3FF)
            if end >= len(buf):
                break
            if buf[end] != 0xA5:
                self._invalidate(signals)
                i += 1
                continue
            for n in range(count):
                start = i + 3 + 125 * n
                self._frame(bytes(buf[start:start + 125]), voice, signals)
            i = end + 1
        del buf[:i]
        return voice, signals

    def _frame(self, frame, voice, signals):
        number, control = frame[12], frame[11]
        known = frame[6] == 0x55 and frame[10] == 0x10
        if self.previous is not None:
            step = (number - self.previous) & 0xFF
            if step == 0:
                # 完全な重複は無害。中身が違うなら信用しない。
                if not known or self.last_control != control:
                    self._invalidate(signals)
                return
            if step != 1:
                self._invalidate(signals)
        self.previous, self.last_control = number, control
        self.elapsed += FRAME_MS
        if not known:
            self._invalidate(signals)
            return
        voice.append((number, frame[13:13 + VOICE_BYTES]))
        self._collect(control, signals)

    def _invalidate(self, signals):
        self.status.clear()
        if self.synchronized:
            self.synchronized = False
            self.interruptions += 1
            signals.append(Discontinuity(self.elapsed))

    def _collect(self, octet, signals):
        if not self.status and octet != 0x55:
            self._invalidate(signals)
            return
        self.status.append(octet)
        if len(self.status) < REPORT_FRAMES:
            return
        s = bytes(self.status)
        if (s[1] & 0x7F == REPORT_FRAMES and s[7] == 1 and s[8] == 0x77
                and s[12] <= 1 and s[9] == checksum(s[10:])):
            self.status.clear()
            self.synchronized = True
            self.reports += 1
            signals.append(Button(s[12] == 1, self.elapsed))
        else:
            following = s.find(0x55, 1)
            self._invalidate(signals)
            if following > 0:
                self.status += s[following:]
