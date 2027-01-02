// ボタンの押し方から操作を決める。
//
// 元アプリの Gestures.swift と Interaction.swift の移植。
// 1 回目の押下は選択バーを開くだけで、2 回目の押下、離した報告、続く待機の報告が
// そろって初めて操作が決まる。少しでもあいまいなら、何も実行しない。
#pragma once
#include <functional>

#include "radio.hpp"

namespace dvm {
inline const string DICTATE = "dictate", SEND = "send", UNDO = "undo", STOP = "stop";
inline const Strings ACTIONS = {DICTATE, SEND, UNDO};
struct Pace {
    const char *name;
    int quiet, slot;
};
inline const Pace PACES[] = {{"fast", 770, 400}, {"normal", 880, 500}, {"relaxed", 1100, 650}};
constexpr int MIN_SPACING = 550, GAP = 150, HOLD_LIMIT = 700;
constexpr int DEFAULT_DELAY = 550, MAX_DELAY = 1100;
constexpr int STALE = 170;

inline const Pace *pace_named(const string &name) {
    for (const Pace &pace : PACES)
        if (name == pace.name) return &pace;
    return nullptr;
}

// 表示と判定が共有する時刻表。
struct Timing {
    string pace = "normal";
    Strings order = ACTIONS;
    int delay = DEFAULT_DELAY;
    bool radio = true;  // Bluetooth は報告が遅れるので、1 つを長く光らせる。レシーバーでは false

    int slot() const { return pace_named(pace)->slot + (radio ? 350 : 0); }
    int quiet() const { return pace_named(pace)->quiet + REPORT_MS; }
    int duration() const { return MIN_SPACING + 3 * slot() + 2 * GAP; }
    std::pair<int, int> window(const string &action) const {
        int index = 0;
        while (order[index] != action) index++;
        int start = MIN_SPACING + index * (slot() + GAP);
        return {start, start + slot()};
    }
    // 2 回目の押下が届いた時刻から、押したときに光っていた操作を求める。なければ空。
    string confirmed(int64_t elapsed) const {
        for (const string &action : order) {
            auto [low, high] = window(action);
            if (low <= elapsed - delay && elapsed - delay < high) return action;
        }
        return "";
    }
};

struct Clicks {
    Timing timing;
    int64_t last_time = 0, blocked_until = -1;
    optional<int64_t> start, deadline;
    string selection;
    bool direct = false, down = false;

    explicit Clicks(const Timing &timing) : timing(timing) {}

    void clear() {
        start.reset();
        deadline.reset();
        selection.clear();
        direct = down = false;
    }
    bool blocked(int64_t now) const { return now <= blocked_until; }
    void interrupt(int64_t now) {
        clear();
        last_time = std::max(last_time, now);
        blocked_until = std::max(blocked_until, last_time + timing.quiet());
    }
    void update(bool pressed, int64_t now, bool is_direct = false) {
        if (now < last_time) {
            interrupt(last_time);
            return;
        }
        last_time = now;
        if (blocked(now)) {
            if (pressed) interrupt(now);
            return;
        }
        if (pressed == down) return;
        if (pressed) {
            if (!start) {
                start = now;
                direct = is_direct;
                if (is_direct) selection = DICTATE;
            } else {
                string action = timing.confirmed(now - *start);
                if (!selection.empty() || action.empty()) {
                    interrupt(now);
                    return;
                }
                selection = action;
            }
            down = true;
            deadline = now + HOLD_LIMIT;
        } else {
            if (!start || now >= *deadline) {
                interrupt(now);
                return;
            }
            down = false;
            deadline = selection.empty() ? *start + timing.duration() + timing.delay : now + REPORT_MS;
        }
    }
    // 決まった操作。まだなら空。
    string resolve(int64_t now) {
        if (!deadline || now < *deadline) return "";
        if (now < last_time || down || now - *deadline > 150) {
            interrupt(now);
            return "";
        }
        last_time = now;
        string result = selection;
        if (direct) blocked_until = *start + MIN_SPACING - 1;
        clear();
        if (!result.empty()) blocked_until = std::max(blocked_until, now + REPORT_MS);
        return result;
    }
};

struct RadioClicks {
    Clicks clicks;
    bool ready = false;
    int64_t last_time = 0;

    explicit RadioClicks(const Timing &timing) : clicks(timing) {}

