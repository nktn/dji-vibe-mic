"""設定ウィンドウ。常駐プログラムに状態を聞き、変更を頼む。"""
import subprocess

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from . import control  # noqa: E402
from .__main__ import describe  # noqa: E402
from .config import COLORS, DEFAULTS  # noqa: E402
from .desktop import APP_ID  # noqa: E402
from .gestures import ACTIONS, PACES  # noqa: E402

NAMES = {"dictate": "音声入力", "send": "送信", "undo": "取り消し"}
PACE_NAMES = {"fast": "速い", "normal": "標準", "relaxed": "ゆっくり"}
COLOR_NAMES = {"blue": "青", "green": "緑", "mint": "ミント", "purple": "紫", "pink": "ピンク", "orange": "オレンジ"}
ORDERS = [[a, b, c] for a in ACTIONS for b in ACTIONS for c in ACTIONS if len({a, b, c}) == 3]
UNIT = "dji-vibe-mic.service"


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=5)


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="DJI Vibe Mic", default_width=520, resizable=False)
        self.loading, self.shown = False, None
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_top=18,
                       margin_bottom=18, margin_start=20, margin_end=20)
        self.set_child(page)

        self.title = Gtk.Label(xalign=0, css_classes=["title-3"], wrap=True)
        self.detail = Gtk.Label(xalign=0, css_classes=["dim-label"], wrap=True)
        self.level = Gtk.LevelBar(max_value=1.0)
        self.level.update_property([Gtk.AccessibleProperty.LABEL], ["仮想マイクの音量"])
        self.error = Gtk.Label(xalign=0, css_classes=["error"], wrap=True, visible=False)
        for widget in (self.title, self.detail, self.level, self.error):
            page.append(widget)

        buttons = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3,
                              column_spacing=8, row_spacing=8, homogeneous=True)
        self.pause = self._button(buttons, "一時停止", lambda: self.order("toggle-pause"))
        self.practice = self._button(buttons, "試し押し", lambda: self.order("practice"))
        self.calibrate = self._button(buttons, "校正", self._calibrate)
        self.clear = self._button(buttons, "校正を消す", lambda: self.order("reset-calibration"))
        self.test = self._button(buttons, "音声入力をテスト", lambda: self.order("test"))
        self._button(buttons, "つなぎ直す", lambda: self.order("reconnect"))
        page.append(buttons)

        grid = Gtk.Grid(row_spacing=10, column_spacing=16)
        page.append(grid)
        self.rows = 0
        self.only = Gtk.Switch(halign=Gtk.Align.END)
        self.only.connect("notify::active", lambda w, _: self.change(dictation_only=w.get_active()))
        self._row(grid, "音声入力のみ（1回押すと開始、もう1回で停止）", self.only)
        self.sequence = self._choice(grid, "操作の順番", [" → ".join(NAMES[a] for a in o) for o in ORDERS],
                                     lambda i: self.change(order=ORDERS[i]))
        self.pace = self._choice(grid, "1つの長さ（変えると校正が必要）",
                                 [f"{PACE_NAMES[p]} · {PACES[p][1] + 350} ms" for p in PACES],
                                 lambda i: self.change(pace=list(PACES)[i]))
        self.color = self._choice(grid, "選択中の色", list(COLOR_NAMES.values()),
                                  lambda i: self.change(color=list(COLORS)[i]))
        self.gain = Gtk.SpinButton.new_with_range(-30, 20, 1)
        self.gain.connect("value-changed", lambda w: self.change(gain_db=w.get_value_as_int()))
        self._row(grid, "音量を上げる量 (dB)", self.gain)
        self.keys = {}
        for name, text in (("send", "送信のキー"), ("undo", "取り消しのキー"),
                           ("undo_terminal", "取り消しのキー（端末）")):
            entry = self.keys[name] = Gtk.Entry(tooltip_text="例: Return、ctrl+z。Enter で決定")
            entry.connect("activate", self._keys)
            leave = Gtk.EventControllerFocus()
            leave.connect("leave", self._keys)
            entry.add_controller(leave)
            self._row(grid, text, entry)
        self.devices, self.listed = [], []
        self.device = self._choice(grid, "使うマイク", ["自動"], self._device)
        self.login = Gtk.Switch(halign=Gtk.Align.END)
        self.login.set_active(systemctl("is-enabled", UNIT).returncode == 0)
        self.login.connect("notify::active", self._login)
        self._row(grid, "ログイン時に起動", self.login)

        foot = Gtk.Box(spacing=8, homogeneous=True)
        self._button(foot, "診断情報をコピー", self._copy)
        self._button(foot, "初期設定に戻す", lambda: self.change(**DEFAULTS))
        page.append(foot)
        self.refresh()
        GLib.timeout_add(500, self.refresh)

    @staticmethod
    def _button(parent, text, action):
        button = Gtk.Button(label=text)
        button.connect("clicked", lambda _: action())
        parent.append(button)
        return button

    def _row(self, grid, text, widget):
        label = Gtk.Label(label=text, xalign=0, hexpand=True, mnemonic_widget=widget)
        grid.attach(label, 0, self.rows, 1, 1)
        grid.attach(widget, 1, self.rows, 1, 1)
        self.rows += 1

    def _choice(self, grid, text, options, action):
        menu = Gtk.DropDown.new_from_strings(options)
        menu.connect("notify::selected", lambda w, _: self.loading or action(w.get_selected()))
        self._row(grid, text, menu)
        return menu

    def fail(self, text):
        self.error.set_label(text)
        self.error.set_visible(bool(text))

    def order(self, command, **arguments):
        try:
            reply = control.ask(command, **arguments)
        except (OSError, ValueError):
            reply = {"error": "常駐プログラムが動いていません"}
        self.fail(reply.get("error", ""))
        self.shown = None
        self.refresh()

    def change(self, **values):
        if not self.loading:
            self.order("set", values=values)

    def _keys(self, *_):
        values = {name: entry.get_text().strip() for name, entry in self.keys.items()}
        if self.shown and values != self.shown["keys"]:
            self.change(keys=values)

    def _device(self, index):
        self.change(transmitter=self.devices[index - 1][0] if index else "")

    def _calibrate(self):
        self.order("cancel" if self.calibrate.get_label() == "校正をやめる" else "calibrate")

    def _login(self, switch, _):
        done = systemctl("enable" if switch.get_active() else "disable", UNIT)
        self.fail(done.stderr.strip() if done.returncode else "")

    def _copy(self):
        try:
            self.get_clipboard().set(describe(control.ask("status")))
            self.fail("")
        except (OSError, ValueError):
            self.fail("常駐プログラムが動いていません")

    def refresh(self):
        try:
            status = control.ask("status", timeout=0.4)
        except (OSError, ValueError):
            self.title.set_label("止まっています")
            self.detail.set_label("systemctl --user start dji-vibe-mic で起動します")
            return True
        self.title.set_label(status["text"])
        self.detail.set_label("\n".join(describe(status).splitlines()[1:]))
        self.level.set_value(status["level"])
        self.pause.set_label("再開" if status["paused"] else "一時停止")
        self.practice.set_label("試し押しを終える" if status["practicing"] else "試し押し")
        self.calibrate.set_label("校正をやめる" if status["state"] == "calibrating" else "校正")
        single, linked = status["settings"]["dictation_only"], bool(status["device"])
        self.calibrate.set_sensitive(linked and not single)
        self.practice.set_sensitive(linked)
        self.test.set_sensitive(linked)
        self.clear.set_sensitive(status["delay"] is not None)
        if status["settings"] != self.shown or status["devices"] != self.listed:
            self._load(status)
        return True

    def _load(self, status):
        values, self.loading = status["settings"], True
        self.shown = values
        self.only.set_active(values["dictation_only"])
        self.sequence.set_selected(ORDERS.index(values["order"]))
        self.pace.set_selected(list(PACES).index(values["pace"]))
        self.color.set_selected(list(COLORS).index(values["color"]) if values["color"] in COLORS
                                else Gtk.INVALID_LIST_POSITION)
        self.gain.set_value(values["gain_db"])
        for name, entry in self.keys.items():
            entry.set_text(values["keys"][name])
        self.devices = self.listed = status["devices"]
        chosen = values["transmitter"]
        if chosen and chosen not in [a for a, _ in self.devices]:
            self.devices = [*self.devices, [chosen, "選択済み（近くにありません）"]]
        self.device.set_model(Gtk.StringList.new(["自動", *(name for _, name in self.devices)]))
        self.device.set_selected(next((i for i, (a, _) in enumerate(self.devices, 1) if a == chosen), 0))
        for widget in (self.sequence, self.pace, self.color):
            widget.set_sensitive(not values["dictation_only"])
        self.loading = False


def main():
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
    app.connect("activate", lambda a: (a.get_active_window() or Window(a)).present())
    app.run([])


if __name__ == "__main__":
    main()
