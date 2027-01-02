// dji-vibe-mic の入り口。常駐プログラムと、それに依頼するコマンドを兼ねる。
#include "service.hpp"

using namespace dvm;

static const char *USAGE = R"(使い方: dji-vibe-mic [コマンド]

run                常駐する（通常は systemd が起動する）
status             状態を表示する
devices            接続できるマイクとアドレス、レシーバーを表示する
pause / resume / toggle-pause   待ち受けを一時停止、開始、切り替える
practice           試し押しを開始、完了する。キーは送らない
calibrate / cancel / reset-calibration   調整、キャンセル、クリアする
test               音声入力をテストする
reconnect          再接続する
)";

static string control_path() { return runtime_dir() + "/dji-vibe-mic/control"; }

// 常駐プログラムに 1 行の JSON で依頼する。動いていなければ Error。
static Json ask(const string &command, double timeout = 2.0) {
    int fd = unix_socket(control_path(), false);
    set_timeout(fd, SO_SNDTIMEO, timeout);
    Json request;
    request["command"] = command;
    LineReader reader{fd, ""};
    string line;
    bool ok = send_all(fd, request.dump() + "\n") && reader.line(line, timeout);
    close(fd);
    if (!ok) throw Error("返事がありません");
    return Json::parse(line);
}

// 診断にも使う文章。マイクの名前やアドレスは含めない。
static string describe(const Json &s) {
    const Json &delay = s.at("delay"), &battery = s.at("battery");
    string link = s.str("link"), device = s.str("device");
    Strings rows = {
        "状態: " + s.str("text"),
        "マイク: " + (device.empty() ? "未接続" : device) + (battery.is(Json::Int) ? " / バッテリー " + std::to_string(battery.whole) + "%" : ""),
        string("仮想マイク: ") + (s.at("reading").truthy() ? "使用中" : s.at("microphone").truthy() ? "未使用" : "利用不可"),
        string("選択バー: ") + (s.at("shell").truthy() ? "使えます" : "Omarchy シェルにつながっていません"),
        string("ボタンの接続先: ") + (link == "bluetooth" ? "Bluetooth" : link == "receiver" ? "レシーバー" : "未接続"),
        "調整: " + (link == "receiver" ? "調整不要" : delay.is(Json::Int) ? "調整済み (" + std::to_string(delay.whole) + " ms)" : "要調整"),
        "直近の確定操作: " + s.str("last"),
        "中止 " + s.at("withheld").dump() + " / 再接続回数 " + s.at("reconnects").dump() + " / ボタン信号の途切れ " + s.at("gaps").dump() +
            " / 音声エラー " + s.at("audio_errors").dump(),
    };
    if (!s.str("warning").empty()) rows.push_back("注意: " + s.str("warning"));
    return join(rows, "\n");
}

static void answer(int client, Service &service) {
    LineReader reader{client, ""};
    string line;
    Json reply;
    auto handle = [&](const Json &request) { return service.handle(request); };
    try {
        if (!reader.line(line, 2)) throw Invalid("依頼を読めません");
        Json request = Json::parse(line);
        if (request.str("command") == "watch") {
            // Omarchy シェルのプラグイン。そのままつなぎ続ける。
            service.screen.serve(reader, handle);
            close(client);
            return;
        }
        reply = service.handle(request);
    } catch (const std::exception &error) {
        reply = Json();
        reply["error"] = error.what();
    }
    set_timeout(client, SO_SNDTIMEO, 2);
    send_all(client, reply.dump() + "\n");
    close(client);
}

// 待ち受けを始める。すでに動いているときは -1。
static int listen_for(Service &service) {
    make_dirs(parent(control_path()), 0700);
    try {
        ask("status", 1);
        return -1;
    } catch (const std::exception &) {
        unlink(control_path().c_str());
    }
    int server = unix_socket(control_path(), true);
    chmod(control_path().c_str(), 0600);
    std::thread([server, &service] {
        while (true) {
            int client = accept4(server, nullptr, nullptr, SOCK_CLOEXEC);
            if (client < 0) {
                if (errno == EINTR) continue;
                return;
            }
            std::thread(answer, client, std::ref(service)).detach();
        }
    }).detach();
    return server;
}

static Service *running = nullptr;
static void stop(int) {
    if (running) running->done = true;
}

static int serve() {
    setvbuf(stdout, nullptr, _IOLBF, 0);
    signal(SIGPIPE, SIG_IGN);
    static Config config;
    config.create();
    static std::unique_ptr<Decoder> decoder;
    try {
        decoder = std::make_unique<Decoder>(config.values().gain_db);
    } catch (const Error &error) {
        log(string("音声は使えません: ") + error.what());
    }
    static Shell shell;
    static Service service(config, shell, decoder.get());
    int server = listen_for(service);
    if (server < 0) {
        fprintf(stderr, "すでに動いています\n");
        _exit(1);  // 待機中のスレッドを待たない
    }
    running = &service;
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    service.microphone.ensure();
    service.run();
    service.stop();
    unlink(control_path().c_str());
    fflush(stdout);
    _exit(0);  // 待機中のスレッドを待たない
}

int main(int argc, char **argv) {
    static const Strings commands = {"run", "status", "devices", "pause", "resume", "toggle-pause", "practice",
                                     "calibrate", "cancel", "reset-calibration", "test", "reconnect"};
    string command = argc > 1 ? argv[1] : "status";
    if (argc > 2 || !member(commands, command)) {
        bool help = command == "-h" || command == "--help";
        fputs(USAGE, help ? stdout : stderr);
        return help ? 0 : 2;
    }
    if (command == "run") {
        try {
            return serve();
        } catch (const std::exception &error) {
            fprintf(stderr, "起動できません: %s\n", error.what());
            return 1;
        }
    }
    Json reply;
    try {
        reply = ask(command == "devices" ? "status" : command);
        if (command == "test" && !reply.has("error")) {
            for (double deadline = seconds() + 20; seconds() < deadline;) {
                nap(0.3);
                string last = ask("status").str("last");
                if (last.rfind("音声入力をテスト", 0) == 0) {
                    puts(last.c_str());
                    return 0;
                }
            }
            fprintf(stderr, "テストが終わりません\n");
            return 1;
        }
    } catch (const std::exception &) {
        fprintf(stderr, "常駐プログラムが動いていません (systemctl --user start dji-vibe-mic)\n");
        return 1;
    }
    if (reply.has("error")) {
        fprintf(stderr, "%s\n", reply.str("error").c_str());
        return 1;
    }
    if (command == "status") puts(describe(reply).c_str());
    if (command == "devices") {
        Strings found;
        for (const Json &device : reply.at("devices").items) found.push_back(device.items[0].text + "  " + device.items[1].text);
        for (const Json &name : reply.at("receivers").items) found.push_back("USB  " + name.text);
        puts(found.empty() ? "DJI のマイクもレシーバーも見つかりません" : join(found, "\n").c_str());
    }
    return 0;
}
