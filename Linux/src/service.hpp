// 常駐プログラムの本体。マイク、判定、画面、音声入力をつなぐ。
#pragma once
#include <atomic>
#include <condition_variable>
#include <deque>
#include <memory>
#include <thread>

#include "audio.hpp"
#include "bluetooth.hpp"
#include "calibrate.hpp"
#include "config.hpp"
#include "desktop.hpp"
#include "receiver.hpp"

namespace dvm {
inline const std::map<string, string> LABELS = {{DICTATE, "音声入力"}, {SEND, "送信"}, {UNDO, "取り消し"}};
constexpr double BACKOFF[] = {0.6, 1.2, 2.5, 5, 10};
constexpr int STREAM_GAP = 260, SILENT_LIMIT = 6, NO_REPORTS_LIMIT = 3;
constexpr double PRACTICE_LIMIT = 600;

inline string label(const string &action) {
    auto found = LABELS.find(action);
    return found == LABELS.end() ? "終了" : found->second;
}

// Omarchy シェルのプラグインに画面を任せ、本当に表示されているかを把握する。
class Shell {
public:
    bool connected() { std::lock_guard guard(lock); return client >= 0; }
    bool visible() { std::lock_guard guard(lock); return client >= 0 && showing; }
    // 接続が入れ替わるたびに変わる番号。つながっていなければ 0。
    uint64_t generation() { std::lock_guard guard(lock); return client >= 0 ? current : 0; }

    void send(const Json &order) {
        std::lock_guard guard(lock);
        if (client >= 0 && !send_all(client, order.dump() + "\n")) client = -1;
    }

    // 1 つの接続を、切れるまで受け持つ。シェルが起動し直したら、新しい方を使う。
    void serve(LineReader &reader, const std::function<Json(const Json &)> &handle) {
        // シェルが固まっても、ボタンの受信を止めない。
        set_timeout(reader.fd, SO_SNDTIMEO, 0.2);
        uint64_t mine;
        {
            std::lock_guard guard(lock);
            client = reader.fd;
            showing = false;
            mine = ++current;
        }
        string line;
        while (reader.line(line, -1)) {
            Json request;
            try {
                request = Json::parse(line);
            } catch (const Invalid &) {
                break;
            }
            if (const Json *shown = request.find("shown")) {
                std::lock_guard guard(lock);
                if (current == mine && client >= 0) showing = shown->truthy();
                continue;
            }
            Json reply;
            try {
                reply = handle(request);
            } catch (const std::exception &error) {
                reply["error"] = error.what();
            }
            Json order;
            order["reply"] = reply;
            send(order);
        }
        std::lock_guard guard(lock);
        if (current == mine) {
            client = -1;
            showing = false;
        }
    }

private:
    std::mutex lock;
    int client = -1;
    bool showing = false;
    uint64_t current = 0;
};

class Service : public Host {
public:
    enum Link { NONE, BLUETOOTH, RECEIVER };
    Config &config;
    Shell &screen;
    Decoder *decoder;
    VirtualMic microphone;
    std::atomic<bool> done{false};

    Service(Config &config, Shell &screen, Decoder *decoder) : config(config), screen(screen), decoder(decoder) {
        rebuild();
        std::thread([this] { work(); }).detach();
    }

    // --- 判定と調整から呼ばれる ------------------------------------------------

    bool single() override { return config.values().dictation_only; }

    bool needs_calibration() { return connected && via == BLUETOOTH && !single() && !config.calibrated(); }

    string dictation() override {
        if (running || testing) return "busy";
        if (desktop::screen_locked()) return "locked";
        if (practicing) return practice_listening ? "recording" : "idle";
        return desktop::dictation_state();
    }

    optional<Focus> focus() override { return desktop::focused_window(); }

    bool selector_visible() override { return menu && screen.visible(); }

