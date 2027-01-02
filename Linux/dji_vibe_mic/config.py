"""設定ファイル (config.toml) と、調整などの記録。"""
import hashlib
import json
import os
import re
import threading
import tomllib
import uuid
from pathlib import Path

from .gestures import ACTIONS, DEFAULT_DELAY, MAX_DELAY, PACES, Timing

HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "dji-vibe-mic/config.toml"
STATE = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "dji-vibe-mic/state.json"
DEFAULTS = {
    "dictation_only": False, "order": list(ACTIONS), "pace": "normal",
    "gain_db": 6, "transmitter": "", "connection": "bluetooth_first",
    "keys": {"send": "Return", "undo": "ctrl+z", "undo_terminal": "ctrl+underscore"},
}
CONNECTIONS = ("bluetooth_first", "receiver_first", "bluetooth", "receiver")
STORING = threading.RLock()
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
    if values["connection"] not in CONNECTIONS:
        raise ValueError(f"connection は {', '.join(CONNECTIONS)} のどれかにしてください")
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


TEMPLATE = """\
# DJI Vibe Mic の設定。保存すると、すぐに反映します。

# 音声入力のみ。true にすると選択バーを出さず、1 回押して開始、もう 1 回で終了します。
dictation_only = false

# アクションの順序。dictate (音声入力)、send (送信)、undo (取り消し) を 1 つずつ書きます。
order = ["dictate", "send", "undo"]

# 1 拍の長さ。fast (速い)、normal (標準)、relaxed (遅い)。変えたら調整し直してください。
pace = "normal"

# マイクの音量を上げる量 (dB)。大きい音は割れないよう抑えます。
gain_db = 6

# 接続方法。bluetooth_first (Bluetooth 優先)、receiver_first (レシーバー優先)、
# bluetooth (Bluetooth のみ)、receiver (レシーバーのみ)。レシーバーは USB でつなぎます。
connection = "bluetooth_first"

# 使う送信機のアドレス。空なら自動選択。dji-vibe-mic devices で調べられます。
transmitter = ""

# ショートカット
[keys]
send = "Return"
undo = "ctrl+z"
# 端末では Ctrl+Z がプログラムを止めてしまうので、別のキーを使います。
undo_terminal = "ctrl+underscore"
"""


class Config:
    def __init__(self, path=CONFIG, state=STATE):
        self.path, self.state = path, state
        self.values, self.error, self._seen = validate({}), "", None
        self.reload()
        self.address = None  # 接続中のマイク。調整はマイクごとに覚える。

    def _stamp(self):
        try:
            stat = self.path.stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def reload(self):
        """ファイルが変わっていれば読み直し、設定が変わったら True。誤りがあれば前の設定のまま。"""
        stamp = self._stamp()
        if stamp == self._seen:
            return False
        self._seen = stamp
        try:
            values = validate(tomllib.loads(self.path.read_text()) if stamp else {})
        except (OSError, ValueError) as error:
            self.error = f"設定を読めません: {error}"
            return False
        self.error = ""
        changed, self.values = values != self.values, values
        return changed

    def create(self):
        """説明つきの設定ファイルがなければ作る。"""
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(TEMPLATE)

    def __getattr__(self, name):
        try:
            return self.__dict__["values"][name]
        except KeyError:
            raise AttributeError(name) from None

    # ここから下は state.json。マイクのアドレスそのものは残さない。
    def _saved(self):
        try:
            saved = json.loads(self.state.read_text())
            return saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            return {}

    def _store(self, changes):
        # 受信のスレッドと操作のスレッドが同時に書くことがある。
        with STORING:
            saved = {k: v for k, v in (self._saved() | changes).items() if v is not None}
            self.state.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.state.with_suffix(".tmp")
            temporary.write_text(json.dumps(saved) + "\n")
            temporary.replace(self.state)

    def _profile(self):
        with STORING:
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