    void interrupt() {
        clicks.interrupt(last_time);
        ready = false;
    }
    string consume(const Signal &signal, bool direct = false) {
        bool gap = last_time && signal.ms - last_time != REPORT_MS;
        last_time = signal.ms;
        if (signal.broken) {
            interrupt();
            return "";
        }
        if (gap) interrupt();
        if (!ready) {
            if (signal.pressed) clicks.interrupt(signal.ms);
            ready = !signal.pressed;
            return "";
        }
        if (signal.pressed && clicks.down) {
            // 長押しか 2 度押しか区別できない。
            interrupt();
            return "";
        }
        clicks.update(signal.pressed, signal.ms, direct);
        return clicks.resolve(signal.ms);
    }
};

// 接続直後や取り消し後に、機器と PC の両方の時計で静かな時間を確かめる。
struct Warmup {
    using Mark = std::pair<int64_t, int64_t>;  // PC の時刻、機器の時刻
    int64_t quiet, until;
    optional<Mark> first, last;

    bool accepts(const Signal &signal, int64_t arrived) {
        if (signal.broken) {
            first.reset();
            last.reset();
            return false;
        }
        if (last) {
            int64_t host = arrived - last->first, device = signal.ms - last->second;
            if (device != REPORT_MS || host < 0 || std::abs(host - REPORT_MS) >= STALE) first.reset();
        }
        last = Mark{arrived, signal.ms};
        if (first) {
            int64_t host = arrived - first->first, device = signal.ms - first->second;
            if (std::abs(host - device) >= STALE) first.reset();
            else if (!signal.pressed && arrived >= until && std::min(host, device) >= quiet) return true;
        }
        if (signal.pressed) first.reset();
        else if (!first) first = last;
        return false;
    }
};

// 押した時点で前面にあったウィンドウ。
struct Focus {
    string address, kind;
    bool operator==(const Focus &o) const { return address == o.address && kind == o.kind; }
};

// 判定の外側。画面、音声入力、キー入力とのやりとりを受け持つ。
struct Host {
    virtual ~Host() = default;
    virtual bool single() = 0;            // 音声入力のみのモードか
    virtual string dictation() = 0;       // idle, recording, busy, locked
    virtual optional<Focus> focus() = 0;  // 確認できなければ空
    virtual bool selector_visible() = 0;
    virtual void show(int64_t start, const Timing &timing) = 0;
    virtual void select(const string &action) = 0;
    virtual void hide() = 0;
    virtual void message(const string &text, int ms = 0, const string &icon = "") = 0;
    virtual void perform(const string &action, const optional<Focus> &focus) = 0;
};

using Clock = std::function<int64_t()>;

// Bluetooth とレシーバーに共通の形。
struct Gesture {
    Host &host;
    Timing timing;
    Clock now;
    bool shown = false;
    optional<Focus> focus;
    optional<string> direct;  // 選択バーを出さずに決まる押下なら、押した時点の音声入力の状態

    Gesture(Host &host, const Timing &timing, Clock now) : host(host), timing(timing), now(std::move(now)) {}
    virtual ~Gesture() = default;
    virtual void reset() = 0;                                     // 操作を捨て、静かな時間を待つ
    virtual void receive(const Signal &, int64_t) {}              // Bluetooth の報告
    virtual void edge(bool, int64_t) {}                           // レシーバーの、押した、離した
    virtual void tick() {}                                        // 時計で決める分
    virtual bool pending() const { return false; }                // 押下の途中か

protected:
    void conceal() {
        if (shown) host.hide();
        shown = false;
    }
    void finish(const string &action) {
        optional<string> was = direct;
        optional<Focus> window = focus;
        bool valid = host.dictation() == was.value_or("idle");
        if (!was) valid = valid && host.selector_visible();
        if (!valid) {
            reset();
            return;
        }
        conceal();
        forget();
        focus.reset();
        direct.reset();
        host.perform(was == optional<string>("recording") ? STOP : action, window);
    }
    virtual void forget() {}
};

// Bluetooth 経由の操作。時間ではなく、届いた報告だけで決める。
struct Interaction : Gesture {
    RadioClicks radio;
    optional<Warmup> warmup;
    optional<Warmup::Mark> start;

    Interaction(Host &host, const Timing &timing, Clock clock) : Gesture(host, timing, std::move(clock)), radio(timing) { reset(); }

    void reset() override {
        radio = RadioClicks(timing);
        warmup = Warmup{timing.quiet(), now() + timing.quiet(), {}, {}};
        start.reset();
        focus.reset();
        direct.reset();
        conceal();
    }
    bool pending() const override { return radio.clicks.deadline.has_value(); }

