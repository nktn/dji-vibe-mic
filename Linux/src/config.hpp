// 設定ファイル (config.toml) と、調整などの記録 (state.json)。
#pragma once
#include <mutex>
#include <set>

#include "gestures.hpp"

namespace dvm {
// 設定ファイルに使う範囲の TOML を読む。文字列、数、真偽、配列、表。複数行の文字列と日時は扱わない。
struct Toml {
    const string &s;
    size_t at = 0;

    static Json parse(const string &text) {
        Toml reader{text};
        Json root = Json::object();
        Json *table = &root;
        while (true) {
            reader.blank(true);
            if (reader.at >= text.size()) return root;
            if (text[reader.at] == '[') {
                reader.at++;
                if (reader.peek() == '[') reader.fail("表の配列には対応していません");
                table = &root;
                for (const string &key : reader.keys()) table = &child(*table, key);
                reader.expect(']');
            } else {
                Strings path = reader.keys();
                reader.expect('=');
                Json *target = table;
                for (size_t i = 0; i + 1 < path.size(); i++) target = &child(*target, path[i]);
                if (target->has(path.back())) reader.fail(path.back() + " が 2 回書かれています");
                (*target)[path.back()] = reader.value(0);
            }
            reader.blank(false);
            if (reader.at < text.size() && text[reader.at] != '\n') reader.fail("行の終わりを読めません");
        }
    }

private:
    [[noreturn]] void fail(const string &why) {
        int line = 1;
        for (size_t i = 0; i < at && i < s.size(); i++) line += s[i] == '\n';
        throw Invalid(std::to_string(line) + " 行目: " + why);
    }
    static Json &child(Json &table, const string &key) {
        if (!table.has(key)) table[key] = Json::object();
        Json &next = table[key];
        if (!next.is(Json::Object)) throw Invalid(key + " は表ではありません");
        return next;
    }
    char peek() const { return at < s.size() ? s[at] : '\0'; }
    // 空白とコメントを飛ばす。newlines が真なら改行も。
    void blank(bool newlines) {
        while (at < s.size()) {
            char c = s[at];
            if (c == '#') while (at < s.size() && s[at] != '\n') at++;
            else if (c == ' ' || c == '\t' || c == '\r' || (newlines && c == '\n')) at++;
            else break;
        }
    }
    void expect(char c) {
        blank(false);
        if (peek() != c) fail(string("「") + c + "」がありません");
        at++;
    }
    Strings keys() {
        Strings path;
        while (true) {
            blank(false);
            char c = peek();
            if (c == '"' || c == '\'') {
                path.push_back(quoted());
            } else {
                size_t begin = at;
                while (isalnum((unsigned char)peek()) || peek() == '_' || peek() == '-') at++;
                if (at == begin) fail("項目の名前を読めません");
                path.push_back(s.substr(begin, at - begin));
            }
            blank(false);
            if (peek() != '.') return path;
            at++;
        }
    }
    string quoted() {
        char mark = s[at++];
        if (s.compare(at, 2, string(2, mark)) == 0) fail("複数行の文字列には対応していません");
        string out;
        while (true) {
            if (at >= s.size() || s[at] == '\n') fail("文字列が閉じていません");
            char c = s[at++];
            if (c == mark) return out;
            if (c != '\\' || mark == '\'') { out += c; continue; }
            char e = at < s.size() ? s[at++] : '\0';
            if (e == 'n') out += '\n';
            else if (e == 't') out += '\t';
            else if (e == 'r') out += '\r';
            else if (e == '"' || e == '\\') out += e;
            else fail("文字列の \\ を読めません");
        }
    }
    Json value(int depth) {
        if (depth > 8) fail("入れ子が深すぎます");
        blank(false);
        char c = peek();
        if (c == '"' || c == '\'') return Json(quoted());
        if (c == '[') {
            at++;
            Json out = Json::array();
            while (true) {
                blank(true);
                if (peek() == ']') { at++; return out; }
                out.items.push_back(value(depth + 1));
                blank(true);
                if (peek() == ',') at++;
                else if (peek() != ']') fail("配列が閉じていません");
            }
        }
        if (c == '{') {
            at++;
            Json out = Json::object();
            blank(false);
            if (peek() == '}') { at++; return out; }
            while (true) {
                Strings path = keys();
                expect('=');
                Json *target = &out;
                for (size_t i = 0; i + 1 < path.size(); i++) target = &child(*target, path[i]);
                (*target)[path.back()] = value(depth + 1);
                blank(false);
                if (peek() == ',') { at++; continue; }
                if (peek() == '}') { at++; return out; }
                fail("表が閉じていません");
            }
        }
        size_t begin = at;
        while (at < s.size() && !strchr(" \t\r\n,]}#", s[at])) at++;
        string word = s.substr(begin, at - begin);
        if (word == "true") return Json(true);
        if (word == "false") return Json(false);
        string digits;
        for (char d : word)
            if (d != '_') digits += d;
        char *end = nullptr;
        if (!digits.empty() && digits.find_first_not_of("+-0123456789") == string::npos) {
            long long whole = strtoll(digits.c_str(), &end, 10);
            if (!*end) return Json(int64_t(whole));
        } else if (!digits.empty() && digits.find_first_not_of("+-0123456789.eE") == string::npos) {
            double real = strtod(digits.c_str(), &end);
            if (!*end) return Json(real);
        }
        at = begin;
        fail("値を読めません");
    }
};

inline const Strings CONNECTIONS = {"bluetooth_first", "receiver_first", "bluetooth", "receiver"};
inline const Strings MODIFIERS = {"shift", "ctrl", "alt", "logo", "altgr"};
inline const Strings KEY_NAMES = {"send", "undo", "undo_terminal"};

struct Keys {
    string send = "Return", undo = "ctrl+z", undo_terminal = "ctrl+underscore";
    bool operator==(const Keys &) const = default;
};

struct Values {
    bool dictation_only = false;
    Strings order = ACTIONS;
    string pace = "normal";
    double gain_db = 6;
    string transmitter;
    string connection = "bluetooth_first";
    Keys keys;
    bool operator==(const Values &) const = default;
};

inline bool member(const Strings &all, const string &one) { return std::find(all.begin(), all.end(), one) != all.end(); }

inline void check_key(const string &combo) {
    Strings parts = split(combo, "+");
    string key = parts.back();
    parts.pop_back();
    bool plain = !key.empty();
    for (unsigned char c : key) plain = plain && (isalnum(c) || c == '_') && c < 0x80;
    bool modifiers_ok = true;
    for (const string &m : parts) modifiers_ok = modifiers_ok && member(MODIFIERS, m);
    if (!plain || !modifiers_ok) throw Invalid("キー '" + combo + "' を読めません。例: Return、ctrl+z");
    std::set<string> unique(parts.begin(), parts.end());
    if (unique.size() != parts.size()) throw Invalid("キー '" + combo + "' に同じ修飾キーがあります");
    unique.erase("shift");
    if (key.size() == 1 && unique.empty())
        throw Invalid("キー '" + combo + "' は文字が入力されてしまいます。ctrl などと組み合わせてください");
}

inline Values validate(const Json &data) {
    static const Strings known = {"dictation_only", "order", "pace", "gain_db", "transmitter", "connection", "keys"};
    Strings unknown;
    for (auto &field : data.fields)
        if (!member(known, field.first)) unknown.push_back(field.first);
    if (!unknown.empty()) {
        std::sort(unknown.begin(), unknown.end());
        throw Invalid("知らない項目です: " + join(unknown, ", "));
    }
    Values values;
    if (const Json *v = data.find("dictation_only")) {
        if (!v->is(Json::Bool)) throw Invalid("dictation_only は true か false にしてください");
        values.dictation_only = v->flag;
    }
    if (const Json *v = data.find("pace")) {
        if (!v->is(Json::String) || !pace_named(v->text)) throw Invalid("pace は fast, normal, relaxed のどれかにしてください");
        values.pace = v->text;
    }
    if (const Json *v = data.find("order")) {
        Strings order, sorted;
        if (v->is(Json::Array))
            for (const Json &item : v->items) order.push_back(item.is(Json::String) ? item.text : item.dump());
        sorted = order;
        std::sort(sorted.begin(), sorted.end());
        if (!v->is(Json::Array) || sorted != Strings{DICTATE, SEND, UNDO})
            throw Invalid("order には dictate, send, undo を 1 つずつ書いてください");
        values.order = order;
    }
    if (const Json *v = data.find("gain_db")) {
        if (!(v->is(Json::Int) || v->is(Json::Float)) || !(-30 <= v->number() && v->number() <= 20))
            throw Invalid("gain_db は -30 から 20 の数にしてください");
        values.gain_db = v->number();
    }
    if (const Json *v = data.find("connection")) {
        if (!v->is(Json::String) || !member(CONNECTIONS, v->text))
            throw Invalid("connection は " + join(CONNECTIONS, ", ") + " のどれかにしてください");
        values.connection = v->text;
    }
    if (const Json *v = data.find("transmitter")) {
        string address = v->is(Json::String) ? v->text : "?";
        bool ok = address.empty() || address.size() == 17;
        for (size_t i = 0; ok && i < address.size(); i++)
            ok = i % 3 == 2 ? address[i] == ':' : (isdigit((unsigned char)address[i]) || (address[i] >= 'A' && address[i] <= 'F'));
        if (!ok) throw Invalid("transmitter は AA:BB:CC:DD:EE:FF の形にしてください");
        values.transmitter = address;
    }
    if (const Json *v = data.find("keys")) {
        bool ok = v->is(Json::Object);
        for (auto &field : v->fields) ok = ok && member(KEY_NAMES, field.first) && field.second.is(Json::String);
        if (!ok) throw Invalid("keys に書けるのは " + join(KEY_NAMES, ", ") + " です");
        values.keys.send = v->str("send", values.keys.send);
        values.keys.undo = v->str("undo", values.keys.undo);
        values.keys.undo_terminal = v->str("undo_terminal", values.keys.undo_terminal);
    }
    for (const string *combo : {&values.keys.send, &values.keys.undo, &values.keys.undo_terminal}) check_key(*combo);
    if (values.keys.send == values.keys.undo || values.keys.send == values.keys.undo_terminal)
        throw Invalid("送信と取り消しに同じキーは使えません");
    return values;
}

inline const char *TEMPLATE = R"(# DJI Vibe Mic の設定。保存すると、すぐに反映します。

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
)";