    void show(int64_t start, const Timing &timing) override {
        if (needs_calibration() && !practicing && !calibration) {
            // 初回は、ボタンを 1 回押すと調整の案内を開く。この押下は数えない。
            Json request;
            request["command"] = "calibrate";
            push(request, nullptr);
            return;
        }
        menu = true;
        Json order, slots = Json::array();
        for (const string &action : timing.order) {
            auto [low, high] = timing.window(action);
            Json slot = Json::array();
            slot.push(action);
            slot.push(label(action));
            slot.push(low);
            slot.push(high);
            slots.push(slot);
        }
        order["show"] = now_ms() - start;
        order["end"] = timing.duration() + timing.delay;
        order["slots"] = slots;
        screen.send(order);
    }

    void select(const string &action) override {
        Json order;
        order["select"] = action;
        screen.send(order);
    }

    void hide() override {
        menu = false;
        Json order;
        order["hide"] = true;
        screen.send(order);
    }

    void message(const string &text, int ms = 0, const string &icon = "") override {
        menu = false;
        Json order;
        order["message"] = text;
        order["ms"] = ms;
        order["icon"] = icon.empty() ? Json() : Json(icon);
        screen.send(order);
    }

    void perform(const string &action, const optional<Focus> &focus) override {
        if (practicing) {
            if (action == DICTATE || action == STOP) practice_listening = action == DICTATE;
            string text = action == STOP ? "音声入力を終了" : action == DICTATE ? "音声入力を開始（1回押して終了）" : label(action);
            set_last("試し押し: " + label(action));
            message("試し押し: " + text, 1500, action == STOP ? DICTATE : action);
            return;
        }
        if (action == DICTATE && !audio_ready()) {
            withhold(action, "音声準備中");
            return;
        }
        running = true;
        std::lock_guard guard(job_lock);
        jobs.push_back({action, focus, now_ms()});
        job_ready.notify_one();
    }

    // Bluetooth では復号が要る。レシーバーの音声はそのまま使える。
    bool audio_ready() { return microphone.ready() && (via == RECEIVER || decoder); }

    // --- 外からの操作 ----------------------------------------------------------

    // 連絡用の接続ごとに、別のスレッドで呼ばれる。
    Json handle(const Json &request) {
        const Json &name = request.at("command");
        if (!name.is(Json::String)) throw Invalid("command を読めません");
        const string &command = name.text;
        if (command == "status") return status();
        if (command == "test") return run_test();
        static const Strings known = {"pause", "resume", "toggle-pause", "practice", "calibrate", "cancel", "reset-calibration", "reconnect"};
        if (!member(known, command)) throw Invalid("知らない操作です: " + command);
        auto reply = std::make_shared<Reply>();
        push(request, reply);
        std::unique_lock guard(reply->lock);
        if (reply->ready.wait_for(guard, std::chrono::milliseconds(1800), [&] { return reply->value.has_value(); })) return *reply->value;
        Json accepted;  // 接続中など。受け付けは済んでいる。
        accepted["ok"] = true;
        return accepted;
    }

    Json status() {
        Values values = config.values();
        auto [key, text] = state();
        string address = config.address();
        optional<int> delay = config.delay();
        std::lock_guard guard(lock);
        Json out, battery, devices = Json::array(), receivers = Json::array(), keys;
        for (const auto &device : known) {
            if (device.address == address && device.battery && connected) battery = *device.battery;
            Json pair = Json::array();
            pair.push(device.address);
            pair.push(device.name);
            devices.push(pair);
        }
        for (const auto &found : usb) receivers.push(found.name);
        keys["send"] = values.keys.send;
        keys["undo"] = values.keys.undo;
        keys["undo_terminal"] = values.keys.undo_terminal;
        string trouble = config.error();
        if (trouble.empty()) trouble = desktop::backend_problem();
        if (trouble.empty()) trouble = warning;
        out["state"] = key;
        out["text"] = text;
        out["device"] = connected ? name : "";
        out["battery"] = battery;
        out["microphone"] = audio_ready();
        out["link"] = via == BLUETOOTH ? "bluetooth" : via == RECEIVER ? "receiver" : "";
        out["connection"] = values.connection;
        out["reading"] = microphone.reading();
        out["level"] = microphone.reading() ? double(recent.load()) : 0.0;
        out["delay"] = delay ? Json(*delay) : Json();
        out["practicing"] = practicing.load();
        out["paused"] = config.paused();
        out["warning"] = trouble;
        out["last"] = last;
        out["withheld"] = withheld.load();
        out["reconnects"] = reconnects.load();
        out["gaps"] = gaps.load();
        out["audio_errors"] = microphone.failures.load();
        out["shell"] = screen.connected();
        out["dictation_only"] = values.dictation_only;
        out["dictation"] = desktop::backend_name(desktop::backend());
        out["order"] = Json::list(values.order);
        out["keys"] = keys;
        out["devices"] = devices;
        out["receivers"] = receivers;
        return out;
    }

