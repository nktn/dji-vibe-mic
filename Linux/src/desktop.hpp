// 音声入力 (Omarchy Dictation か Voxtype)、Hyprland、キー入力とのやりとり。
#pragma once
#include "gestures.hpp"

namespace dvm::desktop {
// 開いている間はキー入力を受け取る、Omarchy シェルの画面。
inline const Strings KEYBOARD_LAYERS = {"omarchy-menu", "omarchy-keyboard-panel", "omarchy-clipboard", "omarchy-emojis",
                                        "omarchy-reminders", "omarchy-image-selector", "omarchy-dock-apps", "omarchy-polkit",
                                        "omarchy-network-qr", "omarchy-fingerprint"};
inline const Strings TERMINALS = {"ghostty", "alacritty", "kitty", "foot", "wezterm", "xterm", "konsole", "terminal"};
inline const std::pair<const char *, const char *> BACKENDS[] = {{"dictate", "Omarchy Dictation"}, {"voxtype", "Voxtype"}};

inline string backend_name(const string &chosen) {
    for (auto &pair : BACKENDS)
        if (chosen == pair.first) return pair.second;
    return "";
}

// Omarchy で選ばれている音声入力。選ばれていなければ、入っているものを使う。
inline string backend() {
    optional<string> text = read_file(config_dir() + "/omarchy/defaults/dictation");
    if (text) {
        std::istringstream words(*text);
        string first;
        if (words >> first) return first;
    }
    for (auto &pair : BACKENDS)
        if (!which(pair.first).empty()) return pair.first;
    return "";
}

// 音声入力を使えない理由。使えるなら空。
inline string backend_problem() {
    string chosen = backend(), name = backend_name(chosen);
    if (name.empty())
        return chosen.empty() ? "音声入力が選ばれていません。Omarchy メニューの Setup > Dictation で選んでください"
                              : "音声入力 " + chosen + " には対応していません";
    return which(chosen).empty() ? name + " が入っていません" : "";
}

// 動いている Omarchy Dictation のプロセス。文字を入力し終えると、いなくなる。
inline int dictate_pid() {
    optional<string> lock = read_file(runtime_dir() + "/dictate.lock");
    if (!lock || lock->size() < 4) return 0;
    uint32_t pid = 0;
    for (int i = 3; i >= 0; i--) pid = pid << 8 | (unsigned char)(*lock)[i];
    optional<string> name = read_file("/proc/" + std::to_string(pid) + "/comm");
    return name && strip(*name) == "dictate" ? int(pid) : 0;
}

// idle、recording、busy (文字起こし中)。分からないときは止まっているとみなす。
inline string dictation_state() {
    if (backend() == "dictate") {
        if (!dictate_pid()) return "idle";
        try {
            return strip(run({"dictate", "status"})) == "recording" ? "recording" : "busy";
        } catch (const Error &) {
            return "busy";
        }
    }
    optional<string> text = read_file(runtime_dir() + "/voxtype/state");
    if (!text) return "idle";
    string state = strip(*text);
    if (state == "recording" || state == "streaming") return "recording";
    return state.empty() || state == "idle" || state == "stopped" ? "idle" : "busy";
}

// start、stop、cancel。source は、録音に使わせる入力の名前。
inline void dictation(const string &command, const string &source = "") {
    string problem = backend_problem();
    if (!problem.empty()) throw Error(problem);
    if (backend() == "dictate") {
        if (command == "cancel") {
            run({"dictate", "cancel"});
            return;
        }
        // Omarchy Dictation は常駐せず、毎回ここから起動される。入力を環境変数で渡すので、
        // ボタンで始めた録音だけが仮想マイクを使い、キーボードで始めた録音は既定のマイクのまま。
        Environment extra;
        if (!source.empty()) extra.push_back({"PIPEWIRE_NODE", source});
        run({"omarchy-dictation", command}, 5.0, extra);
        return;
    }
    const string adapter = "omarchy-dictation-voxtype";
    if (command != "cancel" && !which(adapter).empty()) run({adapter, command});
    else run({"voxtype", "record", command});
}

// 音声入力のプログラムが、指定した入力から録音しているか。
inline bool dictation_reads(const string &source) {
    string index;
    for (const string &line : lines(run({"pactl", "list", "short", "sources"}))) {
        Strings cells = split(line, "\t");
        if (cells.size() > 1 && cells[1] == source) {
            index = cells[0];
            break;
        }
    }
    if (index.empty()) return false;
    string chosen = backend();
    for (const string &block : split(run({"env", "LC_ALL=C", "pactl", "list", "source-outputs"}), "\n\n")) {
        bool from_source = false;
        for (const string &line : lines(block)) from_source |= strip(line) == "Source: " + index;
        if (from_source && contains(lower(block), chosen)) return true;
    }
    return false;
}

// マイクが通常の Bluetooth 音声機器としても見えているか。
inline bool card_visible(string address) {
    for (char &c : address)
        if (c == ':') c = '_';
    return contains(run({"pactl", "list", "short", "cards"}), "bluez_card." + address);
}

inline optional<Json> hyprland(const string &request) {
    string signature = env("HYPRLAND_INSTANCE_SIGNATURE");
    if (signature.empty()) return std::nullopt;
    int fd = -1;
    try {
        fd = unix_socket(runtime_dir() + "/hypr/" + signature + "/.socket.sock", false);
        set_timeout(fd, SO_RCVTIMEO, 0.1);
        set_timeout(fd, SO_SNDTIMEO, 0.1);
        string reply;
        bool ok = send_all(fd, "j/" + request);
        char buffer[8192];
        for (ssize_t n; ok && (n = recv(fd, buffer, sizeof buffer, 0)) != 0;) {
            if (n < 0) { ok = false; break; }
            reply.append(buffer, n);
        }
        close(fd);
        if (!ok) return std::nullopt;
        return Json::parse(reply);
    } catch (const std::exception &) {
        if (fd >= 0) close(fd);
        return std::nullopt;
    }
}

// 前面のウィンドウ。確認できなければ空。
inline optional<Focus> focused_window() {
    optional<Json> window = hyprland("activewindow");
    if (!window || !window->is(Json::Object)) return std::nullopt;
    const Json *address = window->find("address");
    if (!address) return std::nullopt;
    return Focus{address->is(Json::String) ? address->text : address->dump(), window->str("class")};
}

// Omarchy メニューやバーのパネルなど、キーを横取りする画面が開いているか。
inline bool menu_open() {
    optional<Json> layers = hyprland("layers");
    if (!layers || !layers->is(Json::Object)) return false;
    for (auto &monitor : layers->fields) {
        const Json *levels = monitor.second.find("levels");
        if (!levels) continue;
        for (auto &level : levels->fields)
            for (const Json &surface : level.second.items)
                if (member(KEYBOARD_LAYERS, surface.str("namespace"))) return true;
    }
    return false;
}

// 画面ロック中か。Hyprland はロックを solitaryBlockedBy の LOCK で示す。
inline bool screen_locked() {
    optional<Json> monitors = hyprland("monitors");
    if (monitors && monitors->is(Json::Array)) {
        bool decided = false;
        for (const Json &monitor : monitors->items) {
            const Json *blockers = monitor.find("solitaryBlockedBy");
            if (!blockers || blockers->is(Json::Null)) continue;
            bool workspace = false;
            for (const Json &item : blockers->items) {
                if (item.text == "LOCK") return true;
                workspace |= item.text == "WORKSPACE";
            }
            decided |= !workspace;
        }
        if (decided) return false;
    }
    try {
        // Omarchy 4 のロック画面は、シェルの一部として動く。
        const Json reply = Json::parse(run({"omarchy-shell", "lock", "status"}, 0.5));
        const Json *locked = reply.find("locked");
        return locked && locked->truthy();
    } catch (const std::exception &) {
        return false;
    }
}

inline bool is_terminal(const string &window_class) {
    string kind = lower(window_class);
    for (const string &name : TERMINALS)
        if (contains(kind, name)) return true;
    return false;
}

// 端末の Ctrl+Z はプログラムを止めてしまうので、取り消しのキーを分ける。
inline Strings key_command(const string &action, const string &window_class, const Keys &keys) {
    const string &combo = action == SEND ? keys.send : is_terminal(window_class) ? keys.undo_terminal : keys.undo;
    Strings modifiers = split(combo, "+"), command = {"wtype"};
    string key = modifiers.back();
    modifiers.pop_back();
    for (const string &m : modifiers) command.insert(command.end(), {"-M", m});
    command.insert(command.end(), {"-k", key});
    for (auto m = modifiers.rbegin(); m != modifiers.rend(); ++m) command.insert(command.end(), {"-m", *m});
    return command;
}

// 実行できたら空、できなければ画面に出す理由を返す。
inline string perform(const string &action, const optional<Focus> &focus, const Keys &keys, const string &source = "") {
    if (action == DICTATE || action == STOP) {
        dictation(action == DICTATE ? "start" : "stop", source);
        return "";
    }
    if (!focus) return "ウインドウ未確認";
    if (menu_open()) return "メニューやパネルを閉じてください";
    if (!(focused_window() == focus)) return "ウインドウが変わったため中止しました";
    run(key_command(action, focus->kind, keys));
    return "";
}
}  // namespace dvm::desktop
