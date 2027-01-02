// 共通の道具。時計、エラー、JSON、外部コマンド、ファイル。
#pragma once
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fstream>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

extern char **environ;

namespace dvm {
using std::optional;
using std::string;
using Strings = std::vector<string>;

// 環境や機器の都合で起きる失敗。Python 版の OSError にあたる。
struct Error : std::runtime_error {
    int code;
    explicit Error(const string &text, int code = 0) : std::runtime_error(text), code(code) {}
};
// 設定や依頼の誤り。
struct Invalid : std::runtime_error {
    using std::runtime_error::runtime_error;
};

inline Error failure(const string &what) {
    int code = errno;
    return Error(what + ": " + strerror(code), code);
}

inline int64_t now_ms() {
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000LL + t.tv_nsec / 1000000;
}
inline double seconds() {
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
inline void nap(double time) {
    timespec t{time_t(time), long((time - time_t(time)) * 1e9)};
    nanosleep(&t, nullptr);
}

inline void log(const string &text) {
    printf("%s\n", text.c_str());
    fflush(stdout);
}

inline string env(const char *name) {
    const char *value = getenv(name);
    return value ? value : "";
}
inline string home() { return env("HOME"); }
inline string runtime_dir() {
    string dir = env("XDG_RUNTIME_DIR");
    return dir.empty() ? "/run/user/" + std::to_string(getuid()) : dir;
}
inline string config_dir() {
    string dir = env("XDG_CONFIG_HOME");
    return dir.empty() ? home() + "/.config" : dir;
}
inline string state_dir() {
    string dir = env("XDG_STATE_HOME");
    return dir.empty() ? home() + "/.local/state" : dir;
}

inline optional<string> read_file(const string &path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return std::nullopt;
    std::ostringstream text;
    text << in.rdbuf();
    return text.str();
}

inline void make_dirs(const string &path, mode_t mode = 0755) {
    for (size_t i = 1; i <= path.size(); i++)
        if (i == path.size() || path[i] == '/') mkdir(path.substr(0, i).c_str(), i == path.size() ? mode : 0755);
}
inline string parent(const string &path) { return path.substr(0, path.rfind('/')); }

inline string strip(const string &text) {
    size_t a = text.find_first_not_of(" \t\r\n"), b = text.find_last_not_of(" \t\r\n");
    return a == string::npos ? "" : text.substr(a, b - a + 1);
}
inline string lower(string text) {
    for (char &c : text) c = tolower((unsigned char)c);
    return text;
}
inline Strings split(const string &text, const string &mark) {
    Strings parts;
    size_t at = 0;
    for (size_t next; (next = text.find(mark, at)) != string::npos; at = next + mark.size())
        parts.push_back(text.substr(at, next - at));
    parts.push_back(text.substr(at));
    return parts;
}
inline Strings lines(const string &text) {
    Strings found = split(text, "\n");
    if (!found.empty() && found.back().empty()) found.pop_back();
    return found;
}
inline string join(const Strings &parts, const string &mark) {
    string out;
    for (size_t i = 0; i < parts.size(); i++) out += (i ? mark : "") + parts[i];
    return out;
}
inline bool contains(const string &text, const string &part) { return text.find(part) != string::npos; }

inline string which(const string &name) {
    for (const string &dir : split(env("PATH"), ":")) {
        string path = (dir.empty() ? "." : dir) + "/" + name;
        struct stat info;
        if (!access(path.c_str(), X_OK) && !stat(path.c_str(), &info) && S_ISREG(info.st_mode)) return path;
    }
    return "";
}

// --- JSON -------------------------------------------------------------------

struct Json {
    enum Type { Null, Bool, Int, Float, String, Array, Object } type = Null;
    bool flag = false;
    int64_t whole = 0;
    double real = 0;
    string text;
    std::vector<Json> items;
    std::vector<std::pair<string, Json>> fields;

    Json() {}
    Json(bool v) : type(Bool), flag(v) {}
    Json(int v) : type(Int), whole(v) {}
    Json(int64_t v) : type(Int), whole(v) {}
    Json(double v) : type(Float), real(v) {}
    Json(const char *v) : type(String), text(v) {}
    Json(const string &v) : type(String), text(v) {}
    static Json array() { Json j; j.type = Array; return j; }
    static Json object() { Json j; j.type = Object; return j; }
    template <class T> static Json list(const std::vector<T> &values) {
        Json j = array();
        for (const T &v : values) j.items.push_back(Json(v));
        return j;
    }

    bool is(Type t) const { return type == t; }
    bool truthy() const { return type == Bool && flag; }
    double number() const { return type == Int ? double(whole) : real; }

    const Json *find(const string &key) const {
        for (auto &field : fields)
            if (field.first == key) return &field.second;
        return nullptr;
    }
    bool has(const string &key) const { return find(key) != nullptr; }
    Json &operator[](const string &key) {
        type = Object;
        for (auto &field : fields)
            if (field.first == key) return field.second;
        fields.emplace_back(key, Json());
        return fields.back().second;
    }
    // なければ Invalid。Python 版の KeyError にあたる。
    const Json &at(const string &key) const {
        const Json *found = find(key);
        if (!found) throw Invalid("'" + key + "'");
        return *found;
    }
    string str(const string &key, const string &otherwise = "") const {
        const Json *found = find(key);
        return found && found->type == String ? found->text : otherwise;
    }
    void push(Json value) { type = Array; items.push_back(std::move(value)); }

    bool operator==(const Json &o) const {
        if (type != o.type) return (type == Int || type == Float) && (o.type == Int || o.type == Float) && number() == o.number();
        switch (type) {
        case Null: return true;
        case Bool: return flag == o.flag;
        case Int: return whole == o.whole;
        case Float: return real == o.real;
        case String: return text == o.text;
        case Array: return items == o.items;
        default:
            if (fields.size() != o.fields.size()) return false;
            for (auto &field : fields) {
                const Json *other = o.find(field.first);
                if (!other || !(*other == field.second)) return false;
            }
            return true;
        }
    }
    bool operator!=(const Json &o) const { return !(*this == o); }

    static void quote(const string &s, string &out) {
        out += '"';
        for (unsigned char c : s) {
            if (c == '"') out += "\\\"";
            else if (c == '\\') out += "\\\\";
            else if (c == '\n') out += "\\n";
            else if (c == '\t') out += "\\t";
            else if (c == '\r') out += "\\r";
            else if (c < 0x20) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); out += b; }
            else out += char(c);
        }
        out += '"';
    }
    void write(string &out) const {
        switch (type) {
        case Null: out += "null"; break;
        case Bool: out += flag ? "true" : "false"; break;
        case Int: out += std::to_string(whole); break;
        case Float: {
            char b[32];
            snprintf(b, sizeof b, "%.6g", std::isfinite(real) ? real : 0.0);
            out += b;
            break;
        }
        case String: quote(text, out); break;
        case Array:
            out += '[';
            for (size_t i = 0; i < items.size(); i++) { if (i) out += ", "; items[i].write(out); }
            out += ']';
            break;
        case Object:
            out += '{';
            for (size_t i = 0; i < fields.size(); i++) {
                if (i) out += ", ";
                quote(fields[i].first, out);
                out += ": ";
                fields[i].second.write(out);
            }
            out += '}';
            break;
        }
    }
    string dump() const { string out; write(out); return out; }