    // --- 受信と接続 ------------------------------------------------------------

    void run() {
        std::thread([this] { watch(); }).detach();
        std::thread([this] { publish(); }).detach();
        int attempt = 0, silent_connections = 0;
        string reported = "\n";
        while (!done) {
            if (config.paused()) {
                wait(1);
                attempt = 0;
                continue;
            }
            int sock = -1;
            string address;
            bool radio = false;
            try {
                address = find();
                scan();
                radio = !address.empty() && address != rejected;
                Link choice = choose(radio, have_receiver());
                if (choice == BLUETOOTH) {
                    sock = bluetooth::connect_to(address);
                } else if (choice == NONE) {
                    set_link(missing());
                    attempt = std::min(attempt, 3);
                }
            } catch (const bluetooth::Unsupported &error) {
                set_link(error.what());
                rejected = address;
            } catch (const Error &error) {
                set_link(string("接続できません: ") + error.what());
            }
            if (sock >= 0) {
                session(sock, address, attempt, silent_connections);
            } else if (have_receiver() && choose(false, true) != NONE) {
                if (radio) radio_failed = seconds();
                // Bluetooth につなげなかったときも、レシーバーがあればそちらを使う。
                attempt = receiver_session(attempt);
            }
            string link_now = get_link();
            if (link_now != reported) {
                log(link_now);
                reported = link_now;
            }
            if (!config.paused()) {
                wait(BACKOFF[std::min(attempt, 4)]);
                attempt++;
            }
        }
    }

    void stop() {
        done = true;
        microphone.close();
    }

private:
    struct Reply {
        std::mutex lock;
        std::condition_variable ready;
        optional<Json> value;
    };
    struct Order {
        Json request;
        std::shared_ptr<Reply> reply;
    };
    struct Job {
        string action;
        optional<Focus> focus;
        int64_t asked;
    };

    // 受信のスレッドだけが触るもの。
    std::unique_ptr<Gesture> interaction;
    std::unique_ptr<Calibration> calibration_session;
    std::atomic<bool> calibration{false};
    double switch_at = 0, radio_failed = -60, practice_until = 0, reload_at = 0;
    string pinned, rejected;
    bool received = false;
    std::vector<int16_t> pcm;

    // どのスレッドからも読まれるもの。
    std::atomic<Link> via{NONE};
    std::atomic<bool> checked{true}, running{false}, menu{false}, practicing{false}, practice_listening{false};
    std::atomic<bool> connected{false}, testing{false};
    std::atomic<int> reconnects{0}, gaps{0}, withheld{0};
    std::atomic<float> recent{0};
    std::mutex lock;  // ここから warning までを守る
    std::vector<bluetooth::Device> known;
    std::vector<receiver::Found> usb;
    string link = "未接続", last = "未実行", name, warning;

    std::mutex order_lock, job_lock;
    std::condition_variable job_ready;
    std::deque<Order> orders;
    std::deque<Job> jobs;

    void set_last(const string &text) { std::lock_guard guard(lock); last = text; }
    void set_link(const string &text) { std::lock_guard guard(lock); link = text; }
    string get_link() { std::lock_guard guard(lock); return link; }
    bool have_receiver() { std::lock_guard guard(lock); return !usb.empty(); }
    void scan() {
        auto found = receiver::find();
        std::lock_guard guard(lock);
        usb = found;
    }
    void push(const Json &request, std::shared_ptr<Reply> reply) {
        std::lock_guard guard(order_lock);
        orders.push_back({request, std::move(reply)});
    }

    void withhold(const string &action, const string &reason) {
        withheld++;
        string text = label(action) + ": " + reason;
        set_last(text);
        log(text);
        message(reason, 1800);
    }

