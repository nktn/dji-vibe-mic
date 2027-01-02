// LC3 の復号、音量の調整、仮想マイク。
#pragma once
#include <dlfcn.h>
#include <sys/ioctl.h>

#include <algorithm>
#include <atomic>
#include <cstddef>
#include <mutex>

#include "util.hpp"

namespace dvm {
constexpr int RATE = 48000, FRAME_US = 5000, SAMPLES = 240, MAX_CONCEAL = 4;
inline const string SOURCE = "dji_vibe_mic";

// 16 bit の値から、音量を上げた後の値を引く表。添字は符号なしに読み替えた値。
// 元アプリの Audio.swift と同じく、最大の 75% を超えた分だけをなだらかに抑える。
inline std::vector<int16_t> gain_table(double gain_db) {
    double gain = std::pow(10, gain_db / 20) / 32768;
    std::vector<int16_t> table(65536);
    for (int sample = -32768; sample < 32768; sample++) {
        double value = std::abs(sample) * gain;
        if (value > 0.75) value = 1 - 0.25 / (1 + 4 * (value - 0.75));
        table[uint16_t(sample)] = int16_t(std::lround(value * 32767) * (sample >= 0 ? 1 : -1));
    }
    return table;
}

// 元アプリのレベル表示と同じ 0〜1 の値。-60 dB 以下を 0 とする。
inline double level(const int16_t *samples, size_t count) {
    if (!count) return 0;
    double sum = 0;
    for (size_t i = 0; i < count; i++) sum += double(samples[i]) * samples[i];
    double rms = std::sqrt(sum / count) / 32768;
    return std::min(1.0, std::max(0.0, (20 * std::log10(std::max(rms, 1e-5)) + 60) / 60));
}

// liblc3 は実行時に読み込む。なくてもボタンは使える。
class Decoder {
public:
    int concealed = 0;

    explicit Decoder(double gain_db = 6, const string &path = "") {
        set_gain(gain_db);
        Strings names = {path.empty() ? env("LIBLC3") : path, "liblc3.so.1", "liblc3.so"};
        void *lib = nullptr;
        for (const string &name : names)
            if (!name.empty() && (lib = dlopen(name.c_str(), RTLD_NOW))) break;
        if (!lib) throw Error("liblc3 がありません (sudo pacman -S liblc3)");
        auto size = (unsigned (*)(int, int))dlsym(lib, "lc3_decoder_size");
        setup = (void *(*)(int, int, int, void *))dlsym(lib, "lc3_setup_decoder");
        decode_frame = (int (*)(void *, const void *, int, int, void *, int))dlsym(lib, "lc3_decode");
        if (!size || !setup || !decode_frame) throw Error("liblc3 を使えません");
        unsigned bytes = size(FRAME_US, RATE);
        if (!bytes) throw Error("この liblc3 は 5 ms フレームに未対応です");
        memory.resize(bytes / sizeof(max_align_t) + 2);
        reset();
    }

    void set_gain(double gain_db) { gain = gain_table(gain_db); }

    void reset() {
        previous = -1;
        handle = setup(FRAME_US, RATE, 0, memory.data());
        if (!handle) throw Error("liblc3 を初期化できません");
    }

    // 16 bit の PCM を out の末尾に足す。短い欠落は補間する。
    void decode(uint8_t sequence, const uint8_t *payload, int size, std::vector<int16_t> &out) {
        if (previous >= 0) {
            int missing = ((sequence - previous) & 0xFF) - 1;
            if (missing < 0) return;
            if (missing > MAX_CONCEAL) reset();
            else
                for (int i = 0; i < missing; i++) one(nullptr, 0, out);
        }
        previous = sequence;
        one(payload, size, out);
    }

private:
    std::vector<int16_t> gain;
    std::vector<max_align_t> memory;
    void *handle = nullptr;
    void *(*setup)(int, int, int, void *) = nullptr;
    int (*decode_frame)(void *, const void *, int, int, void *, int) = nullptr;
    int previous = -1;

    void one(const uint8_t *payload, int size, std::vector<int16_t> &out) {
        int16_t pcm[SAMPLES];
        int code = decode_frame(handle, payload, size, 0, pcm, 1);
        concealed += code != 0;
        size_t at = out.size();
        out.resize(at + SAMPLES);
        if (code < 0) {
            std::fill(out.begin() + at, out.end(), 0);
            return;
        }
        for (int i = 0; i < SAMPLES; i++) out[at + i] = gain[uint16_t(pcm[i])];
    }
};

// PipeWire の pipe-source。誰も録音していない間は復号せず、無音だけを置く。
class VirtualMic {
public:
    static constexpr int SILENCE = 4096;  // 約 43 ms。待機中に置いておく量で、減れば誰かが読んでいる
    static constexpr int LIMIT = 12288;   // 約 128 ms。ここまでたまったら読み手はいない
    string path;
    std::atomic<int> failures{0};

