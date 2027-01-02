// USB レシーバー。ボタンは音量キーとして届き、音声は普通の USB マイクとして見える。
//
// 元アプリの USB.swift と ReceiverAudio.swift にあたる。実物のレシーバーでは未確認。
#pragma once
#include <dirent.h>
#include <linux/input.h>
#include <sys/ioctl.h>

#include <algorithm>

#include "util.hpp"

namespace dvm::receiver {
constexpr int VENDOR = 0x2CA3, CONFIRMED = 0x4011;  // DJI、初代 Mic Mini のレシーバー
inline const Strings NAMES = {"wireless mic rx", "wireless microphone rx", "dji mic series mobile receiver"};

inline string known(int product) {
    return product == CONFIRMED ? "DJI Mic Mini レシーバー" : product == 0x4015 || product == 0x4115 ? "DJI レシーバー" : "";
}

struct Found {
    string path, name;
    bool confirmed;
    bool operator==(const Found &) const = default;
};

// sysfs の capabilities/key を読む。右端の語が 0 番からのキーを表す。
inline bool has_keys(const string &bitmap, std::initializer_list<int> keys) {
    std::vector<unsigned long> words;
    std::istringstream in(bitmap);
    for (string word; in >> word;) words.push_back(strtoul(word.c_str(), nullptr, 16));
    std::reverse(words.begin(), words.end());
    size_t size = sizeof(long) * 8;
    for (int key : keys)
        if (key / size >= words.size() || !(words[key / size] >> key % size & 1)) return false;
    return true;
}

// テストのときだけ、sysfs の代わりの場所を指定できる。そのときの機器は <場所>/dev/eventN。
inline string inputs_dir() {
    string other = env("DJI_VIBE_MIC_TEST_INPUTS");
    return other.empty() ? "/sys/class/input" : other;
}

// つながっているレシーバー。
inline std::vector<Found> find(const string &inputs = inputs_dir()) {
    Strings events;
    if (DIR *dir = opendir(inputs.c_str())) {
        while (dirent *entry = readdir(dir))
            if (!strncmp(entry->d_name, "event", 5)) events.push_back(entry->d_name);
        closedir(dir);
    }
    std::sort(events.begin(), events.end());
    bool real = env("DJI_VIBE_MIC_TEST_INPUTS").empty();
    std::vector<Found> found;
    for (const string &event : events) {
        auto read = [&](const string &name) {
            optional<string> text = read_file(inputs + "/" + event + "/device/" + name);
            if (!text) throw Error(name);
            return strip(*text);
        };
        try {
            if (std::stoi(read("id/vendor"), nullptr, 16) != VENDOR || std::stoi(read("id/bustype"), nullptr, 16) != 3) continue;
            int product = std::stoi(read("id/product"), nullptr, 16);
            string name = read("name"), label = lower(name);
            bool named = false;
            for (const string &hint : NAMES) named |= contains(label, hint);
            if (known(product).empty() && !named) continue;
            if (has_keys(read("capabilities/key"), {KEY_VOLUMEDOWN, KEY_VOLUMEUP}))
                found.push_back({(real ? "/dev/input/" : inputs + "/dev/") + event, known(product).empty() ? name : known(product), product == CONFIRMED});
        } catch (const std::exception &) {
        }
    }
    return found;
}

struct Edge {
    bool pressed;
    int64_t ms;
    bool operator==(const Edge &) const = default;
};

// ボタンをこのプログラムだけで受け取る。音量キーとしてほかに伝わらないようにする。
class Buttons {
public:
    explicit Buttons(const string &path) {
        fd = open(path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) throw failure(path);
        int clock = CLOCK_MONOTONIC;
        bool real = env("DJI_VIBE_MIC_TEST_INPUTS").empty();
        if ((ioctl(fd, EVIOCSCLOCKID, &clock) || ioctl(fd, EVIOCGRAB, 1)) && real) {
            Error error = failure(path);
            close(fd);
            throw error;
        }
    }
    explicit Buttons(int fd) : fd(fd) {}
    ~Buttons() { close(fd); }
    Buttons(const Buttons &) = delete;