    static Json parse(const string &source) {
        Reader reader{source, 0};
        Json value = reader.value(0);
        reader.space();
        if (reader.at != source.size()) throw Invalid("JSON を読めません");
        return value;
    }

private:
    struct Reader {
        const string &s;
        size_t at;
        [[noreturn]] void fail() { throw Invalid("JSON を読めません"); }
        void space() { while (at < s.size() && strchr(" \t\r\n", s[at])) at++; }
        bool take(const char *word) {
            size_t n = strlen(word);
            if (s.compare(at, n, word)) return false;
            at += n;
            return true;
        }
        static void utf8(unsigned code, string &out) {
            if (code < 0x80) out += char(code);
            else if (code < 0x800) { out += char(0xC0 | code >> 6); out += char(0x80 | (code & 63)); }
            else if (code < 0x10000) { out += char(0xE0 | code >> 12); out += char(0x80 | (code >> 6 & 63)); out += char(0x80 | (code & 63)); }
            else { out += char(0xF0 | code >> 18); out += char(0x80 | (code >> 12 & 63)); out += char(0x80 | (code >> 6 & 63)); out += char(0x80 | (code & 63)); }
        }
        unsigned hex4() {
            if (at + 4 > s.size()) fail();
            unsigned code = 0;
            for (int i = 0; i < 4; i++) {
                char c = s[at++];
                code = code * 16 + (isdigit((unsigned char)c) ? c - '0' : isxdigit((unsigned char)c) ? (c | 32) - 'a' + 10 : (fail(), 0));
            }
            return code;
        }
        string quoted() {
            string out;
            at++;
            while (true) {
                if (at >= s.size()) fail();
                char c = s[at++];
                if (c == '"') return out;
                if (c != '\\') { out += c; continue; }
                if (at >= s.size()) fail();
                switch (char e = s[at++]) {
                case 'n': out += '\n'; break;
                case 't': out += '\t'; break;
                case 'r': out += '\r'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'u': {
                    unsigned code = hex4();
                    if (code >= 0xD800 && code < 0xDC00 && take("\\u")) code = 0x10000 + ((code - 0xD800) << 10) + (hex4() - 0xDC00);
                    utf8(code, out);
                    break;
                }
                default: out += e;
                }
            }
        }
        Json value(int depth) {
            if (depth > 40) fail();
            space();
            if (at >= s.size()) fail();
            char c = s[at];
            if (c == '"') return Json(quoted());
            if (c == '{') {
                Json out = object();
                at++;
                space();
                if (at < s.size() && s[at] == '}') { at++; return out; }
                while (true) {
                    space();
                    if (at >= s.size() || s[at] != '"') fail();
                    string key = quoted();
                    space();
                    if (at >= s.size() || s[at++] != ':') fail();
                    out[key] = value(depth + 1);
                    space();
                    if (at < s.size() && s[at] == ',') { at++; continue; }
                    if (at < s.size() && s[at] == '}') { at++; return out; }
                    fail();
                }
            }
            if (c == '[') {
                Json out = array();
                at++;
                space();
                if (at < s.size() && s[at] == ']') { at++; return out; }
                while (true) {
                    out.items.push_back(value(depth + 1));
                    space();
                    if (at < s.size() && s[at] == ',') { at++; continue; }
                    if (at < s.size() && s[at] == ']') { at++; return out; }
                    fail();
                }
            }
            if (take("true")) return Json(true);
            if (take("false")) return Json(false);
            if (take("null")) return Json();
            size_t end = at;
            bool real = false;
            while (end < s.size() && (isdigit((unsigned char)s[end]) || strchr("+-.eE", s[end]))) real |= !!strchr(".eE", s[end++]);
            if (end == at) fail();
            string number = s.substr(at, end - at);
            at = end;
            try {
                return real ? Json(std::stod(number)) : Json(int64_t(std::stoll(number)));
            } catch (const std::exception &) { fail(); }
        }
    };
};

