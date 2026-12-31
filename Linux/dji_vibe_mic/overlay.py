"""画面下に出る選択画面。別プロセスで動き、標準入力から 1 行ずつ JSON を受け取る。

{"show": 開始時刻ms, "slots": [[名前, 表示名, 始まり, 終わり], ...], "end": 終わり, "color": 色}
{"select": 名前} / {"hide": true} / {"message": 文, "ms": 表示時間, "icon": 名前}
表示を始めたら "shown"、消したら "hidden" を標準出力に書く。
"""
import ctypes
import json
import sys
import threading
import time
from pathlib import Path

try:
    # GTK より先に読み込まないと、画面下への固定が効かない。
    ctypes.CDLL("libgtk4-layer-shell.so.0", mode=ctypes.RTLD_GLOBAL)
except OSError:
    pass
import gi  # noqa: E402

for name, version in (("Gdk", "4.0"), ("Gtk", "4.0"), ("Gsk", "4.0"), ("Graphene", "1.0")):
    gi.require_version(name, version)
from gi.repository import Gdk, Gio, GLib, Graphene, Gsk, Gtk  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell as Layer
except (ValueError, ImportError):
    Layer = None

from .beat import ease, highlight, luminance  # noqa: E402

ICONS = Path(__file__).with_name("icons")
SCALE = 1.6

CSS = """
window {{ background: transparent; }}
.pill {{ background: {surface}; border: 1px solid {rim}; border-radius: 24px; padding: 5px; }}
.message, .message-icon {{ color: {ink}; }}
.message {{ font-size: 15px; padding: 8px 14px; }}
"""


def rgba(rgb, alpha=1.0):
    color = Gdk.RGBA()
    color.red, color.green, color.blue = ((rgb >> s & 255) / 255 for s in (16, 8, 0))
    color.alpha = alpha
    return color


def rect(x, y, width, height):
    return Graphene.Rect().init(x, y, width, height)


class Dial(Gtk.Widget):
    """選択肢のアイコンと、時刻に合わせて動く枠を描く。"""

    __gtype_name__ = "DjiVibeDial"

    def __init__(self, order, dark):
        super().__init__()
        self.names = [name for name, *_ in order["slots"]]
        self.windows = [(low, high) for _, _, low, high in order["slots"]]
        self.start, self.selected = order["show"], None
        self.tint, self.dark = order.get("color", 0x0A84FF), dark
        self.reduced = not Gtk.Settings.get_default().get_property("gtk-enable-animations")
        self.set_size_request(round(34 * len(self.names) + 10) * SCALE, 22 * SCALE)
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        self.icons = [theme.lookup_icon(f"dji-vibe-{n}-symbolic", None, 32, 1,
                                        Gtk.TextDirection.LTR, 0) for n in self.names]
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             ["、".join(label for _, label, *_ in order["slots"])])

    def do_snapshot(self, snapshot):
        elapsed = now() - self.start
        ink, surface = (0xFFFFFF, 0) if self.dark else (0, 0xFFFFFF)
        bright = luminance(self.tint)
        # 明るい色の上では、アイコンと下地の明暗を入れ替えて読めるようにする。
        invert = bright > 0.30 if self.dark else bright < 0.10
        mark = highlight(self.windows, elapsed, self.selected, self.reduced)
        if mark:
            x, width, height, fill, opacity = mark
            box = rect((x - 5 - width / 2) * SCALE + 0.5, (11 - height / 2) * SCALE,
                       width * SCALE - 1, height * SCALE)
            shape = Gsk.RoundedRect()
            shape.init_from_rect(box, height * SCALE / 2)
            snapshot.push_opacity(opacity)
            snapshot.push_rounded_clip(shape)
            track = rgba(ink, 0.62) if invert else rgba(self.tint, 0.27 if self.dark else 0.14)
            snapshot.append_color(track, box)
            snapshot.append_color(rgba(self.tint), rect(
                box.get_x(), box.get_y(), box.get_width() * fill, box.get_height()))
            snapshot.pop()
            line = rgba(ink, 0.62) if self.selected is not None else rgba(self.tint)
            snapshot.append_border(shape, [1.5] * 4, [line] * 4)
            snapshot.pop()
        size = 13 * SCALE
        for i, icon in enumerate(self.icons):
            low, high = self.windows[i]
            if self.selected is not None or self.reduced:
                near = float(self.selected == i if self.selected is not None else low <= elapsed < high)
            else:
                near = 1 - ease(min(1, max(0, low - elapsed, elapsed - high) / 62))
            color = rgba(surface if invert and near > 0.5 else ink, 0.76 + 0.24 * near)
            snapshot.save()
            snapshot.translate(Graphene.Point().init((17 + 34 * i) * SCALE - size / 2, 11 * SCALE - size / 2))
            icon.snapshot_symbolic(snapshot, size, size, [color])
            snapshot.restore()


def image(name, size):
    return Gtk.Image(icon_name=f"dji-vibe-{name}-symbolic", pixel_size=size)


def prefers_dark():
    source = Gio.SettingsSchemaSource.get_default()
    if source and source.lookup("org.gnome.desktop.interface", True):
        settings = Gio.Settings.new("org.gnome.desktop.interface")
        if "color-scheme" in settings.props.settings_schema.list_keys():
            return settings.get_string("color-scheme") != "prefer-light"
    return True


def now():
    return time.monotonic() * 1000


class Overlay:
    def __init__(self):
        self.dial, self.dark = None, None
        self.start = self.end = 0
        self.style = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), self.style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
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
        self.dial = None

    def theme(self):
        dark = prefers_dark()
        if dark != self.dark:
            self.dark = dark
            self.style.load_from_data(CSS.format(
                surface="#000" if dark else "#fff", ink="#fff" if dark else "#000",
                rim="#28282c" if dark else "#e0e0e0").encode())

    def handle(self, order):
        if "show" in order:
            self.clear()
            self.theme()
            self.start, self.end = order["show"], order["end"]
            self.dial = Dial(order, self.dark)
            self.box.append(self.dial)
            self.window.present()
            self.tick = self.window.add_tick_callback(self.draw)
        elif "select" in order:
            if self.dial:
                self.dial.selected = self.dial.names.index(order["select"])
        elif "message" in order:
            self.clear()
            self.theme()
            if order.get("icon"):
                icon = image(order["icon"], 20)
                icon.set_margin_start(14)
                icon.add_css_class("message-icon")
                self.box.append(icon)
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
        self.dial.queue_draw()
        return True


def main():
    if not Gtk.init_check():
        raise SystemExit("画面に接続できません")
    loop = GLib.MainLoop()
    Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(ICONS))
    overlay = Overlay()

    def read():
        for line in sys.stdin:
            GLib.idle_add(overlay.handle, json.loads(line))
        GLib.idle_add(loop.quit)

    threading.Thread(target=read, daemon=True).start()
    loop.run()


if __name__ == "__main__":
    main()
