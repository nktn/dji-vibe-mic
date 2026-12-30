"""設定ファイル (config.toml) と校正の結果。"""
import json
import os
import tomllib
from pathlib import Path

from .gestures import ACTIONS, DEFAULT_DELAY, MAX_DELAY, PACES, Timing

HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "dji-vibe-mic/config.toml"
STATE = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "dji-vibe-mic/calibration.json"
KEYS = {"send": "Return", "undo": "ctrl+z", "undo_terminal": "ctrl+underscore"}


class Config:
    def __init__(self, path=CONFIG, state=STATE):
        self.state = state
        data = tomllib.loads(path.read_text()) if path.exists() else {}
        self.pace = data.get("pace", "normal")
        self.order = tuple(data.get("order", ACTIONS))
        self.gain_db = data.get("gain_db", 6)
        self.keys = KEYS | data.get("keys", {})
        if self.pace not in PACES:
            raise ValueError(f"pace は {', '.join(PACES)} のどれかにしてください")
        if sorted(self.order) != sorted(ACTIONS):
            raise ValueError(f"order には {', '.join(ACTIONS)} を 1 つずつ書いてください")
        if type(self.gain_db) not in (int, float) or not -30 <= self.gain_db <= 20:
            raise ValueError("gain_db は -30 から 20 の数にしてください")
        if self.keys.keys() != KEYS.keys() or not all(
                isinstance(k, str) and k for k in self.keys.values()):
            raise ValueError(f"keys に書けるのは {', '.join(KEYS)} です")

    def _saved(self):
        try:
            saved = json.loads(self.state.read_text())
            return saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            return {}

    @property
    def calibrated(self):
        delay = self._saved().get(self.pace)
        return type(delay) is int and 0 <= delay <= MAX_DELAY

    @property
    def timing(self):
        delay = self._saved()[self.pace] if self.calibrated else DEFAULT_DELAY
        return Timing(self.pace, self.order, delay)

    def save_delay(self, delay):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(self._saved() | {self.pace: delay}) + "\n")
