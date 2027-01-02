// 押してから報告が届くまでの遅れを測る。元アプリの Calibration.swift の移植。
//
// 前半 3 回で補正値を求め、後半 3 回はその値を使った本番と同じ判定で確かめる。
// 最後に 1 回だけ押し、何も選ばれないことを確かめる。1 つでも外れたら保存しない。
// 調整中はキー入力も音声入力の操作もしない。
#pragma once
#include <algorithm>
#include <array>
#include <map>

#include "gestures.hpp"

namespace dvm {
constexpr int FIRST_QUIET = 1000, QUIET = 2000, GIVE_UP = 60000;

struct Calibration {
    using Mark = std::pair<int64_t, int64_t>;
    using Press = std::array<int64_t, 3>;  // 機器の時計、届いた時刻、PC の時計での経過
    struct Seen {
        int64_t arrived, ms;
        bool broken, pressed;
    };

    Host &host;
    Clock now;
    std::map<string, string> labels;
    Timing timing;
    Strings targets;  // 最後の空は「選ばない」
    std::vector<Press> samples;
    int round = 0;
    optional<int> delay;
    optional<bool> result;
    string reason;
    optional<Seen> previous;
    optional<Mark> quiet, start;
    optional<Press> press;
    optional<int64_t> asked_at;
    optional<RadioClicks> verifier;
    string recognized;

    Calibration(Host &host, const Timing &base, Clock clock, std::map<string, string> labels)
        : host(host), now(std::move(clock)), labels(std::move(labels)), timing(base) {
        timing.delay = MAX_DELAY;
        const Strings &o = base.order;
        targets = {o[0], o[1], o[2], o[1], o[2], o[0], ""};
        host.message("準備中。ボタンから手を離してください");
    }

    // 通信が途切れたら、測り直さずに終える。
    void reset() {
        if (previous) stop("信号が途切れました");
    }

    void receive(const Signal &signal, int64_t arrived) {
        if (result) return;
        int64_t time = now();
        optional<Seen> last = previous;
        previous = Seen{arrived, signal.ms, signal.broken, signal.pressed};
        bool pressed = signal.pressed;
        if (signal.broken || !(0 <= time - arrived && time - arrived < REPORT_MS) ||
            (last && (signal.ms - last->ms != REPORT_MS || !(0 <= arrived - last->arrived && arrived - last->arrived < REPORT_MS + STALE)))) {
            stop("信号が途切れました");
            return;
        }
        if (verifier) {
            string found = verifier->consume(signal);
            if (!found.empty()) recognized = found;
        }
        if (!asked_at) {
            if (pressed) {
                quiet.reset();
                return;
            }
            if (!quiet) quiet = Mark{arrived, signal.ms};
            int wait = round == 0 ? FIRST_QUIET : QUIET;
            if (std::min(arrived - quiet->first, signal.ms - quiet->second) >= wait) {
                recognized.clear();
                ask(arrived);
            }
            return;
        }
        if (!start) {
            if (pressed) {
                start = Mark{arrived, signal.ms};
                host.show(arrived, timing);
            } else if (arrived - *asked_at > GIVE_UP) {
                stop("操作がないため終了しました");
            }
            return;
        }
        int64_t host_time = arrived - start->first, device = signal.ms - start->second;
        bool held = last && !last->broken && last->pressed;
        if (std::abs(host_time - device) >= STALE || (pressed && held)) {
            stop("押し方を読み取れませんでした");
            return;
        }
        const string &target = targets[round];
        int end = timing.duration() + timing.delay;
        if (pressed) {
            if (target.empty() || press || std::min(host_time, device) < MIN_SPACING || std::max(host_time, device) >= end) {
                stop("指示と違う押し方でした");
                return;
            }
            press = Press{device, host_time, time - start->first};
            host.select(target);
        } else if (press) {
            if (held) return;  // 離した直後。もう 1 回の待機報告で確定する。
            judge(target);
        } else if (device >= end) {
            if (!target.empty() || !recognized.empty()) {
                stop("時間切れです");
            } else {
                host.hide();
                result = true;
            }
        }
    }

private:
    void stop(const string &why) {
        result = false;
        reason = why;
    }

    void ask(int64_t arrived) {
        asked_at = arrived;
        string step = std::to_string(round + 1) + "/7";
        const string &target = targets[round];
        if (!target.empty())
            host.message(step + " 「" + labels[target] + "」を選択してください。リンクボタンを一度押し、"
                         "このアイコンが光ったらもう一度押します", 0, target);
        else
            host.message(step + " 表示だけで、選択しないでください。一度押し、バーが消えるのを待ちます");
    }

    bool fits(const Press &times, const string &target) const {
        auto [low, high] = timing.window(target);
        for (int64_t t : times)
            if (!(low + REPORT_MS <= t - *delay && t - *delay < high - REPORT_MS)) return false;
        return true;
    }

    void judge(const string &target) {
        if (!delay) {
            samples.push_back(*press);
            if (samples.size() == 3) {
                // 押した位置と、光っていた時間の中央との差。3 回の中央値を使う。
                std::array<int64_t, 3> offsets;
                for (int i = 0; i < 3; i++) {
                    auto [low, high] = timing.window(targets[i]);
                    offsets[i] = samples[i][1] - (low + high) / 2;
                }
                std::sort(offsets.begin(), offsets.end());
                delay = int(std::max<int64_t>(0, offsets[1]));
                bool fit = *delay <= MAX_DELAY;
                for (int i = 0; i < 3 && fit; i++) fit = fits(samples[i], targets[i]);
                if (!fit) {
                    stop("タイミングを確認できませんでした");
                    return;
                }
                timing.delay = *delay;
                verifier.emplace(timing);
            }
        } else if (recognized != target || !fits(*press, target)) {
            stop("確認で違う操作になりました");
            return;
        }
        host.message("記録しました");
        round++;
        start.reset();
        press.reset();
        quiet.reset();
        asked_at.reset();
    }
};
}  // namespace dvm