// --- 外部コマンド -----------------------------------------------------------

using Environment = std::vector<std::pair<string, string>>;

struct Child {
    pid_t pid = -1;
    int out = -1, err = -1;
};

// 標準入力は閉じ、標準出力 (と、求められれば標準エラー) をパイプで受ける。
inline Child spawn(const Strings &command, bool capture_errors, const Environment &extra = {}) {
    int out[2], err[2] = {-1, -1};
    if (pipe2(out, O_CLOEXEC)) throw failure(command[0]);
    if (capture_errors && pipe2(err, O_CLOEXEC)) { close(out[0]); close(out[1]); throw failure(command[0]); }
    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0);
    posix_spawn_file_actions_adddup2(&actions, out[1], 1);
    if (capture_errors) posix_spawn_file_actions_adddup2(&actions, err[1], 2);
    else posix_spawn_file_actions_addopen(&actions, 2, "/dev/null", O_WRONLY, 0);
    std::vector<char *> args, vars;
    for (const string &arg : command) args.push_back(const_cast<char *>(arg.c_str()));
    args.push_back(nullptr);
    Strings kept;
    if (!extra.empty()) {
        for (char **e = environ; *e; e++) {
            string item = *e, name = item.substr(0, item.find('='));
            bool replaced = false;
            for (auto &pair : extra) replaced |= pair.first == name;
            if (!replaced) kept.push_back(item);
        }
        for (auto &pair : extra) kept.push_back(pair.first + "=" + pair.second);
        for (string &item : kept) vars.push_back(item.data());
        vars.push_back(nullptr);
    }
    Child child;
    int code = posix_spawnp(&child.pid, args[0], &actions, nullptr, args.data(), extra.empty() ? environ : vars.data());
    posix_spawn_file_actions_destroy(&actions);
    close(out[1]);
    if (capture_errors) close(err[1]);
    if (code) {
        close(out[0]);
        if (capture_errors) close(err[0]);
        throw Error(command[0] + ": " + strerror(code), code);
    }
    child.out = out[0];
    child.err = err[0];
    return child;
}