    // 外部コマンドを待つ間も、受信と音声を止めない。
    void work() {
        while (true) {
            Job job;
            {
                std::unique_lock guard(job_lock);
                job_ready.wait(guard, [&] { return !jobs.empty(); });
                job = jobs.front();
                jobs.pop_front();
            }
            string reason;
            try {
                if ((job.action == SEND || job.action == UNDO) && now_ms() - job.asked > 170) reason = "操作が時間切れ";
                else reason = desktop::perform(job.action, job.focus, config.values().keys, SOURCE);
            } catch (const std::exception &error) {
                log(job.action + ": " + error.what());
                reason = "操作に失敗しました";
            }
            if (!reason.empty()) {
                withhold(job.action, reason);
            } else {
                string text = label(job.action) + ": 実行";
                set_last(text);
                log(text);
            }
            running = false;
        }
    }

    // たまった操作を受信の合間に行う。つなぎ直しが必要なら true。
    bool obey() {
        bool again = reload();
        while (true) {
            Order order;
            {
                std::lock_guard guard(order_lock);
                if (orders.empty()) break;
                order = orders.front();
                orders.pop_front();
            }
            Json result;
            try {
                again = obey_one(order.request) || again;
                result["ok"] = true;
            } catch (const std::exception &error) {
                result["error"] = error.what();
            }
            if (order.reply) {
                std::lock_guard guard(order.reply->lock);
                order.reply->value = result;
                order.reply->ready.notify_all();
            }
        }
        if (practicing && seconds() > practice_until) practice(false);
        if (connected && seconds() >= switch_at) {
            // 優先する接続方法が使えるようになったら、そちらへ移る。
            switch_at = seconds() + 3;
            scan();
            bool radio = false;
            if (seconds() - radio_failed > 60) {
                std::lock_guard guard(lock);
                for (const auto &device : known) radio |= device.connected && device.address != rejected;
            }
            again = again || choose(radio, have_receiver()) != via;
        }
        return again;
    }

    // 設定ファイルが書き換えられていたら反映する。つなぎ直しが必要なら true。
    bool reload() {
        if (seconds() < reload_at) return false;
        reload_at = seconds() + 1;
        string before = config.values().transmitter, error = config.error();
        bool changed = config.reload();
        string problem = config.error();
        if (!problem.empty() && problem != error) {
            log(problem);
            message(problem, 5000);
        }
        if (!changed) return false;
        leave();
        if (decoder) decoder->set_gain(config.values().gain_db);
        rebuild();
        message("設定を反映しました", 1500);
        if (config.values().transmitter == before) return false;
        pinned.clear();
        rejected.clear();
        return true;
    }

    bool obey_one(const Json &order) {
        const string command = order.str("command");
        if (command == "pause" || command == "resume" || command == "toggle-pause") {
            config.set_paused(command == "toggle-pause" ? !config.paused() : command == "pause");
            leave();
            return true;
        }
        if (command == "practice") {
            const Json *on = order.find("on");
            practice(on ? on->truthy() : !practicing);
        } else if (command == "calibrate") {
            if (single()) throw Invalid("音声入力のみでは調整不要です");
            if (!connected) throw Invalid("先に送信機を接続してください");
            if (via == RECEIVER) throw Invalid("レシーバーでは調整不要です");
            practice(false);
            interaction->reset();
            calibration_session = std::make_unique<Calibration>(*this, config.timing(), now_ms, LABELS);
            calibration = true;
        } else if (command == "cancel") {
            leave();
        } else if (command == "reset-calibration") {
            leave();
            config.save_delay(std::nullopt);
            rebuild();
        } else if (command == "reconnect") {
            rejected.clear();
            pinned.clear();
            return true;
        }
        return false;
    }

    void end_calibration() {
        calibration_session.reset();
        calibration = false;
    }

    void leave() {
        end_calibration();
        practice(false);
        interaction->reset();
        hide();
    }

    void practice(bool on) {
        if (practicing == on) return;
        practicing = on;
        practice_listening = false;
        practice_until = seconds() + PRACTICE_LIMIT;
        interaction->reset();
        message(on ? "試し押しを開始しました。キーは送信しません" : "試し押しを完了しました", 1800);
    }