// 複数のスレッドから読まれる。値はコピーで渡す。
class Config {
public:
    string path, state;

    explicit Config(string path_ = "", string state_ = "")
        : path(path_.empty() ? config_dir() + "/dji-vibe-mic/config.toml" : path_),
          state(state_.empty() ? state_dir() + "/dji-vibe-mic/state.json" : state_) {
        reload();
    }

    Values values() const { std::lock_guard lock(mutex); return current; }
    string error() const { std::lock_guard lock(mutex); return problem; }
    // 接続中のマイク。調整はマイクごとに覚える。
    string address() const { std::lock_guard lock(mutex); return device; }
    void set_address(const string &value) { std::lock_guard lock(mutex); device = value; }

    // ファイルが変わっていれば読み直し、設定が変わったら true。誤りがあれば前の設定のまま。
    bool reload() {
        std::lock_guard lock(mutex);
        struct stat info;
        bool exists = !stat(path.c_str(), &info);
        string stamp = exists ? std::to_string(info.st_mtim.tv_sec) + "." + std::to_string(info.st_mtim.tv_nsec) + "." + std::to_string(info.st_size) : "";
        if (loaded && stamp == seen) return false;
        loaded = true;
        seen = stamp;
        Values next;
        try {
            if (exists) {
                optional<string> text = read_file(path);
                if (!text) throw Invalid("ファイルを開けません");
                next = validate(Toml::parse(*text));
            }
        } catch (const std::exception &error) {
            problem = string("設定を読めません: ") + error.what();
            return false;
        }
        problem.clear();
        bool changed = !(next == current);
        current = next;
        return changed;
    }

