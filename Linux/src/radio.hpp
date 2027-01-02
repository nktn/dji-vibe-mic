// シリアル通信のバイト列を音声フレームとボタン報告に分ける。
//
// 元アプリの Sources/RemoteCore/Radio.swift の移植。報告が欠けたり壊れたりしたときは
// 途切れ (discontinuity) を出し、進行中の操作を取り消させる。
#pragma once
#include <array>

#include "util.hpp"

namespace dvm {
constexpr int FRAME_MS = 5, REPORT_FRAMES = 22, VOICE_BYTES = 111;
constexpr int REPORT_MS = FRAME_MS * REPORT_FRAMES;
constexpr int MAX_FRAMES = 8;

// ボタンの報告か、途切れ。
struct Signal {
    bool pressed;
    int64_t ms;
    bool broken = false;
    bool operator==(const Signal &o) const { return pressed == o.pressed && ms == o.ms && broken == o.broken; }
};
inline Signal button(bool pressed, int64_t ms) { return {pressed, ms, false}; }
inline Signal discontinuity(int64_t ms) { return {false, ms, true}; }

struct Voice {
    uint8_t sequence;
    std::array<uint8_t, VOICE_BYTES> payload;
};

inline uint8_t checksum(const uint8_t *data, size_t size) {
    uint8_t crc = 0x77;
    for (size_t i = 0; i < size; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) crc = (crc >> 1) ^ (crc & 1 ? 0x8C : 0);
    }
    return crc;
}

struct Radio {
    std::vector<uint8_t> buf, status;
    int previous = -1, last_control = -1;
    bool synchronized = false;
    int64_t elapsed = 0;
    int reports = 0, interruptions = 0;
    // feed のたびに入れ替わる結果。
    std::vector<Voice> voice;
    std::vector<Signal> signals;

    void feed(const uint8_t *data, size_t size) {
        voice.clear();
        signals.clear();
        buf.insert(buf.end(), data, data + size);
        size_t i = 0;
        while (i < buf.size()) {
            if (buf[i] != 0xAA) {
                invalidate();
                i++;
                continue;
            }
            if (buf.size() - i < 3) break;
            unsigned word = buf[i + 1] << 8 | buf[i + 2];
            unsigned count = word >> 10;
            if (count > MAX_FRAMES) {
                invalidate();
                i++;
                continue;
            }
            size_t end = i + 3 + 125 * count + (word & 0x3FF);
            if (end >= buf.size()) break;
            if (buf[end] != 0xA5) {
                invalidate();
                i++;
                continue;
            }
            for (unsigned n = 0; n < count; n++) frame(&buf[i + 3 + 125 * n]);
            i = end + 1;
        }
        buf.erase(buf.begin(), buf.begin() + i);
    }

private:
    void frame(const uint8_t *f) {
        int number = f[12], control = f[11];
        bool known = f[6] == 0x55 && f[10] == 0x10;
        if (previous >= 0) {
            int step = (number - previous) & 0xFF;
            if (step == 0) {
                // 完全な重複は無害。中身が違うなら信用しない。
                if (!known || last_control != control) invalidate();
                return;
            }
            if (step != 1) invalidate();
        }
        previous = number;
        last_control = control;
        elapsed += FRAME_MS;
        if (!known) {
            invalidate();
            return;
        }
        Voice v;
        v.sequence = number;
        memcpy(v.payload.data(), f + 13, VOICE_BYTES);
        voice.push_back(v);
        collect(control);
    }

    void invalidate() {
        status.clear();
        if (synchronized) {
            synchronized = false;
            interruptions++;
            signals.push_back(discontinuity(elapsed));
        }
    }

    void collect(uint8_t octet) {
        if (status.empty() && octet != 0x55) {
            invalidate();
            return;
        }
        status.push_back(octet);
        if (status.size() < size_t(REPORT_FRAMES)) return;
        std::vector<uint8_t> s = status;
        if ((s[1] & 0x7F) == REPORT_FRAMES && s[7] == 1 && s[8] == 0x77 && s[12] <= 1 &&
            s[9] == checksum(&s[10], s.size() - 10)) {
            status.clear();
            synchronized = true;
            reports++;
            signals.push_back(button(s[12] == 1, elapsed));
        } else {
            size_t following = 0;
            for (size_t i = 1; i < s.size() && !following; i++)
                if (s[i] == 0x55) following = i;
            invalidate();
            if (following) status.assign(s.begin() + following, s.end());
        }
    }
};
}  // namespace dvm