    void rebuild() {
        Timing timing = config.timing();
        if (via == RECEIVER) {
            timing.delay = 0;
            timing.radio = false;
            interaction = std::make_unique<TimedInteraction>(*this, timing, now_ms);
        } else {
            interaction = std::make_unique<Interaction>(*this, timing, now_ms);
        }
    }

    // 実際に録音を始め、音声入力が仮想マイクを読み、音が届くかを確かめる。文字は入力しない。
    Json run_test() {
        Json reply;
        if (desktop::dictation_state() != "idle" || running || testing || calibration) {
            reply["error"] = "音声入力か調整が終わってから試してください";
            return reply;
        }
        if (!connected || !audio_ready()) {
            reply["error"] = "マイクか音声準備中";
            return reply;
        }
        if (testing.exchange(true)) {
            reply["error"] = "音声入力か調整が終わってから試してください";
            return reply;
        }
        set_last("テスト中です。マイクに話しかけてください");
        message("テスト中です。マイクに話しかけてください");
        std::thread([this] { test(); }).detach();
        reply["ok"] = true;
        return reply;
    }

    void test() {
        bool started = false, reading = false, signal = false;
        try {
            desktop::dictation("start", SOURCE);
            int loud = 0;
            double deadline = seconds() + 6;
            while (seconds() < deadline) {
                nap(0.2);
                if (desktop::dictation_state() == "recording") {
                    if (!started) deadline = seconds() + 4;
                    started = true;
                    reading = reading || desktop::dictation_reads(SOURCE);
                    // 完全な無音は 0。小さな音でも届いていれば数える。
                    loud = reading && recent > 0.05 ? loud + 1 : 0;
                    signal = signal || loud >= 2;
                    if (started && reading && signal) break;
                } else if (started) {
                    break;
                }
            }
        } catch (const std::exception &error) {
            log(string("テスト: ") + error.what());
        }
        try {
            desktop::dictation("cancel");
        } catch (const std::exception &error) {
            log(string("テストの録音を止められません: ") + error.what());
        }
        const char *missing = !started ? "録音の開始" : !reading ? "仮想マイクの読み取り" : !signal ? "音の検出" : nullptr;
        string text = string("音声入力をテスト: ") + (missing ? string(missing) + "を確認できません" : "成功");
        set_last(text);
        log(text);
        message(text, 3000);
        testing = false;
    }

    std::pair<string, string> state() {
        if (config.paused()) return {"paused", "一時停止中"};
        if (calibration) return {"calibrating", "調整中"};
        if (!connected) return {"waiting", get_link()};
        if (practicing) return {"practice", "試し押し中"};
        if (!checked) return {"check", "リンクボタンを試す"};
        if (needs_calibration()) return {"uncalibrated", "要調整"};
        return {"ready", via == RECEIVER ? "レシーバー接続済み" : "Bluetooth 接続済み"};
    }

    void voice(const Voice &frame) {
        if (!decoder || !microphone.ready() || !microphone.wanted()) {
            recent = 0;
            return;
        }
        pcm.clear();
        decoder->decode(frame.sequence, frame.payload.data(), VOICE_BYTES, pcm);
        if (!pcm.empty()) recent = float(level(pcm.data(), pcm.size()));
        microphone.write(pcm.data(), pcm.size());
    }

    void receive(const Signal &signal, int64_t arrived) {
        if (signal.broken) gaps++;
        if (!calibration_session) {
            interaction->receive(signal, arrived);
            return;
        }
        calibration_session->receive(signal, arrived);
        finish_calibration();
    }

    void finish_calibration() {
        if (!calibration_session || !calibration_session->result) return;
        std::unique_ptr<Calibration> session = std::move(calibration_session);
        end_calibration();
        string text;
        if (*session->result) {
            config.save_delay(*session->delay);
            text = "調整完了 (" + std::to_string(*session->delay) + " ms)";
            message("調整完了", 2500);
        } else {
            text = "調整を中止: " + session->reason;
            message(session->reason + "。設定は変更されていません", 3500);
        }
        set_last(text);
        log(text);
        rebuild();
    }