    // timeout 秒まで待ち、押した、離したの変化を返す。抜かれたら Error。
    std::vector<Edge> read(double timeout) {
        pollfd p{fd, POLLIN, 0};
        int ready = poll(&p, 1, int(timeout * 1000));
        if (ready <= 0) return {};
        char buffer[sizeof(input_event) * 64];
        ssize_t size = ::read(fd, buffer, sizeof buffer);
        if (size < 0 && (errno == EAGAIN || errno == EINTR)) return {};
        if (size < 0) throw failure("レシーバー");
        if (size == 0) throw Error("レシーバーが外されました");
        rest.append(buffer, size);
        std::vector<Edge> edges;
        size_t offset = 0;
        for (; offset + sizeof(input_event) <= rest.size(); offset += sizeof(input_event)) {
            input_event event;
            memcpy(&event, rest.data() + offset, sizeof event);
            if (event.type != EV_KEY || (event.code != KEY_VOLUMEDOWN && event.code != KEY_VOLUMEUP) || (event.value != 0 && event.value != 1))
                continue;
            // 2 つのキーが別々に、または同時に届く。どちらかが押されている間を「押している」とする。
            bool before = down || up;
            (event.code == KEY_VOLUMEDOWN ? down : up) = event.value;
            if ((down || up) != before) edges.push_back({down || up, int64_t(event.input_event_sec) * 1000 + event.input_event_usec / 1000});
        }
        rest.erase(0, offset);
        return edges;
    }

private:
    int fd;
    bool down = false, up = false;
    string rest;
};

// レシーバーのマイクの、PipeWire での名前。なければ空。
inline string audio_source() {
    for (const string &block : split(run({"env", "LC_ALL=C", "pactl", "list", "sources"}), "\n\n")) {
        string name, text = lower(block);
        for (const string &line : lines(block)) {
            string row = strip(line);
            if (row.rfind("Name: ", 0) == 0 && row.find(' ', 6) == string::npos) name = row.substr(6);
        }
        bool ours = contains(text, "device.vendor.id = \"0x2ca3\"") || contains(text, "device.vendor.id = \"2ca3\"");
        bool monitor = name.size() >= 8 && name.compare(name.size() - 8, 8, ".monitor") == 0;
        if (!name.empty() && !monitor && ours && contains(block, "device.bus = \"usb\"")) return name;
    }
    return "";
}

// レシーバーの音声を読む。誰かが録音している間だけ動かす。48 kHz、16 ビット、1 チャンネル。
class Capture {
public:
    explicit Capture(const string &source) {
        child = spawn({"parec", "--device=" + source, "--format=s16le", "--rate=48000", "--channels=1", "--raw", "--latency-msec=20",
                       "--client-name=dji-vibe-mic"}, false);
        fcntl(child.out, F_SETFL, fcntl(child.out, F_GETFL) | O_NONBLOCK);
        heard = seconds();
    }
    ~Capture() {
        if (!gone) {
            kill(child.pid, SIGKILL);
            waitpid(child.pid, nullptr, 0);
        }
        close(child.out);
    }
    Capture(const Capture &) = delete;

    // 届いている分を out に入れる。止まっていたら Error。
    void read(std::vector<int16_t> &out) {
        out.clear();
        char buffer[65536];
        buffer[0] = keep;
        ssize_t size = ::read(child.out, buffer + odd, sizeof buffer - odd);
        if (size > 0) {
            heard = seconds();
            size += odd;
            out.resize(size / 2);
            memcpy(out.data(), buffer, size / 2 * 2);
            odd = size % 2;
            keep = buffer[size - 1];
            return;
        }
        bool failed = size == 0 || (errno != EAGAIN && errno != EINTR);
        gone = gone || waitpid(child.pid, nullptr, WNOHANG) == child.pid;
        if (failed || gone || seconds() - heard > 0.95)
            throw Error("レシーバーの音声が止まりました");
    }

private:
    Child child;
    double heard = 0;
    int odd = 0;
    char keep = 0;
    bool gone = false;
};
}  // namespace dvm::receiver
