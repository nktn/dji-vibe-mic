"""Voxtype、Hyprland、キー入力とのやりとり。"""
import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

from .gestures import DICTATE, SEND, UNDO

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
TERMINALS = ("ghostty", "alacritty", "kitty", "foot", "wezterm", "xterm", "konsole", "terminal")


def run(*command, timeout=5.0):
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=timeout)
    if done.returncode:
        raise OSError(f"{command[0]}: {done.stderr.strip()[-200:] or done.returncode}")
    return done.stdout


def dictation_state():
    """Voxtype の状態ファイルを読む。読めないときは止まっているとみなす。"""
    try:
        state = (RUNTIME / "voxtype/state").read_text().strip()
    except OSError:
        return "idle"
    if state in ("recording", "streaming"):
        return "recording"
    return "idle" if state in ("", "idle", "stopped") else "busy"


def dictation(command):
    adapter = "omarchy-dictation-voxtype"
    if shutil.which(adapter):
        run(adapter, command)
    else:
        run("voxtype", "record", command)


def focused_window():
    """(ウィンドウ ID, 種類) を返す。確認できなければ None。"""
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not signature:
        return None
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.1)
            s.connect(str(RUNTIME / "hypr" / signature / ".socket.sock"))
            s.sendall(b"j/activewindow")
            reply = b""
            while chunk := s.recv(8192):
                reply += chunk
        window = json.loads(reply)
        return window["address"], window.get("class", "")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def is_terminal(window_class):
    return any(name in window_class.lower() for name in TERMINALS)


def key_command(action, window_class, keys):
    """端末の Ctrl+Z はプログラムを止めてしまうので、取り消しのキーを分ける。"""
    if action == SEND:
        combo = keys["send"]
    elif is_terminal(window_class):
        combo = keys["undo_terminal"]
    else:
        combo = keys["undo"]
    *modifiers, key = combo.split("+")
    command = ["wtype"]
    for m in modifiers:
        command += ["-M", m]
    command += ["-k", key]
    for m in reversed(modifiers):
        command += ["-m", m]
    return command


def perform(action, focus, keys):
    """実行できたら None、できなければ画面に出す理由を返す。"""
    if action in (DICTATE, "stop"):
        dictation("start" if action == DICTATE else "stop")
        return None
    assert action in (SEND, UNDO)
    if not focus or focused_window() != focus:
        return "ウィンドウが変わったため中止しました"
    run(*key_command(action, focus[1], keys))
    return None