    // 進行中の選択を捨てる。調整中なら、調整も終える。
    void interrupt() {
        if (calibration_session) {
            calibration_session->reset();
            finish_calibration();
        } else {
            interaction->reset();
        }
    }

    // 切断されるまで受信を続け、理由を返す。こちらの都合でやめるときは空。
    string serve(int sock) {
        Radio radio;
        int silent = 0;
        optional<int64_t> heard;
        std::vector<uint8_t> data(65536);
        interrupt();
        while (!done) {
            if (obey()) return "";
            pollfd p{sock, POLLIN, 0};
            int ready = poll(&p, 1, 850);
            if (ready < 0 && errno == EINTR) continue;
            if (ready <= 0) {
                silent++;
                if (silent == 1) interrupt();
                if (silent > SILENT_LIMIT) return "マイクからデータが届きません";
                continue;
            }
            ssize_t size = recv(sock, data.data(), data.size(), 0);
            if (size < 0) throw failure("受信");
            if (size == 0) return "マイクが切断しました";
            int64_t arrived = now_ms();
            if (silent || (heard && arrived - *heard > STREAM_GAP)) {
                radio = Radio();
                interrupt();
            }
            silent = 0;
            heard = arrived;
            radio.feed(data.data(), size);
            for (const Signal &signal : radio.signals) {
                received = true;
                receive(signal, arrived);
            }
            for (const Voice &frame : radio.voice) voice(frame);
        }
        return "";
    }

    void wait(double time) {
        double deadline = seconds() + time;
        while (!done && !obey() && seconds() < deadline) nap(0.05);
    }

    // つなぐマイクを決める。なければ空。
    string find() {
        auto devices = bluetooth::paired();
        Strings up;
        for (const auto &device : devices)
            if (device.connected) up.push_back(device.address);
        {
            std::lock_guard guard(lock);
            known = devices;
        }
        string address = bluetooth::choose(up, config.values().transmitter, pinned);
        if (!rejected.empty() && !member(up, rejected)) rejected.clear();  // つなぎ直されたら、もう一度試す
        return address;
    }

    // 使う接続方法。元アプリの Preference.select と同じ。
    Link choose(bool radio, bool receiver) {
        string preference = config.values().connection;
        if ((preference == "receiver_first" || preference == "receiver") && receiver) return RECEIVER;
        if (preference != "receiver" && radio) return BLUETOOTH;
        return preference != "bluetooth" && receiver ? RECEIVER : NONE;
    }

    string missing() {
        if (config.values().connection == "receiver") return "レシーバー未接続";
        return bluetooth::powered() ? "未接続" : "Bluetooth がオフです。オンにすると自動的に再接続します";
    }

    // レシーバーが外れるか、接続方法が変わるまで続ける。
    int receiver_session(int attempt) {
        receiver::Found found;
        {
            std::lock_guard guard(lock);
            if (usb.size() > 1) {
                link = "複数のレシーバー: USB レシーバーは 1 台だけ接続してください";
                return attempt;
            }
            found = usb[0];
        }
        std::unique_ptr<receiver::Buttons> buttons;
        try {
            buttons = std::make_unique<receiver::Buttons>(found.path);
        } catch (const Error &error) {
            set_link(error.code == EACCES || error.code == EPERM ? "レシーバーのボタンを読む権限がありません。install.sh をもう一度実行してください"
                     : error.code == EBUSY ? "レシーバー使用中" : string("レシーバーに接続できません: ") + error.what());
            return attempt;
        }
        config.set_address("");
        via = RECEIVER;
        {
            std::lock_guard guard(lock);
            name = found.name;
        }
        received = false;
        checked = found.confirmed;
        connected = true;
        switch_at = seconds() + 3;
        rebuild();
        microphone.ensure();
        log("接続しました: " + found.name);
        double began = seconds(), look_at = 0;
        string reason;
        std::unique_ptr<receiver::Capture> capture;
        try {
            while (!done && !obey()) {
                bool busy = capture || interaction->pending();
                for (const receiver::Edge &change : buttons->read(busy ? 0.01 : 0.1)) {
                    received = true;
                    edge(change.pressed, change.ms);
                }
                interaction->tick();
                // 音声は、誰かが録音している間だけレシーバーから読む。
                if (microphone.ready() && microphone.wanted()) {
                    if (!capture && seconds() >= look_at) {
                        look_at = seconds() + 2;
                        string source = receiver::audio_source();
                        if (!source.empty()) capture = std::make_unique<receiver::Capture>(source);
                    }
                    if (capture) {
                        try {
                            capture->read(pcm);
                            if (!pcm.empty()) {
                                size_t tail = std::min<size_t>(pcm.size(), 480);
                                recent = float(level(pcm.data() + pcm.size() - tail, tail));
                            }
                            microphone.write(pcm.data(), pcm.size());
                        } catch (const Error &) {
                            capture.reset();
                            microphone.failures++;
                        }
                    }
                } else if (capture) {
                    capture.reset();
                    recent = 0;
                }
            }
        } catch (const Error &error) {
            reason = error.code == ENODEV ? "レシーバー未接続" : string("通信エラー: ") + error.what();
        }
        capture.reset();
        buttons.reset();
        interrupt();
        connected = false;
        via = NONE;
        checked = true;
        recent = 0;
        rebuild();
        set_link(reason.empty() ? "再接続中…" : reason);
        if (!reason.empty()) reconnects++;
        return seconds() - began > 30 ? 0 : attempt;
    }

