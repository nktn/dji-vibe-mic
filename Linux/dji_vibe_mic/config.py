"""設定ファイル (config.toml) と、校正などの記録。"""
import hashlib
import json
import os
import re
import tomllib
import uuid
from pathlib import Path

from .gestures import ACTIONS, DEFAULT_DELAY, MAX_DELAY, PACES, Timing

HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "dji-vibe-mic/config.toml"
STATE = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "dji-vibe-mic/state.json"
COLORS = {"blue": 0x0A84FF, "green": 0x00F900, "mint": 0x00C7BE,
          "purple": 0xBF5AF2, "pink": 0xFF375F, "orange": 0xFF9F0A}
DEFAULTS = {
    "dictation_only": False, "order": list(ACTIONS), "pace": "normal", "color": "blue",
    "gain_db": 6, "transmitter": "",
    "keys": {"send": "Return", "undo": "ctrl+z", "undo_terminal": "ctrl+underscore"},
}
MODIFIERS = ("shift", "ctrl", "alt", "logo", "altgr")


def check_key(combo):
    *modifiers, key = combo.split("+")
    if not re.fullmatch(r"[A-Za-z0-9_]+", key) or any(m not in MODIFIERS for m in modifiers):
        raise ValueError(f"キー {combo!r} を読めません。例: Return、ctrl+z")
    if len(set(modifiers)) != len(modifiers):
        raise ValueError(f"キー {combo!r} に同じ修飾キーがあります")
    if len(key) == 1 and not set(modifiers) - {"shift"}:
        raise ValueError(f"キー {combo!r} は文字が入力されてしまいます。ctrl などと組み合わせてください")


def validate(data):
    unknown = data.keys() - DEFAULTS.keys()
    if unknown:
        raise ValueError(f"知らない項目です: {', '.join(sorted(unknown))}")
    values = DEFAULTS | data
    values["keys"] = DEFAULTS["keys"] | data.get("keys", {})
    if type(values["dictation_only"]) is not bool:
        raise ValueError("dictation_only は true か false にしてください")
    if values["pace"] not in PACES:
        raise ValueError(f"pace は {', '.join(PACES)} のどれかにしてください")
    if sorted(map(str, values["order"])) != sorted(ACTIONS):
        raise ValueError(f"order には {', '.join(ACTIONS)} を 1 つずつ書いてください")
    if type(values["gain_db"]) not in (int, float) or not -30 <= values["gain_db"] <= 20:
        raise ValueError("gain_db は -30 から 20 の数にしてください")
    if values["color"] not in COLORS and not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(values["color"])):
        raise ValueError(f"color は {', '.join(COLORS)} か #RRGGBB にしてください")
    if values["transmitter"] and not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", str(values["transmitter"])):
        raise ValueError("transmitter は AA:BB:CC:DD:EE:FF の形にしてください")
    keys = values["keys"]
    if keys.keys() != DEFAULTS["keys"].keys() or not all(isinstance(k, str) for k in keys.values()):
        raise ValueError(f"keys に書けるのは {', '.join(DEFAULTS['keys'])} です")
    for combo in keys.values():
        check_key(combo)
    if keys["send"] in (keys["undo"], keys["undo_terminal"]):
        raise ValueError("送信と取り消しに同じキーは使えません")
    return values


def dump(values):
    """既知の項目だけを書き出す。文字列の書き方は TOML と JSON で共通。"""
    lines = [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in values.items() if k != "keys"]
    lines += ["", "[keys]"] + [f"{k} = {json.dumps(v)}" for k, v in values["keys"].items()]
    return "\n".join(lines) + "\n"


class Config:
    def __init__(self, path=CONFIG, state=STATE):
        self.path, self.state = path, state
        self.values = validate(tomllib.loads(path.read_text()) if path.exists() else {})
        self.address = None  # 接続中のマイク。校正はマイクごとに覚える。

    def __getattr__(self, name):
        try:
            return self.__dict__["values"][name]
        except KeyError:
            raise AttributeError(name) from None

    @property
    def rgb(self):
        return COLORS.get(self.color) or int(self.color[1:], 16)

    def save(self, changes):
        values = validate(self.values | changes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(dump(values))
        temporary.replace(self.path)
        self.values = values

    # ここから下は state.json。マイクのアドレスそのものは残さない。
    def _saved(self):
        try:
            saved = json.loads(self.state.read_text())
            return saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            return {}

    def _store(self, changes):
        saved = {k: v for k, v in (self._saved() | changes).items() if v is not None}
        self.state.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state.with_suffix(".tmp")
        temporary.write_text(json.dumps(saved) + "\n")
        temporary.replace(self.state)

    def _profile(self):
        salt = self._saved().get("salt")
        if not salt:
            salt = uuid.uuid4().hex
            self._store({"salt": salt})
        digest = hashlib.sha256((salt + (self.address or "")).encode()).hexdigest()[:24]
        return f"delay.{self.pace}.{digest}"

    @property
    def delay(self):
        delay = self._saved().get(self._profile()) if self.address else None
        return delay if type(delay) is int and 0 <= delay <= MAX_DELAY else None

    def save_delay(self, delay):
        self._store({self._profile(): delay})

    @property
    def calibrated(self):
        return self.delay is not None

    @property
    def timing(self):
        delay = self.delay
        return Timing(self.pace, tuple(self.order), DEFAULT_DELAY if delay is None else delay)

    @property
    def paused(self):
        return self._saved().get("paused") is True

    @paused.setter
    def paused(self, value):
        self._store({"paused": bool(value)})