struct Done {
    int code;
    string out, err;
};

// 終わるまで待つ。起動できないときと時間切れは Error。終了コードは呼び出し側が見る。
inline Done finish(const Strings &command, double timeout = 5.0, const Environment &extra = {}) {
    Child child = spawn(command, true, extra);
    Done done{0, "", ""};
    double deadline = seconds() + timeout;
    int status = 0;
    bool exited = false, expired = false;
    int fds[2] = {child.out, child.err};
    string *texts[2] = {&done.out, &done.err};
    while (fds[0] >= 0 || fds[1] >= 0) {
        pollfd polls[2] = {{fds[0], POLLIN, 0}, {fds[1], POLLIN, 0}};
        // 本体が終わった後は、残りを読むだけにする。出力を握ったままの子がいても待たない。
        int ready = poll(polls, 2, exited ? 0 : 20);
        for (int i = 0; i < 2 && ready > 0; i++) {
            if (fds[i] < 0 || !polls[i].revents) continue;
            char buffer[4096];
            ssize_t n = read(fds[i], buffer, sizeof buffer);
            if (n > 0) texts[i]->append(buffer, n);
            else if (n == 0 || errno != EINTR) { close(fds[i]); fds[i] = -1; }
        }
        if (exited && ready <= 0) break;
        if (!exited && waitpid(child.pid, &status, WNOHANG) == child.pid) exited = true;
        if (!exited && seconds() > deadline) { expired = true; break; }
    }
    for (int fd : fds)
        if (fd >= 0) close(fd);
    if (!exited) {
        if (expired) kill(child.pid, SIGKILL);
        waitpid(child.pid, &status, 0);
    }
    if (expired) throw Error(command[0] + ": 時間切れ");
    done.code = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
    return done;
}

// 出力を返す。失敗や時間切れは Error。
inline string run(const Strings &command, double timeout = 5.0, const Environment &extra = {}) {
    Done done = finish(command, timeout, extra);
    if (done.code) {
        string reason = strip(done.err);
        if (reason.size() > 200) reason = reason.substr(reason.size() - 200);
        throw Error(command[0] + ": " + (reason.empty() ? std::to_string(done.code) : reason));
    }
    return done.out;
}

// --- ソケット ---------------------------------------------------------------

inline int unix_socket(const string &path, bool listening) {
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    if (path.size() >= sizeof address.sun_path) throw Error("パスが長すぎます: " + path);
    strcpy(address.sun_path, path.c_str());
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) throw failure("socket");
    if (listening ? bind(fd, (sockaddr *)&address, sizeof address) || listen(fd, 16)
                  : connect(fd, (sockaddr *)&address, sizeof address)) {
        Error error = failure(path);
        close(fd);
        throw error;
    }
    return fd;
}