    // 説明つきの設定ファイルがなければ作る。
    void create() {
        if (access(path.c_str(), F_OK) == 0) return;
        make_dirs(parent(path));
        std::ofstream(path) << TEMPLATE;
    }

    // ここから下は state.json。マイクのアドレスそのものは残さない。
    optional<int> delay() {
        std::lock_guard lock(mutex);
        if (device.empty()) return std::nullopt;
        string key = profile();
        const Json saved = load();
        const Json *found = saved.find(key);
        if (!found || !found->is(Json::Int) || found->whole < 0 || found->whole > MAX_DELAY) return std::nullopt;
        return int(found->whole);
    }
    void save_delay(optional<int> value) {
        std::lock_guard lock(mutex);
        store(profile(), value ? Json(*value) : Json());
    }
    bool calibrated() { return delay().has_value(); }
    Timing timing() {
        optional<int> saved = delay();
        std::lock_guard lock(mutex);
        return Timing{current.pace, current.order, saved.value_or(DEFAULT_DELAY), true};
    }
    bool paused() {
        std::lock_guard lock(mutex);
        const Json saved = load();
        const Json *found = saved.find("paused");
        return found && found->truthy();
    }
    void set_paused(bool value) {
        std::lock_guard lock(mutex);
        store("paused", Json(value));
    }

private:
    mutable std::recursive_mutex mutex;
    Values current;
    string problem, seen, device;
    bool loaded = false;

    Json load() {
        try {
            optional<string> text = read_file(state);
            Json saved = text ? Json::parse(*text) : Json::object();
            return saved.is(Json::Object) ? saved : Json::object();
        } catch (const Invalid &) {
            return Json::object();
        }
    }
    void store(const string &key, const Json &value) {
        Json saved = load(), kept = Json::object();
        saved[key] = value;
        for (auto &field : saved.fields)
            if (!field.second.is(Json::Null)) kept[field.first] = field.second;
        make_dirs(parent(state));
        string temporary = state.substr(0, state.rfind('.')) + ".tmp";
        std::ofstream(temporary) << kept.dump() << "\n";
        if (rename(temporary.c_str(), state.c_str())) throw failure(state);
    }
    string profile() {
        string salt = load().str("salt");
        if (salt.empty()) {
            salt = random_hex();
            store("salt", Json(salt));
        }
        return "delay." + current.pace + "." + sha256(salt + device).substr(0, 24);
    }
};
}  // namespace dvm
