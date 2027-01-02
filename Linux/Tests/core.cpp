// 判定、調整、受信、設定などを、機器なしで確かめる。./Tests/run.sh から実行する。
#include <random>

#include "../src/service.hpp"

using namespace dvm;

static int failures = 0, checks = 0;
#define CHECK(condition)                                                              \
    do {                                                                              \
        checks++;                                                                     \
        if (!(condition)) {                                                           \
            failures++;                                                               \
            printf("  失敗 %s:%d: %s\n", __FILE__, __LINE__, #condition);             \
        }                                                                             \
    } while (0)
#define CHECK_THROWS(statement)                                                       \
    do {                                                                              \
        bool thrown = false;                                                          \
        try {                                                                         \
            statement;                                                                \
        } catch (const std::exception &) {                                            \
            thrown = true;                                                            \
        }                                                                             \
        CHECK(thrown && #statement);                                                  \
    } while (0)

// --- 公開済みの状態バイトから、マイクが送るのと同じ形のデータを作る。実際の声は含まない。

using Bytes = std::vector<uint8_t>;

static Bytes hex(const string &text) {
    Bytes out;
    for (size_t i = 0; i + 1 < text.size(); i += 2) out.push_back(uint8_t(std::stoi(text.substr(i, 2), nullptr, 16)));
    return out;
}
static const char *REPORTS[3][2] = {
    {"5516052D190000017759022000010020000000000000", "5516052C190000017797022001010020000000000000"},
    {"551605041900000177E6000000050008000000000000", "55160507190000017728000001050008000000000000"},
    {"55160501190000017794100000040008000000000000", "5516050819000001775A100001040008000000000000"},
};
static Bytes report(bool down, int version = 1) { return hex(REPORTS[version][down]); }
static Bytes reports(const string &bits, int version = 1) {
    Bytes out;
    for (char bit : bits) {
        Bytes one = report(bit == '1', version);
        out.insert(out.end(), one.begin(), one.end());
    }
    return out;
}
using VoiceMaker = std::function<Bytes(int)>;
static Bytes packets(const Bytes &stream, size_t group = 5, const VoiceMaker &voice = nullptr) {
    Bytes out;
    for (size_t base = 0; base < stream.size(); base += group) {
        size_t count = std::min(group, stream.size() - base);
        out.insert(out.end(), {0xAA, uint8_t(count << 2), 3});
        for (size_t i = base; i < base + count; i++) {
            out.insert(out.end(), {0, 0, 0, 0, 0, 0, 0x55, 0, 0, 0, 0x10, stream[i], uint8_t(i)});
            Bytes sound = voice ? voice(int(i)) : Bytes(111);
            out.insert(out.end(), sound.begin(), sound.end());
            out.push_back(0);
        }
        out.insert(out.end(), {0xAA, 0x55, 0xA5, 0xA5});
    }
    return out;
}
static Bytes operator+(Bytes a, const Bytes &b) {
    a.insert(a.end(), b.begin(), b.end());
    return a;
}

struct Fed {
    Radio radio;
    std::vector<Voice> voice;
    std::vector<Signal> signals;
};
static Fed feed(const Bytes &data, size_t chunk) {
    Fed fed;
    for (size_t i = 0; i < data.size(); i += chunk) {
        fed.radio.feed(data.data() + i, std::min(chunk, data.size() - i));
        fed.voice.insert(fed.voice.end(), fed.radio.voice.begin(), fed.radio.voice.end());
        fed.signals.insert(fed.signals.end(), fed.radio.signals.begin(), fed.radio.signals.end());
    }
    return fed;
}
static Strings replay(const Bytes &data, size_t chunk = 97) {
    Timing timing;
    timing.delay = 0;
    RadioClicks clicks(timing);
    Strings actions;
    for (const Signal &signal : feed(data, chunk).signals) {
        string action = clicks.consume(signal);
        if (!action.empty()) actions.push_back(action);
    }
    return actions;
}

// --- 受信 -------------------------------------------------------------------

static void test_radio() {
    const string bits = "0001100001000";
    for (int version = 0; version < 3; version++)
        for (size_t group : {1, 5, 8}) {
            Bytes data = packets(reports(bits, version), group);
            for (size_t chunk : {size_t(1), size_t(3), size_t(997), data.size()}) {
                Fed fed = feed(data, chunk);
                string seen;
                for (const Signal &signal : fed.signals) seen += signal.broken ? 'x' : "01"[signal.pressed];
                CHECK(seen == bits);
                CHECK(fed.voice.size() == 22 * bits.size());
                CHECK(fed.radio.buf.empty() && fed.radio.interruptions == 0);
            }
        }
    // 1 ビットの誤りは、決して押下にならない。
    for (int bit = 0; bit < 96; bit++) {
        Bytes bad = report(true);
        bad[10 + bit / 8] ^= 1 << bit % 8;
        std::vector<Signal> signals = feed(packets(report(false) + bad), 201).signals;
        CHECK(signals.size() == 2 && !signals[0].broken && signals[1].broken);
    }
    // 雑音をためこまない。
    Fed noise = feed(Bytes(50000, 0xAA), 50000);
    CHECK(noise.radio.buf.size() < 2028 && noise.signals.empty());
    Bytes quiet = packets(report(false));
    noise.radio.feed(quiet.data(), quiet.size());
    CHECK(noise.radio.signals == std::vector<Signal>{button(false, 110)});
    std::mt19937 random(1);
    Bytes junk(200000);
    for (uint8_t &octet : junk) octet = uint8_t(random());
    feed(junk, 1000);
    // 同じフレームが 2 回届いても同じ結果。中身が違えば信用しない。
    Bytes data = packets(reports(bits), 1), doubled;
    std::vector<Bytes> frames;
    for (size_t i = 0; i < data.size(); i += 132) frames.emplace_back(data.begin() + i, data.begin() + i + 132);
    for (const Bytes &frame : frames) doubled = doubled + frame + frame;
    CHECK(feed(doubled, 346).signals == feed(data, 346).signals);
    Bytes changed = frames[50], spoiled;
    changed[14] ^= 1;
    for (size_t i = 0; i < frames.size(); i++) {
        spoiled = spoiled + frames[i];
        if (i == 50) spoiled = spoiled + changed;
    }
    CHECK(feed(spoiled, 75).radio.interruptions > 0);
}

static void test_clicks() {
    for (const Pace &pace : PACES) {
        Timing timing{pace.name, {UNDO, DICTATE, SEND}, 300, true};
        for (int elapsed = 100; elapsed < timing.duration() + 400; elapsed += 7) {
            Clicks c(timing);
            c.update(true, 0);
            c.update(false, 45);
            c.update(true, elapsed);
            c.update(false, elapsed + 45);
            string shown;
            for (const string &action : ACTIONS) {
                auto [low, high] = timing.window(action);
                if (low <= elapsed - 300 && elapsed - 300 < high) shown = action;
            }
            CHECK(c.resolve(elapsed + 154).empty());
            CHECK(c.resolve(elapsed + 155) == shown);
        }
    }
    // 1 回押しただけでは何もしない。長押し、2 度押し、早すぎる押下も同じ。
    CHECK(replay(packets(reports("01" + string(60, '0')))).empty());
    for (const string &bits : {string("10000000"), string("0110010000000"), string("01010101000000000"), "0100" + string(9, '1') + string(9, '0')})
        CHECK(replay(packets(reports(bits))).empty());
    // 起動の押下から確認の押下までのどこで欠けても、操作を決めない。
    Bytes data = packets(reports("01" + string(15, '0') + "100000"), 1);
    CHECK(replay(data) == Strings{SEND});
    for (int length : {1, 22})
        for (int index = 22; index < 22 * 18; index++) {
            Bytes cut(data.begin(), data.begin() + 132 * index);
            cut.insert(cut.end(), data.begin() + 132 * (index + length), data.end());
            CHECK(replay(cut, 779).empty());
        }
}

// --- 判定と調整 -------------------------------------------------------------

struct FakeHost : Host {
    string state = "idle", selected;
    optional<Focus> window = Focus{"0x1", "code"};
    bool visible = true, menu = false, only = false;
    std::vector<std::pair<string, optional<Focus>>> done;
    Strings texts;

    bool single() override { return only; }
    string dictation() override { return state; }
    optional<Focus> focus() override { return window; }
    bool selector_visible() override { return menu && visible; }
    void show(int64_t, const Timing &) override { menu = true; }
    void select(const string &action) override { selected = action; }
    void hide() override { menu = false; }
    void message(const string &text, int, const string &) override { texts.push_back(text); }
    void perform(const string &action, const optional<Focus> &focus) override { done.push_back({action, focus}); }
    Strings actions() const {
        Strings out;
        for (auto &pair : done) out.push_back(pair.first);
        return out;
    }
};

// 110 ms ごとの報告を、PC の時計を進めながら流す。
struct Player {
    FakeHost host;
    int64_t time = 10000, device = 0, lag = 0;
    std::function<void(const Signal &, int64_t)> target;
    Clock clock = [this] { return time; };

    void play(const string &bits) {
        for (char bit : bits) {
            time += 110;
            device += 110;
            target(button(bit == '1', device), time - lag);
        }
    }
    void choose(const string &action, const Timing &timing = Timing()) {
        auto [low, high] = timing.window(action);
        int n = int(std::lround(((low + high) / 2.0 + timing.delay) / 110));
        play("1" + string(n - 1, '0') + "1000");
    }
};

struct InteractionPlayer : Player {
    Interaction interaction{host, Timing(), clock};
    explicit InteractionPlayer(bool settle = true) {
        target = [this](const Signal &signal, int64_t arrived) { interaction.receive(signal, arrived); };
        if (settle) play(string(12, '0'));
    }
};

static void test_interaction() {
    const optional<Focus> code = Focus{"0x1", "code"};
    {  // 3 つの操作
        InteractionPlayer p;
        for (const string &action : ACTIONS) {
            p.choose(action);
            p.play(string(12, '0'));
        }
        CHECK(p.host.actions() == ACTIONS);
        for (auto &pair : p.host.done) CHECK(pair.second == code);
        CHECK(!p.host.menu);
    }
    {  // 録音中に押すと止まる
        InteractionPlayer p;
        p.host.state = "recording";
        p.play("1000");
        CHECK(p.host.actions() == Strings{STOP} && !p.host.done[0].second);
    }
    {  // 文字起こし中と画面ロック中は何もしない
        InteractionPlayer p;
        for (const char *state : {"busy", "locked"}) {
            p.host.state = state;
            p.choose(SEND);
            p.play(string(20, '0'));
        }
        CHECK(p.host.done.empty());
    }
    {  // 選んでいる間にロックされたら取り消す
        InteractionPlayer p;
        p.play("1000");
        p.host.state = "locked";
        p.play(string(11, '0') + "1000");
        CHECK(p.host.done.empty());
    }
    {  // 音声入力のみ
        InteractionPlayer p;
        p.host.only = true;
        p.play("1000");
        CHECK(!p.host.menu);
        p.host.state = "recording";
        p.play(string(6, '0') + "1000");
        CHECK(p.host.actions() == (Strings{DICTATE, STOP}));
        // 押している間に状態が変わったら、開始と停止を取り違えない。
        p.play(string(6, '0') + "1");
        p.host.state = "idle";
        p.play(string(12, '0'));
        CHECK(p.host.done.size() == 2);
    }
    {  // ほかで録音が始まったら、選択バーを取り消す
        InteractionPlayer p;
        p.play("1000");
        CHECK(p.host.menu);
        p.host.state = "recording";
        p.play(string(11, '0') + "1000");
        CHECK(p.host.done.empty());
    }
    {  // ほかで録音が終わったら、停止を取り消す
        InteractionPlayer p;
        p.host.state = "recording";
        p.play("1");
        p.host.state = "idle";
        p.play("0000");
        CHECK(p.host.done.empty());
    }
    {  // 見えていない選択バーでは確定できない
        InteractionPlayer p;
        p.host.visible = false;
        p.choose(SEND);
        CHECK(p.host.done.empty());
    }
    {  // 遅れた信号、欠けた信号は取り消す
        InteractionPlayer p;
        p.play("1000");
        p.time += 200;  // 届くのだけが遅れた
        p.play(string(11, '0') + "1000");
        p.play(string(40, '0'));
        p.play("1000");
        p.interaction.receive(discontinuity(p.device), p.time);
        CHECK(!p.host.menu);
        p.play(string(11, '0') + "1000");
        p.lag = 180;
        p.choose(SEND);
        CHECK(p.host.done.empty());
    }
    {  // 接続直後の押下は受け付けない
        InteractionPlayer p(false);
        p.play("01");
        CHECK(!p.host.menu);
    }
}

// レシーバー。押した、離したの変化だけが届き、締め切りは時計で待つ。
static void test_timed_interaction() {
    FakeHost host;
    int64_t time = 10000;
    Timing timing;
    timing.delay = 0;
    timing.radio = false;
    TimedInteraction interaction(host, timing, [&] { return time; });
    auto advance = [&](int ms) {
        for (int i = 0; i < ms; i += 10) {
            time += 10;
            interaction.tick();
        }
    };
    auto press = [&](int hold = 80) {
        interaction.edge(true, time);
        advance(hold);
        interaction.edge(false, time);
    };
    auto choose = [&](const string &action) {
        auto [low, high] = timing.window(action);
        press();
        advance((low + high) / 2 - 80);
        press();
        advance(450);
    };
    CHECK(timing.window(SEND) == std::make_pair(1200, 1700));  // 1 つが光る時間は Bluetooth より短い
    press();  // つないだ直後は受け付けない
    advance(1100);
    CHECK(!host.menu && host.done.empty());
    for (const string &action : ACTIONS) choose(action);
    CHECK(host.actions() == ACTIONS);
    host.done.clear();
    press();  // 1 回押しただけなら、何もせずに消える
    CHECK(host.menu);
    advance(timing.duration() + 300);
    CHECK(!host.menu && host.done.empty());
    press(900);  // 長押しは受け付けない
    advance(300);
    CHECK(!host.menu && host.done.empty());
    advance(1100);
    host.state = "recording";  // 音声入力中は、1 回押すだけで止まる
    press();
    advance(450);
    CHECK(host.actions() == Strings{STOP});
}

static Calibration run_calibration(const std::vector<int> &delays, const string &last = "1" + string(50, '0'), const string &wrong = "") {
    Player p;
    std::map<string, string> labels;
    for (const string &action : ACTIONS) labels[action] = action;
    Calibration session(p.host, Timing(), p.clock, labels);
    p.target = [&](const Signal &signal, int64_t arrived) { session.receive(signal, arrived); };
    for (size_t i = 0; i < delays.size(); i++) {
        p.play(string(21, '0'));
        Timing timing;
        timing.delay = delays[i];
        p.choose(i == 4 && !wrong.empty() ? wrong : session.targets[session.round], timing);
        if (session.result) return session;
    }
    CHECK(!session.result);
    p.play(string(21, '0') + last);
    CHECK(p.host.done.empty());
    return session;
}

static void test_calibration() {
    for (int delay : {0, 330, 800}) {
        Calibration c = run_calibration(std::vector<int>(6, delay));
        CHECK(c.result == optional<bool>(true));
        CHECK(c.delay && std::abs(*c.delay - delay) <= 110);
    }
    // 失敗したら保存しない。
    const optional<bool> failed = false;
    CHECK(run_calibration({0, 450, 900, 0, 450, 900}).result == failed);
    CHECK(run_calibration({300, 300, 300, 900, 900, 900}).result == failed);
    CHECK(run_calibration(std::vector<int>(6, 300), "1" + string(50, '0'), DICTATE).result == failed);
    CHECK(run_calibration(std::vector<int>(6, 300), "1" + string(14, '0') + "1000").result == failed);
    // 信号が途切れたり、何も押されなかったりしたら終える。
    for (int spoil = 0; spoil < 3; spoil++) {
        Player p;
        Calibration session(p.host, Timing(), p.clock, {});
        p.target = [&](const Signal &signal, int64_t arrived) { session.receive(signal, arrived); };
        p.play(string(21, '0'));
        if (spoil == 0) session.receive(discontinuity(p.device), p.time);
        if (spoil == 1) session.reset();
        if (spoil == 2) p.play(string(600, '0'));
        CHECK(session.result == failed);
    }
}

// --- 音声 -------------------------------------------------------------------

static void test_gain() {
    std::vector<int16_t> table = gain_table(20 * std::log10(2));
    for (int sample = -32768; sample < 32768; sample += 5) {
        double value = sample / 32768.0 * 2, excess = std::abs(value) - 0.75;
        if (excess > 0) value = (1 - 0.25 / (1 + 4 * excess)) * (value > 0 ? 1 : -1);
        CHECK(std::abs(table[uint16_t(sample)] - value * 32767) <= 1);
    }
    for (double gain : {-30.0, 0.0, 6.0, 20.0}) {
        table = gain_table(gain);
        bool rising = true;
        for (int sample = -32767; sample < 32768; sample++) rising = rising && table[uint16_t(sample - 1)] <= table[uint16_t(sample)];
        CHECK(rising && table[32767] < 32767);
    }
}

// liblc3 がなければ false。
static bool test_decoder() {
    string path = env("LIBLC3");
    void *lib = nullptr;
    for (const string &name : {path, string("liblc3.so.1"), string("liblc3.so")})
        if (!name.empty() && (lib = dlopen(name.c_str(), RTLD_NOW))) break;
    if (!lib) return false;
    auto size = (unsigned (*)(int, int))dlsym(lib, "lc3_encoder_size");
    auto setup = (void *(*)(int, int, int, void *))dlsym(lib, "lc3_setup_encoder");
    auto encode = (int (*)(void *, int, const void *, int, int, void *))dlsym(lib, "lc3_encode");
    std::vector<max_align_t> memory(size(5000, 48000) / sizeof(max_align_t) + 2);
    void *encoder = setup(5000, 48000, 0, memory.data());
    VoiceMaker sine = [&](int frame) {  // 1 kHz の音
        int16_t wave[240];
        for (int i = 0; i < 240; i++) wave[i] = int16_t(8000 * std::sin(M_PI * (frame * 240 + i) / 24));
        Bytes out(111);
        CHECK(encode(encoder, 0, wave, 1, 111, out.data()) == 0);
        return out;
    };
    Decoder decoder;
    std::vector<int16_t> pcm;
    for (const Voice &frame : feed(packets(reports(string(12, '0')), 5, sine), 500).voice)
        decoder.decode(frame.sequence, frame.payload.data(), VOICE_BYTES, pcm);
    CHECK(pcm.size() == 12 * 22 * 240);
    std::vector<int16_t> steady(pcm.begin() + 2400, pcm.end());
    int crossings = 0;
    for (size_t i = 1; i < steady.size(); i++) crossings += steady[i - 1] < 0 && steady[i] >= 0;
    CHECK(std::abs(crossings - int(steady.size() / 48)) <= 2);
    CHECK(std::abs(*std::max_element(steady.begin(), steady.end()) - 16000) <= 300);  // 初期設定は +6 dB
    CHECK(level(steady.data(), steady.size()) > 0.8);
    // 2 フレーム欠けたら補間する。
    std::vector<int16_t> more;
    Bytes next = sine(0);
    decoder.decode(uint8_t(12 * 22 + 2), next.data(), VOICE_BYTES, more);
    CHECK(more.size() == 240 * 3 && decoder.concealed == 2);
    return true;
}

// 誰かが読んでいる間だけ復号する。
static void test_virtual_mic() {
    char folder[] = "/tmp/dji-vibe-mic-test-XXXXXX";
    CHECK(mkdtemp(folder));
    {
        VirtualMic mic(folder);
        mic.attach();
        CHECK(!mic.wanted());
        int reader = open(mic.path.c_str(), O_RDONLY | O_NONBLOCK);
        char buffer[65536];
        CHECK(read(reader, buffer, 960) == 960);
        CHECK(mic.wanted());
        std::vector<int16_t> sound(240, 0x1111);
        for (int i = 0; i < 40; i++)  // 読み手がいなくなると、たまった声を捨てる
            if (mic.wanted()) mic.write(sound.data(), sound.size());
        CHECK(!mic.wanted());
        ssize_t size = read(reader, buffer, sizeof buffer);
        CHECK(size == 4096 && std::all_of(buffer, buffer + size, [](char c) { return c == 0; }));
        close(reader);
        unlink(mic.path.c_str());
    }
    rmdir(folder);
}

// --- そのほか ---------------------------------------------------------------

static void test_bluetooth() {
    Bytes proto = hex("350c35031901003505190003080c"), record = Bytes{0x09, 0x00, 0x04} + proto;
    Bytes body = Bytes{0x35, uint8_t(record.size() + 2), 0x35, uint8_t(record.size())} + record;
    CHECK(bluetooth::rfcomm_channels(body) == std::vector<int>{12});
    CHECK(bluetooth::rfcomm_channels({0x35, 0x00}).empty());
    CHECK_THROWS(bluetooth::rfcomm_channels({0x35, 0x09, 0x35}));
    const std::pair<const char *, const char *> names[] = {
        {"DJI Mic Mini", "DJI Mic Mini"}, {"DJIMicMini-123ABC", "DJI Mic Mini"}, {" DJI Mic Mini - 82C069 ", "DJI Mic Mini"},
        {"DJI Mic Mini (123xyz)", "DJI Mic Mini"}, {"DJI Mic Mini 2", "DJI Mic Mini 2"}, {"DJIMicMini2-abcdef", "DJI Mic Mini 2"},
        {"DJI MIC MINI2_001122", "DJI Mic Mini 2"}, {"DJI Mic Mini 2S-ABC123", "DJI Mic Mini 2S"}, {"DJI-MIC2-12AB34", "DJI Mic 2"},
        {"DJI-MIC2-12AB", "DJI Mic 2"}, {"DJI Mic 3", "DJI Mic 3"}, {"DJI-MICX-12AB", "DJI Mic (機種不明)"}, {"DJI Mic", "DJI Mic"}};
    for (auto &[name, model] : names) {
        if (bluetooth::model(name) != model) printf("  %s -> %s\n", name, bluetooth::model(name).c_str());
        CHECK(bluetooth::model(name) == model);
    }
    for (const char *name : {"DJI Mic 20", "DJI Mic 3 Pro", "DJI Mic Mini 20", "DJIMicMini2SX-ABC123", "DJI Mic Mini 2 - ABC12",
                             "DJIMicMini-2S", "DJI Mic Mini (2)", "DJI Mic Mini-", "DJI Osmo", "AirPods"})
        CHECK(bluetooth::model(name).empty());
    using bluetooth::choose;
    CHECK(choose({"a"}, "", "") == "a");
    CHECK(choose({}, "", "").empty());
    CHECK_THROWS(choose({"a", "b"}, "", ""));
    CHECK(choose({"a", "b"}, "b", "a") == "b");
    CHECK(choose({"a", "b"}, "", "a") == "a");
    CHECK(choose({"b"}, "", "a").empty());  // 切れた後、別の 1 台へ移らない
}

static void write_file(const string &path, const string &text) {
    make_dirs(parent(path));
    std::ofstream(path) << text;
}

// レシーバーを見分け、2 つの音量キーを 1 つのボタンとして読む。
static void test_receiver() {
    char folder[] = "/tmp/dji-vibe-mic-test-XXXXXX";
    CHECK(mkdtemp(folder));
    auto device = [&](const string &event, const string &vendor, const string &product, const string &name, const string &keys) {
        string base = string(folder) + "/" + event + "/device/";
        write_file(base + "id/vendor", vendor + "\n");
        write_file(base + "id/product", product + "\n");
        write_file(base + "id/bustype", "0003\n");
        write_file(base + "name", name + "\n");
        write_file(base + "capabilities/key", keys + "\n");
    };
    const string volume = "3 0 0 0 c000000000000 0";
    device("event3", "2ca3", "4011", "DJI Mic Mini Consumer Control", volume);
    device("event4", "2ca3", "4011", "DJI Mic Mini", "0");  // 音量キーがない
    device("event5", "046d", "4011", "Other", volume);      // 別の会社
    device("event6", "2ca3", "9999", "DJI Mic Series Mobile Receiver", volume);
    device("event7", "2ca3", "9999", "DJI Something", volume);  // 知らない製品
    setenv("DJI_VIBE_MIC_TEST_INPUTS", folder, 1);
    string dev = string(folder) + "/dev/";
    CHECK(receiver::find() == (std::vector<receiver::Found>{{dev + "event3", "DJI Mic Mini レシーバー", true},
                                                            {dev + "event6", "DJI Mic Series Mobile Receiver", false}}));
    unsetenv("DJI_VIBE_MIC_TEST_INPUTS");
    if (system((string("rm -rf ") + folder).c_str())) failures++;

    int ends[2];
    CHECK(pipe(ends) == 0);
    auto event = [](int ms, int code, int value, int kind = EV_KEY) {
        input_event e{};
        e.input_event_sec = ms / 1000;
        e.input_event_usec = ms % 1000 * 1000;
        e.type = kind;
        e.code = code;
        e.value = value;
        return string((const char *)&e, sizeof e);
    };
    string data = event(1000, 115, 1) + event(1000, 0, 0, 0) + event(1010, 114, 1) + event(1050, 115, 0) + event(1080, 114, 0) +
                  event(1090, 30, 1) + event(1200, 114, 1);
    {
        receiver::Buttons buttons(ends[0]);
        using Edges = std::vector<receiver::Edge>;
        CHECK(write(ends[1], data.data(), 100) == 100);
        CHECK(buttons.read(0) == (Edges{{true, 1000}}));
        CHECK(write(ends[1], data.data() + 100, data.size() - 100) > 0);
        CHECK(buttons.read(0) == (Edges{{false, 1080}, {true, 1200}}));
        CHECK(buttons.read(0).empty());
        close(ends[1]);
        CHECK_THROWS(buttons.read(0));
    }
}

static void test_keys() {
    Keys keys;
    CHECK(desktop::key_command(UNDO, "code", keys) == (Strings{"wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl"}));
    for (const char *terminal : {"com.mitchellh.ghostty", "Alacritty", "org.omarchy.terminal"})
        CHECK(member(desktop::key_command(UNDO, terminal, keys), "underscore"));
    CHECK(desktop::key_command(SEND, "foot", keys) == (Strings{"wtype", "-k", "Return"}));
    keys.undo = "ctrl+shift+z";
    CHECK(desktop::key_command(UNDO, "code", keys) == (Strings{"wtype", "-M", "ctrl", "-M", "shift", "-k", "z", "-m", "shift", "-m", "ctrl"}));
}

static void test_config() {
    char folder[] = "/tmp/dji-vibe-mic-test-XXXXXX";
    CHECK(mkdtemp(folder));
    string path = string(folder) + "/c/config.toml", state = string(folder) + "/s/state.json";
    {
        Config config(path, state);
        config.set_address("A");
        CHECK(!config.calibrated() && config.timing().delay == 550);
        config.save_delay(320);
        CHECK(config.calibrated() && config.timing().delay == 320);
        CHECK(!contains(*read_file(state), "\"A\""));
        config.set_address("B");  // 別のマイクの調整は使わない
        CHECK(!config.calibrated());
        config.set_address("A");
        config.create();
        CHECK(!config.reload());  // 最初に作るファイルは、初期値と同じ
        CHECK(config.error().empty());
        write_file(path, "pace = \"fast\"\norder = [\"send\", \"undo\", \"dictate\"]\n");
        CHECK(config.reload());
        CHECK(!config.reload());
        config.create();
        Config again(path, state);
        again.set_address("A");
        CHECK(again.values() == config.values() && again.values().pace == "fast");
        CHECK(again.values().order == (Strings{SEND, UNDO, DICTATE}));
        CHECK(!again.calibrated());  // 1 拍の長さを変えたら、調整し直す
        write_file(path, "pace = \"?\"\n# 長さを変える\n");
        CHECK(!again.reload());  // 誤りがあれば、前の設定のまま
        CHECK(contains(again.error(), "pace") && again.values().pace == "fast");
        unlink(path.c_str());
        CHECK(again.reload());
        CHECK(again.error().empty() && again.delay() == optional<int>(320));
        again.save_delay(std::nullopt);
        CHECK(!again.calibrated());
        again.set_paused(true);
        CHECK(Config(path, state).paused());
        write_file(state, "broken");
        CHECK(!Config(path, state).calibrated());
    }
    for (const char *text : {"pace = \"x\"", "order = [\"send\"]", "gain_db = 99", "x = 1", "[keys]\nx = \"a\"", "[keys]\nsend = \"a\"",
                             "[keys]\nundo = \"Return\"", "[keys]\nundo = \"foo+z\"", "[keys]\nsend = \"-k\"", "dictation_only = 1",
                             "transmitter = \"x\"", "connection = \"usb\"", "pace = \"fast\"\npace = \"fast\"", "pace = fast", "pace = \"fast"})
        CHECK_THROWS(validate(Toml::parse(text)));
    // 説明つきのひな形は、そのまま初期値になる。書き方の違いも読める。
    CHECK(validate(Toml::parse(TEMPLATE)) == Values());
    Values values = validate(Toml::parse("gain_db = -3.5 # 小さく\r\norder = [\n  'undo', # 先に\n  \"send\",\n  \"dictate\",\n]\n"
                                         "keys = { send = \"ctrl+Return\" }\ntransmitter = \"AA:BB:CC:00:11:22\"\n\"dictation_only\" = true"));
    CHECK(values.gain_db == -3.5 && values.order == (Strings{UNDO, SEND, DICTATE}) && values.keys.send == "ctrl+Return");
    CHECK(values.keys.undo == "ctrl+z" && values.transmitter == "AA:BB:CC:00:11:22" && values.dictation_only);
    CHECK(validate(Toml::parse("keys.undo = \"alt+u\"")).keys.undo == "alt+u");
    if (system((string("rm -rf ") + folder).c_str())) failures++;
}

static void test_tools() {
    CHECK(sha256("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    CHECK(sha256(string(200, 'a')) == "c2a908d98f5df987ade41b5fce213067efbcc21ef2240212a41e54b5e7c28ae5");
    Json parsed = Json::parse("{\"a\": [1, 2.5, \"\\u3042\\n\", true, null], \"b\": {\"c\": -7}}");
    CHECK(parsed.at("a").items[2].text == "あ\n" && parsed.at("b").at("c").whole == -7);
    CHECK(Json::parse(parsed.dump()) == parsed);
    CHECK_THROWS(Json::parse("{\"a\": }"));
    CHECK_THROWS(Json::parse("[1, 2"));
    CHECK(strip(run({"sh", "-c", "echo $PIPEWIRE_NODE"}, 5, {{"PIPEWIRE_NODE", "dji_vibe_mic"}})) == "dji_vibe_mic");
    CHECK_THROWS(run({"sh", "-c", "exit 3"}));
    CHECK_THROWS(run({"sleep", "5"}, 0.2));
    CHECK_THROWS(run({"/nonexistent/command"}));
    // 出力を握ったまま残る子がいても、本体が終われば戻る。
    double began = seconds();
    CHECK(strip(run({"sh", "-c", "sleep 3 & echo started"})) == "started");
    CHECK(seconds() - began < 1);
}

// 光っている位置の表示 (plugin/Beat.js) が、判定の時刻表と合っている。すき間では何も選んで見せない。
static bool test_highlight(const string &beat) {
    if (which("node").empty()) return false;
    Timing timing;
    Json windows = Json::array(), times = Json::array();
    for (const string &action : ACTIONS) {
        Json pair = Json::array();
        pair.push(timing.window(action).first);
        pair.push(timing.window(action).second);
        windows.push(pair);
    }
    for (int t = 0; t < timing.duration() + 400; t += 5) times.push(t);
    Json result = Json::parse(run({"node", "-e", "const { highlight } = require(" + Json(beat).dump() + ");"
                                   "const w = " + windows.dump() + ", t = " + times.dump() + ";"
                                   "console.log(JSON.stringify([false, true].map(r => t.map(e => highlight(w, e, -1, r)))))"}, 20));
    for (size_t i = 0; i < times.items.size(); i++) {
        int64_t t = times.items[i].whole, inside = -1;
        for (int n = 0; n < 3; n++)
            if (windows.items[n].items[0].whole <= t && t < windows.items[n].items[1].whole) inside = n;
        const Json &mark = result.items[0].items[i], &rest = result.items[1].items[i];
        CHECK(rest.is(Json::Object) ? rest.at("at").number() == inside : inside < 0);
        if (inside >= 0) CHECK(mark.at("at").number() == inside && mark.at("width").number() == 1 && mark.at("opacity").number() == 1);
        if (mark.is(Json::Object))
            for (const char *key : {"width", "height", "fill", "opacity"}) CHECK(0 <= mark.at(key).number() && mark.at(key).number() <= 1);
    }
    return true;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    Strings skipped;
    const std::pair<const char *, std::function<void()>> tests[] = {
        {"受信", test_radio}, {"押し方", test_clicks}, {"判定", test_interaction}, {"レシーバーの判定", test_timed_interaction},
        {"調整", test_calibration}, {"音量", test_gain}, {"仮想マイク", test_virtual_mic}, {"Bluetooth", test_bluetooth},
        {"レシーバー", test_receiver}, {"キー", test_keys}, {"設定", test_config}, {"道具", test_tools},
        {"復号", [&] { if (!test_decoder()) skipped.push_back("復号 (liblc3 がありません)"); }},
        {"表示", [&] { if (!test_highlight(argc > 1 ? argv[1] : "plugin/Beat.js")) skipped.push_back("表示 (node がありません)"); }},
    };
    for (auto &[name, test] : tests) {
        int before = failures;
        test();
        printf("%s %s\n", failures == before ? "ok  " : "失敗", name);
    }
    for (const string &name : skipped) printf("省略: %s\n", name.c_str());
    printf("%d 件を確認、失敗 %d\n", checks, failures);
    return failures ? 1 : 0;
}