    void receive(const Signal &signal, int64_t arrived) override {
        if (std::abs(now() - arrived) >= STALE) {
            reset();
            return;
        }
        if (warmup) {
            if (!warmup->accepts(signal, arrived)) {
                radio = RadioClicks(timing);
                if (!signal.broken && !signal.pressed) radio.consume(signal);
                return;
            }
            warmup.reset();
        }
        Clicks &clicks = radio.clicks;
        bool first = !clicks.deadline;
        bool pressed = !signal.broken && signal.pressed;
        if (first) {
            direct.reset();
            start.reset();
            if (pressed && radio.ready && !clicks.blocked(signal.ms)) {
                string state = host.dictation();
                if (state != "idle" && state != "recording") {
                    // 文字起こし中に送信すると、文章より先に送られてしまう。画面ロック中も受け付けない。
                    reset();
                    return;
                }
                // 選択バーを出さずに決まる押下。押した時点の状態を覚え、変わったら取り消す。
                if (state == "recording" || host.single()) direct = state;
                start = Warmup::Mark{arrived, signal.ms};
                focus = direct ? std::nullopt : host.focus();
            }
        } else if (start) {
            int64_t host_time = arrived - start->first, device = signal.ms - start->second;
            if (pressed) {
                // 届くのが遅れた押下を、隣の操作として扱わない。
                string choice = timing.confirmed(device);
                if (direct || !host.selector_visible() || host.dictation() != "idle" ||
                    timing.confirmed(host_time) != choice || timing.confirmed(now() - start->first) != choice) {
                    reset();
                    return;
                }
            }
            if (std::abs(host_time - device) >= STALE) {
                reset();
                return;
            }
        }
        string action = radio.consume(signal, direct.has_value());
        if (!action.empty()) {
            finish(action);
        } else if (!clicks.start) {
            conceal();
            if (!clicks.deadline) {
                start.reset();
                focus.reset();
            }
        } else if (!clicks.direct) {
            if (!shown) {
                shown = true;
                host.show(start->first, timing);
            }
            if (!clicks.selection.empty()) host.select(clicks.selection);
        }
    }

protected:
    void forget() override { start.reset(); }
};

// レシーバー経由の操作。元アプリの Interaction.swift の usb と timedEdge の移植。
//
// 押した、離したという変化だけが時刻つきで届くので、締め切りは時計で待つ。
// 報告の遅れがないため、調整は要らない。
struct TimedInteraction : Gesture {
    Clicks clicks;
    int64_t quiet_until = 0;

    TimedInteraction(Host &host, const Timing &timing, Clock clock) : Gesture(host, timing, std::move(clock)), clicks(timing) { reset(); }

    void reset() override {
        clicks = Clicks(timing);
        quiet_until = now() + timing.quiet();
        focus.reset();
        direct.reset();
        conceal();
    }
    bool pending() const override { return clicks.deadline.has_value(); }

    // arrived は、その変化が起きた時刻。
    void edge(bool pressed, int64_t arrived) override {
        if (arrived <= quiet_until) {
            if (pressed) reset();
            return;
        }
        if (std::abs(now() - arrived) >= STALE) {
            reset();
            return;
        }
        bool first = !clicks.deadline;
        if (pressed && clicks.start) {
            int64_t elapsed = arrived - *clicks.start;
            if (direct || !host.selector_visible() || host.dictation() != "idle" ||
                timing.confirmed(elapsed) != timing.confirmed(now() - *clicks.start)) {
                reset();
                return;
            }
        }
        if (first) {
            direct.reset();
            if (pressed && !clicks.blocked(arrived)) {
                string state = host.dictation();
                if (state != "idle" && state != "recording") {
                    reset();
                    return;
                }
                if (state == "recording" || host.single()) direct = state;
                focus = direct ? std::nullopt : host.focus();
            }
        }
        clicks.update(pressed, arrived, direct.has_value());
        if (!clicks.start) {
            conceal();
        } else if (!clicks.direct) {
            if (!shown) {
                shown = true;
                host.show(*clicks.start, timing);
            }
            if (!clicks.selection.empty()) host.select(clicks.selection);
        }
    }

    // 締め切りを過ぎていたら、選んだ操作を実行するか、何もせずに閉じる。
    void tick() override {
        if (!clicks.deadline || now() < *clicks.deadline + 18) return;
        string action = clicks.resolve(now());
        if (!action.empty()) {
            finish(action);
            return;
        }
        bool was_pending = clicks.deadline.has_value();
        reset();
        if (!was_pending) quiet_until = 0;
    }
};
}  // namespace dvm
