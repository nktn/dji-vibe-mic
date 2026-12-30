"""画面下に出る選択画面。別プロセスで動き、標準入力から 1 行ずつ JSON を受け取る。

{"show": 開始時刻ms, "slots": [[名前, 表示名, 始まり, 終わり], ...], "end": 終わり}
{"select": 名前} / {"hide": true} / {"message": 文, "ms": 表示時間}
表示を始めたら "shown"、消したら "hidden" を標準出力に書く。
"""
import ctypes
import json
import sys
import threading
import time

try:
    # GTK より先に読み込まないと、画面下への固定が効かない。
    ctypes.CDLL("libgtk4-layer-shell.so.0", mode=ctypes.RTLD_GLOBAL)
except OSError:
    pass
import gi  # noqa: E402

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell as Layer
except (ValueError, ImportError):
    Layer = None

CSS = b"""
window { background: transparent; }
.pill { background: rgba(18,18,22,.94); border: 1px solid rgba(255,255,255,.18);
        border-radius: 26px; padding: 6px; }
.slot { border-radius: 20px; padding: 8px 20px; color: rgba(255,255,255,.55);
        font-size: 16px; font-weight: 600; }
.on { color: white; background: rgba(10,132,255,.35); }
.done { color: white; background: rgb(10,132,255); }
.message { color: white; font-size: 15px; padding: 8px 18px; }
progressbar trough, progressbar progress { min-height: 4px; min-width: 1px; border: none;
                                            border-radius: 2px; }
progressbar trough { background: transparent; }
progressbar.live trough { background: rgba(255,255,255,.18); }
progressbar progress { background: transparent; }
progressbar.live progress { background: rgb(10,132,255); }
"""


def now():
    return time.monotonic() * 1000


class Overlay:
    def __init__(self):
        self.slots, self.widgets = [], {}
        self.start = self.end = 0
        self.selected = None
        self.tick = self.timer = 0
        self.window = Gtk.Window(decorated=False, resizable=False, focusable=False)
        if Layer and Layer.is_supported():
            Layer.init_for_window(self.window)
            Layer.set_namespace(self.window, "dji-vibe-mic")
            Layer.set_layer(self.window, Layer.Layer.OVERLAY)
            Layer.set_anchor(self.window, Layer.Edge.BOTTOM, True)
            Layer.set_margin(self.window, Layer.Edge.BOTTOM, 80)
            Layer.set_keyboard_mode(self.window, Layer.KeyboardMode.NONE)
        else:
            raise SystemExit("gtk4-layer-shell がありません (sudo pacman -S gtk4-layer-shell)")
        self.box = Gtk.Box(css_classes=["pill"], spacing=4)
        self.window.set_child(self.box)
        self.window.connect("map", lambda _: self.say("shown"))
        self.window.connect("unmap", lambda _: self.say("hidden"))

    @staticmethod
    def say(word):
        print(word, flush=True)

    def clear(self):
        while child := self.box.get_first_child():
            self.box.remove(child)
        if self.tick:
            self.window.remove_tick_callback(self.tick)
        if self.timer:
            GLib.source_remove(self.timer)
        self.tick = self.timer = 0
        self.selected = None

    def handle(self, order):
        if "show" in order:
            self.clear()
            self.start, self.slots, self.end = order["show"], order["slots"], order["end"]
            self.widgets = {}
            for name, label, _, _ in self.slots:
                column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["slot"], spacing=5)
                bar = Gtk.ProgressBar()
                column.append(Gtk.Label(label=label))
                column.append(bar)
                self.box.append(column)
                self.widgets[name] = (column, bar)
            self.window.present()
            self.tick = self.window.add_tick_callback(self.draw)
        elif "select" in order:
            self.selected = order["select"]
        elif "message" in order:
            self.clear()
            self.box.append(Gtk.Label(label=order["message"], css_classes=["message"]))
            self.window.present()
            if order.get("ms"):
                self.timer = GLib.timeout_add(order["ms"], self.expire)
        elif "hide" in order:
            self.hide()

    def expire(self):
        self.timer = 0
        self.hide()
        return False

    def hide(self):
        self.clear()
        self.window.set_visible(False)

    def draw(self, *_):
        elapsed = now() - self.start
        # 本体が止まっても画面に残らないようにする。
        if elapsed > self.end + 1500:
            self.tick = 0
            self.hide()
            return False
        for name, _, low, high in self.slots:
            column, bar = self.widgets[name]
            live = low <= elapsed < high if self.selected is None else name == self.selected
            column.set_css_classes(["slot"] + (["done" if self.selected else "on"] if live else []))
            bar.set_css_classes(["live"] if live and not self.selected else [])
            bar.set_fraction((elapsed - low) / (high - low) if live and not self.selected else 0)
        return True


def main():
    if not Gtk.init_check():
        raise SystemExit("画面に接続できません")
    style = Gtk.CssProvider()
    style.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    loop = GLib.MainLoop()
    overlay = Overlay()

    def read():
        for line in sys.stdin:
            GLib.idle_add(overlay.handle, json.loads(line))
        GLib.idle_add(loop.quit)

    threading.Thread(target=read, daemon=True).start()
    loop.run()


if __name__ == "__main__":
    main()
