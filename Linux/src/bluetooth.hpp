// マイクの検索、サービス照会、接続。
#pragma once
#include <endian.h>

#include <algorithm>
#include <functional>
#include <regex>

#include "util.hpp"

namespace dvm::bluetooth {
constexpr int CHANNEL = 12;
inline const Strings CONFIRMED = {"DJI Mic Mini", "DJI Mic Mini 2"};

// 名前から機種を推定する。DJI のマイクでなければ空。
inline string model(const string &raw) {
    static const std::regex shared("DJI-MICX-(?:[0-9A-Z]{4}|[0-9A-Z]{6})", std::regex::icase);
    static const std::regex second("DJI-MIC2-[0-9A-Z]{4}", std::regex::icase);
    static const std::regex named("DJI[ -]?Mic(?:[ -]?(Mini ?2S|Mini ?2|Mini)|[ -]?([23]))?"
                                  "(?: *[-_] *[0-9A-Z]{6}| *\\([0-9A-Z]{6}\\))?", std::regex::icase);
    string name = strip(raw);
    if (std::regex_match(name, shared)) return "DJI Mic (機種不明)";
    if (std::regex_match(name, second)) return "DJI Mic 2";
    std::smatch found;
    if (!std::regex_match(name, found, named)) return "";
    string kind;
    for (char c : found[1].matched ? found[1].str() : found[2].str())
        if (c != ' ') kind += tolower((unsigned char)c);
    if (kind == "mini") return "DJI Mic Mini";
    if (kind == "mini2") return "DJI Mic Mini 2";
    if (kind == "mini2s") return "DJI Mic Mini 2S";
    return kind.empty() ? "DJI Mic" : "DJI Mic " + kind;
}

// つなぎ直すまで再試行しても変わらない失敗。
struct Unsupported : Error {
    using Error::Error;
};

struct Device {
    string address, name;
    bool connected = false;
    optional<int> battery;
};

inline string bluetoothctl(const Strings &arguments) {
    Strings command = {"bluetoothctl"};
    command.insert(command.end(), arguments.begin(), arguments.end());
    return finish(command, 10).out;  // 終了コードは見ない
}

// ペアリング済みの DJI のマイク。
inline std::vector<Device> paired() {
    static const std::regex row("Device ([0-9A-F:]{17}) (.+)");
    static const std::regex level("Battery Percentage: \\S+ \\((\\d+)\\)");
    std::vector<Device> found;
    for (const string &line : lines(bluetoothctl({"devices"}))) {
        std::smatch cells;
        if (!std::regex_match(line, cells, row) || model(cells[2]).empty()) continue;
        string info = bluetoothctl({"info", cells[1]});
        Device device{cells[1], cells[2], contains(info, "Connected: yes"), std::nullopt};
        std::smatch battery;
        if (std::regex_search(info, battery, level)) device.battery = std::stoi(battery[1]);
        found.push_back(device);
    }
    return found;
}

// 使う 1 台を決める。切れたマイクの代わりに、別のマイクへ勝手に移らない。なければ空。
inline string choose(const Strings &connected, const string &preferred, const string &pinned) {
    auto has = [&](const string &address) { return std::find(connected.begin(), connected.end(), address) != connected.end(); };
    if (!preferred.empty() || !pinned.empty()) {
        const string &wanted = preferred.empty() ? pinned : preferred;
        return has(wanted) ? wanted : "";
    }
    if (connected.size() > 1) throw Error("送信機を選択: DJI のマイクが複数接続されています。設定ファイルで 1 台を選んでください");
    return connected.empty() ? "" : connected[0];
}

// Bluetooth がオンか。確認できないときはオンとみなす。
inline bool powered() {
    try {
        return !contains(bluetoothctl({"show"}), "Powered: no");
    } catch (const Error &) {
        return true;
    }
}

// SDP 応答から RFCOMM のチャンネル番号を集める。
inline std::vector<int> rfcomm_channels(const std::vector<uint8_t> &data) {
    struct Item {
        int kind;
        size_t start, stop;
    };
    std::vector<int> found;
    auto number = [&](size_t start, size_t stop) {
        uint64_t value = 0;
        for (size_t i = start; i < stop && stop - start <= 8; i++) value = value << 8 | data[i];
        return value;
    };
    auto element = [&](size_t i) {
        if (i >= data.size()) throw Invalid("SDP 応答が壊れています");
        int kind = data[i] >> 3, size = data[i] & 7;
        i++;
        if (kind == 0) return Item{kind, i, i};
        size_t length;
        if (size < 5) {
            length = size_t(1) << size;
        } else {
            size_t width = size_t(1) << (size - 5);
            if (i + width > data.size()) throw Invalid("SDP 応答が壊れています");
            length = number(i, i + width);
            i += width;
        }
        return Item{kind, i, i + length};
    };
    std::function<void(size_t, size_t, int)> walk = [&](size_t i, size_t end, int depth) {
        if (depth > 16) throw Invalid("SDP 応答が壊れています");
        std::vector<Item> items;
        while (i < end) {
            Item item = element(i);
            if (item.stop > end) throw Invalid("SDP 応答が壊れています");
            items.push_back(item);
            if (item.kind == 6 || item.kind == 7) walk(item.start, item.stop, depth + 1);
            i = item.stop;
        }
        if (items.size() >= 2 && items[0].kind == 3 && items[1].kind == 1) {
            // RFCOMM の UUID は 0x0003。16、32、128 ビットのどの形でも届く。
            static const uint8_t base[12] = {0x00, 0x00, 0x10, 0x00, 0x80, 0x00, 0x00, 0x80, 0x5F, 0x9B, 0x34, 0xFB};
            size_t size = items[0].stop - items[0].start;
            bool rfcomm = size <= 8 ? number(items[0].start, items[0].stop) == 3
                          : size == 16 && number(items[0].start, items[0].start + 4) == 3 && !memcmp(&data[items[0].start + 4], base, 12);
            if (rfcomm) found.push_back(int(number(items[1].start, items[1].stop)));
        }
    };
    walk(0, data.size(), 0);
    return found;
}

// カーネルの Bluetooth ソケットの宛先。bluez のヘッダーがなくてもビルドできるよう、ここに書く。
struct L2capAddress {
    sa_family_t family;
    uint16_t psm;
    uint8_t address[6];
    uint16_t cid;
    uint8_t kind;
};
struct RfcommAddress {
    sa_family_t family;
    uint8_t address[6];
    uint8_t channel;
};
constexpr int PROTOCOL_L2CAP = 0, PROTOCOL_RFCOMM = 3;

inline void parse_address(const string &text, uint8_t out[6]) {
    unsigned b[6];
    if (sscanf(text.c_str(), "%2x:%2x:%2x:%2x:%2x:%2x", &b[0], &b[1], &b[2], &b[3], &b[4], &b[5]) != 6)
        throw Error("アドレスを読めません: " + text);
    for (int i = 0; i < 6; i++) out[5 - i] = uint8_t(b[i]);
}

inline std::vector<int> query_channels(const string &address) {
    int fd = socket(AF_BLUETOOTH, SOCK_SEQPACKET | SOCK_CLOEXEC, PROTOCOL_L2CAP);
    if (fd < 0) throw failure("Bluetooth");
    struct Closer {
        int fd;
        ~Closer() { close(fd); }
    } closer{fd};
    set_timeout(fd, SO_SNDTIMEO, 10);
    set_timeout(fd, SO_RCVTIMEO, 10);
    L2capAddress target{};
    target.family = AF_BLUETOOTH;
    target.psm = htole16(1);
    parse_address(address, target.address);
    if (connect(fd, (sockaddr *)&target, sizeof target)) throw failure("サービス照会");
    std::vector<uint8_t> body, more = {0};
    for (int tid = 1; tid < 20; tid++) {
        std::vector<uint8_t> params = {0x35, 0x03, 0x19, 0x11, 0x01, 0xff, 0xff, 0x35, 0x03, 0x09, 0x00, 0x04};
        params.insert(params.end(), more.begin(), more.end());
        std::vector<uint8_t> request = {6, uint8_t(tid >> 8), uint8_t(tid), uint8_t(params.size() >> 8), uint8_t(params.size())};
        request.insert(request.end(), params.begin(), params.end());
        if (send(fd, request.data(), request.size(), MSG_NOSIGNAL) < 0) throw failure("サービス照会");
        uint8_t reply[4096];
        ssize_t size = recv(fd, reply, sizeof reply, 0);
        if (size < 0) throw failure("サービス照会");
        if (size < 8 || reply[0] != 7) break;
        size_t count = reply[5] << 8 | reply[6];
        if (7 + count > size_t(size)) throw Invalid("SDP 応答が壊れています");
        body.insert(body.end(), reply + 7, reply + 7 + count);
        more.assign(reply + 7 + count, reply + size);
        if (more.empty() || more[0] == 0) return rfcomm_channels(body);
    }
    throw Error("サービス照会に失敗しました");
}

// つながったソケットを返す。
inline int connect_to(const string &address) {
    // テストのときだけ、本物のマイクの代わりに指定の場所へつなぐ。
    string stand_in = env("DJI_VIBE_MIC_TEST_LINK");
    if (!stand_in.empty()) return unix_socket(stand_in, false);
    std::vector<int> channels;
    try {
        channels = query_channels(address);
    } catch (const Invalid &error) {
        throw Error(string("サービス照会の応答を読めません: ") + error.what());
    }
    if (channels != std::vector<int>{CHANNEL}) {
        // 別のチャンネルを試すとマイクが固まるという報告がある。
        Strings seen;
        for (int channel : channels) seen.push_back(std::to_string(channel));
        throw Unsupported("対応する通信チャンネルがありません: [" + join(seen, ", ") + "]");
    }
    int fd = socket(AF_BLUETOOTH, SOCK_STREAM | SOCK_CLOEXEC, PROTOCOL_RFCOMM);
    if (fd < 0) throw failure("Bluetooth");
    set_timeout(fd, SO_SNDTIMEO, 10);
    RfcommAddress target{};
    target.family = AF_BLUETOOTH;
    parse_address(address, target.address);
    target.channel = CHANNEL;
    if (connect(fd, (sockaddr *)&target, sizeof target)) {
        Error error = failure("マイク");
        close(fd);
        throw error;
    }
    return fd;
}
}  // namespace dvm::bluetooth