    // レシーバーのボタンが押された、離された。
    void edge(bool pressed, int64_t at) {
        if (calibration_session) return;
        if (!checked) {
            // 動作を確かめていない機種は、試し押しで本物のボタンを 1 回押すまで使わない。
            if (!practicing) return;
            checked = !pressed;
        }
        interaction->edge(pressed, at);
    }

    void session(int sock, const string &address, int &attempt, int &silent_connections) {
        config.set_address(address);
        pinned = address;
        via = BLUETOOTH;
        checked = true;
        string model;
        {
            std::lock_guard guard(lock);
            for (const auto &device : known)
                if (device.address == address) model = bluetooth::model(device.name);
            name = model = model.empty() ? "DJI Mic" : model;
        }
        received = false;
        connected = true;
        rebuild();
        microphone.ensure();
        log("接続しました: " + model);
        double began = seconds();
        string reason;
        try {
            reason = serve(sock);
        } catch (const Error &error) {
            reason = string("通信エラー: ") + error.what();
        }
        close(sock);
        interrupt();
        connected = false;
        via = NONE;
        recent = 0;
        set_link(reason.empty() ? "再接続中…" : reason);
        if (!reason.empty()) reconnects++;
        if (received) {
            if (seconds() - began > 30) attempt = 0;
            silent_connections = 0;
            return;
        }
        silent_connections++;
        if (!reason.empty() && silent_connections >= NO_REPORTS_LIMIT && !member(bluetooth::CONFIRMED, model)) {
            set_link("対応するボタンデータを受信できません");
            rejected = address;
            silent_connections = 0;
        }
    }

    // 状態が変わったら、バーのプラグインへ送る。
    void publish() {
        uint64_t client = 0;
        string sent;
        while (!done) {
            nap(0.25);
            uint64_t current = screen.generation();
            if (!current) {
                client = 0;
                continue;
            }
            Json order;
            order["status"] = status();
            string text = order.dump();
            if (text != sent || client != current) {
                client = current;
                sent = text;
                screen.send(order);
            }
        }
    }

    // 受信を止めないよう、時間のかかる確認は別のスレッドで行う。
    void watch() {
        while (true) {
            for (int i = 0; i < 100 && !done; i++) nap(0.1);
            if (done) return;
            try {
                microphone.check();
                microphone.ensure();
                if (connected) {
                    auto devices = bluetooth::paired();
                    string address = config.address();
                    bool visible = via == BLUETOOTH && !address.empty() && desktop::card_visible(address);
                    std::lock_guard guard(lock);
                    known = devices;
                    warning = visible ? "マイクが通常の音声機器としても使われています。ボタンが途切れることがあります" : "";
                }
            } catch (const std::exception &error) {
                log(string("状態を確認できません: ") + error.what());
            }
        }
    }
};
}  // namespace dvm