    explicit VirtualMic(const string &directory = "") : path((directory.empty() ? runtime_dir() + "/dji-vibe-mic" : directory) + "/audio.fifo") {}
    ~VirtualMic() { close(); }

    bool ready() const { return fd.load() >= 0; }
    bool reading() const { return listening.load(); }

    // 使える状態なら true。失敗したら 10 秒おきに作り直す。
    bool ensure() {
        std::lock_guard guard(opening);
        if (ready()) return true;
        if (seconds() < retry_at) return false;
        try {
            open();
            problem.clear();
        } catch (const std::exception &error) {  // 音声が使えなくてもボタンは動かし続ける
            shut();
            failures++;
            retry_at = seconds() + 10;
            if (problem != error.what()) {
                problem = error.what();
                log("仮想マイクを作れません: " + problem);
            }
        }
        return ready();
    }

    // PipeWire の再起動などで消えていたら閉じる。次の ensure で作り直す。
    void check() {
        std::lock_guard guard(opening);
        if (!ready()) return;
        bool alive = false;
        try {
            alive = member_of(modules(), module);
        } catch (const std::exception &) {
        }
        if (!alive) shut();
    }

    // 録音しているアプリがあるか。
    bool wanted() {
        std::lock_guard guard(lock);
        if (fd < 0) return false;
        if (!listening) listening = waiting() < SILENCE;
        return listening;
    }

    void write(const int16_t *pcm, size_t samples) {
        std::lock_guard guard(lock);
        if (fd < 0 || !samples) return;
        if (waiting() + int(samples * 2) > LIMIT) {
            mute();
            return;
        }
        if (::write(fd, pcm, samples * 2) < 0 && errno == EAGAIN) mute();
    }

    void close() {
        std::lock_guard guard(opening);
        shut();
    }

    // FIFO だけを開く。pactl には触れない。
    void attach() {
        make_fifo();
        // 読み出しもできる形で開き、たまった古い音をこちらで捨てられるようにする。
        int opened = ::open(path.c_str(), O_RDWR | O_NONBLOCK | O_CLOEXEC);
        if (opened < 0) throw failure(path);
        fcntl(opened, F_SETPIPE_SZ, 16384);
        fd = opened;
        mute();
    }

private:
    std::atomic<int> fd{-1};
    std::atomic<bool> listening{false};
    string module, problem;
    std::recursive_mutex lock;
    std::mutex opening;  // 作る、確かめる、閉じるを 1 つずつ行う
    double retry_at = 0;

    void make_fifo() {
        struct stat info;
        bool exists = !stat(path.c_str(), &info);
        if (exists && !S_ISFIFO(info.st_mode)) throw Error(path + " が FIFO ではありません");
        if (!exists && mkfifo(path.c_str(), 0600)) throw failure(path);
    }

    void shut() {
        {
            std::lock_guard guard(lock);
            int old = fd.exchange(-1);
            listening = false;
            if (old >= 0) ::close(old);
        }
        if (!module.empty()) {
            try {
                run({"pactl", "unload-module", module});
            } catch (const std::exception &) {
            }
        }
        module.clear();
    }

    static bool member_of(const Strings &all, const string &one) { return std::find(all.begin(), all.end(), one) != all.end(); }

    static Strings modules() {
        Strings found;
        for (const string &line : lines(run({"pactl", "list", "short", "modules"})))
            if (contains(line + " ", "source_name=" + SOURCE + " ")) found.push_back(split(line, "\t")[0]);
        return found;
    }

    void open() {
        shut();
        make_dirs(parent(path), 0700);
        make_fifo();
        for (const string &old : modules()) run({"pactl", "unload-module", old});
        module = strip(run({"pactl", "load-module", "module-pipe-source", "source_name=" + SOURCE, "file=" + path, "format=s16le",
                            "rate=" + std::to_string(RATE), "channels=1", "source_properties=device.description=DJI-Vibe-Mic"}));
        attach();
        // 音量は復号時に上げてある。以前の音量が復元されて二重にならないよう 100% に戻す。
        run({"pactl", "set-source-volume", SOURCE, "100%"});
    }

    int waiting() {
        int count = 0;
        ioctl(fd, FIONREAD, &count);
        return count;
    }

    // たまった音を無音に置き換える。次の録音に前の音が混ざらない。
    void mute() {
        std::lock_guard guard(lock);
        listening = false;
        char buffer[4096];
        while (read(fd, buffer, sizeof buffer) > 0) {
        }
        static const char silence[SILENCE] = {};
        if (::write(fd, silence, sizeof silence) < 0) {
        }
    }
};
}  // namespace dvm
