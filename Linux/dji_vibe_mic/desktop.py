"""音声入力 (Omarchy Dictation か Voxtype)、Hyprland、キー入力とのやりとり。"""
import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

from .gestures import DICTATE, SEND, UNDO

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
# 開いている間はキー入力を受け取る、Omarchy シェルの画面。
KEYBOARD_LAYERS = {"omarchy-menu", "omarchy-keyboard-panel", "omarchy-clipboard", "omarchy-emojis",
                   "omarchy-reminders", "omarchy-image-selector", "omarchy-dock-apps", "omarchy-polkit",
                   "omarchy-network-qr", "omarchy-fingerprint"}
TERMINALS = ("ghostty", "alacritty", "kitty", "foot", "wezterm", "xterm", "konsole", "terminal")


def run(*command, timeout=5.0, env=None):
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=timeout, env=env)
    if done.returncode:
        raise OSError(f"{command[0]}: {done.stderr.strip()[-200:] or done.returncode}")
    return done.stdout


BACKENDS = {"dictate": "Omarchy Dictation", "voxtype": "Voxtype"}


def backend():
    """Omarchy で選ばれている音声入力。選ばれていなければ、入っているものを使う。"""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    try:
        chosen = (config / "omarchy/defaults/dictation").read_text().split()[0]
    except (OSError, IndexError):
        chosen = next((name for name in BACKENDS if shutil.which(name)), "")
    return chosen


def backend_problem():
    """音声入力を使えない理由。使えるなら空。"""
    chosen = backend()
    if chosen not in BACKENDS:
        return (f"音声入力 {chosen} には対応していません" if chosen else
                "音声入力が選ばれていません。Omarchy メニューの Setup > Dictation で選んでください")
    return "" if shutil.which(chosen) else f"{BACKENDS[chosen]} が入っていません"


def dictate_pid():
    """動いている Omarchy Dictation のプロセス。文字を入力し終えると、いなくなる。"""
    try:
        with open(RUNTIME / "dictate.lock", "rb") as lock:
            pid = int.from_bytes(lock.read(4), "little")
        return pid if Path(f"/proc/{pid}/comm").read_text().strip() == "dictate" else None
    except (OSError, ValueError):
        return None


def dictation_state():
    """idle、recording、busy (文字起こし中)。分からないときは止まっているとみなす。"""
    if backend() == "dictate":
        if not dictate_pid():
            return "idle"
        try:
            return "recording" if run("dictate", "status").strip() == "recording" else "busy"
        except (OSError, subprocess.SubprocessError):
            return "busy"
    try:
        state = (RUNTIME / "voxtype/state").read_text().strip()
    except OSError:
        return "idle"
    if state in ("recording", "streaming"):
        return "recording"
    return "idle" if state in ("", "idle", "stopped") else "busy"


def dictation(command, source=None):
    """start、stop、cancel。source は、録音に使わせる入力の名前。"""
    problem = backend_problem()
    if problem:
        raise OSError(problem)
    if backend() == "dictate":
        if command == "cancel":
            run("dictate", "cancel")
            return
        # Omarchy Dictation は常駐せず、毎回ここから起動される。入力を環境変数で渡すので、
        # ボタンで始めた録音だけが仮想マイクを使い、キーボードで始めた録音は既定のマイクのまま。
        env = dict(os.environ)
        if source:
            env["PIPEWIRE_NODE"] = source
        run("omarchy-dictation", command, env=env)
        return
    adapter = "omarchy-dictation-voxtype"
    if command != "cancel" and shutil.which(adapter):
        run(adapter, command)
    else:
        run("voxtype", "record", command)


def dictation_reads(source):
    """音声入力のプログラムが、指定した入力から録音しているか。"""
    index = next((line.split("\t")[0] for line in run("pactl", "list", "short", "sources").splitlines()
                  if line.split("\t")[1] == source), None)
    if index is None:
        return False
    for block in run("env", "LC_ALL=C", "pactl", "list", "source-outputs").split("\n\n"):
        if re.search(rf"^\s*Source: {index}$", block, re.M) and backend() in block.lower():
            return True
    return False


def card_visible(address):
    """マイクが通常の Bluetooth 音声機器としても見えているか。"""
    return "bluez_card." + address.replace(":", "_") in run("pactl", "list", "short", "cards")


def hyprland(request):
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not signature:
        return None
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.1)
            s.connect(str(RUNTIME / "hypr" / signature / ".socket.sock"))
            s.sendall(b"j/" + request.encode())
            reply = b""
            while chunk := s.recv(8192):
                reply += chunk
        return json.loads(reply)
    except (OSError, ValueError):
        return None


def focused_window():
    """(ウィンドウ ID, 種類) を返す。確認できなければ None。"""
    window = hyprland("activewindow")
    if not isinstance(window, dict) or "address" not in window:
        return None
    return window["address"], window.get("class", "")


def menu_open():
    """Omarchy メニューやバーのパネルなど、キーを横取りする画面が開いているか。"""
    layers = hyprland("layers")
    if not isinstance(layers, dict):
        return False
    return any(surface.get("namespace") in KEYBOARD_LAYERS
               for monitor in layers.values() for level in monitor.get("levels", {}).values()
               for surface in level)


def screen_locked():
    """画面ロック中か。Hyprland はロックを solitaryBlockedBy の LOCK で示す。"""
    monitors = hyprland("monitors")
    if isinstance(monitors, list):
        blockers = [m.get("solitaryBlockedBy") for m in monitors if isinstance(m, dict)]
        if any("LOCK" in (b or []) for b in blockers):
            return True
        if any(b is not None and "WORKSPACE" not in b for b in blockers):
            return False
    try:
        # Omarchy 4 のロック画面は、シェルの一部として動く。
        return json.loads(run("omarchy-shell", "lock", "status", timeout=0.5)).get("locked") is True
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return False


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


def perform(action, focus, keys, source=None):
    """実行できたら None、できなければ画面に出す理由を返す。"""
    if action in (DICTATE, "stop"):
        dictation("start" if action == DICTATE else "stop", source)
        return None
    assert action in (SEND, UNDO)
    if not focus:
        return "ウインドウ未確認"
    if menu_open():
        return "メニューやパネルを閉じてください"
    if focused_window() != focus:
        return "ウインドウが変わったため中止しました"
    run(*key_command(action, focus[1], keys))
    return None