inline void set_timeout(int fd, int option, double time) {
    timeval value{time_t(time), suseconds_t((time - time_t(time)) * 1e6)};
    setsockopt(fd, SOL_SOCKET, option, &value, sizeof value);
}

inline bool send_all(int fd, const string &data) {
    size_t sent = 0;
    while (sent < data.size()) {
        ssize_t n = send(fd, data.data() + sent, data.size() - sent, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            return false;
        }
        sent += n;
    }
    return true;
}

// 1 行ずつ読む。timeout 秒 (負なら無期限) 以内に届かなければ false。
struct LineReader {
    int fd;
    string rest;
    bool line(string &out, double timeout) {
        double deadline = seconds() + timeout;
        while (true) {
            size_t end = rest.find('\n');
            if (end != string::npos) {
                out = rest.substr(0, end);
                rest.erase(0, end + 1);
                return true;
            }
            if (rest.size() > (1 << 20)) return false;
            pollfd p{fd, POLLIN, 0};
            int wait = timeout < 0 ? -1 : std::max(0, int((deadline - seconds()) * 1000));
            int ready = poll(&p, 1, wait);
            if (ready < 0 && errno == EINTR) continue;
            if (ready <= 0) return false;
            char buffer[4096];
            ssize_t n = recv(fd, buffer, sizeof buffer, 0);
            if (n <= 0) return false;
            rest.append(buffer, n);
        }
    }
};

// --- SHA-256 と乱数 ---------------------------------------------------------

inline string sha256(const string &input) {
    static const uint32_t k[64] = {
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be,
        0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa,
        0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85,
        0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
        0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f,
        0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
    uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    string data = input;
    uint64_t bits = uint64_t(input.size()) * 8;
    data += char(0x80);
    while (data.size() % 64 != 56) data += char(0);
    for (int i = 7; i >= 0; i--) data += char(bits >> (8 * i));
    auto rotate = [](uint32_t x, int n) { return x >> n | x << (32 - n); };
    for (size_t block = 0; block < data.size(); block += 64) {
        uint32_t w[64];
        for (int i = 0; i < 16; i++) {
            const unsigned char *p = (const unsigned char *)data.data() + block + 4 * i;
            w[i] = uint32_t(p[0]) << 24 | p[1] << 16 | p[2] << 8 | p[3];
        }
        for (int i = 16; i < 64; i++) {
            uint32_t a = rotate(w[i - 15], 7) ^ rotate(w[i - 15], 18) ^ w[i - 15] >> 3;
            uint32_t b = rotate(w[i - 2], 17) ^ rotate(w[i - 2], 19) ^ w[i - 2] >> 10;
            w[i] = w[i - 16] + a + w[i - 7] + b;
        }
        uint32_t v[8];
        memcpy(v, h, sizeof v);
        for (int i = 0; i < 64; i++) {
            uint32_t s1 = rotate(v[4], 6) ^ rotate(v[4], 11) ^ rotate(v[4], 25);
            uint32_t t1 = v[7] + s1 + ((v[4] & v[5]) ^ (~v[4] & v[6])) + k[i] + w[i];
            uint32_t s0 = rotate(v[0], 2) ^ rotate(v[0], 13) ^ rotate(v[0], 22);
            uint32_t t2 = s0 + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
            memmove(v + 1, v, 7 * sizeof *v);
            v[4] += t1;
            v[0] = t1 + t2;
        }
        for (int i = 0; i < 8; i++) h[i] += v[i];
    }
    char out[65];
    for (int i = 0; i < 8; i++) snprintf(out + 8 * i, 9, "%08x", h[i]);
    return out;
}

inline string random_hex() {
    unsigned char bytes[16];
    if (getrandom(bytes, sizeof bytes, 0) != sizeof bytes) throw failure("getrandom");
    char out[33];
    for (int i = 0; i < 16; i++) snprintf(out + 2 * i, 3, "%02x", bytes[i]);
    return out;
}
}  // namespace dvm
