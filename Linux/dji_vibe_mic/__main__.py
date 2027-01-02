"""dji-vibe-mic の入り口。

run                常駐する（通常は systemd が起動する）
status             状態を表示する
devices            接続できるマイクとアドレス、レシーバーを表示する
pause / resume / toggle-pause   待ち受けを一時停止、開始、切り替える
practice           試し押しを開始、完了する。キーは送らない
calibrate / cancel / reset-calibration   調整、キャンセル、クリアする
test               音声入力をテストする
reconnect          再接続する
"""
import argparse
import signal
import subprocess
import sys
import time

from . import control
from .config import Config

COMMANDS = ("run", "status", "devices", "pause", "resume", "toggle-pause", "practice",
            "calibrate", "cancel", "reset-calibration", "test", "reconnect")


LINKS = {"bluetooth": "Bluetooth", "receiver": "レシーバー"}


def describe(status):
    """診断にも使う文章。マイクの名前やアドレスは含めない。"""
    delay, battery = status["delay"], status["battery"]
    return "\n".join([
        f"状態: {status['text']}",
        f"マイク: {status['device'] or '未接続'}" + (f" / バッテリー {battery}%" if battery is not None else ""),
        f"仮想マイク: {'使用中' if status['reading'] else '未使用' if status['microphone'] else '利用不可'}",
        f"選択バー: {'使えます' if status['shell'] else 'Omarchy シェルにつながっていません'}",
        f"ボタンの接続先: {LINKS.get(status['link'], '未接続')}",
        f"調整: {'調整不要' if status['link'] == 'receiver' else '調整済み (' + str(delay) + ' ms)' if delay is not None else '要調整'}",
        f"直近の確定操作: {status['last']}",
        f"中止 {status['withheld']} / 再接続回数 {status['reconnects']} / ボタン信号の途切れ {status['gaps']}"
        f" / 音声エラー {status['audio_errors']}",
    ] + ([f"注意: {status['warning']}"] if status["warning"] else []))


def run():
    from .audio import Decoder
    from .service import Service, Shell, log
    config = Config()
    config.create()
    decoder = None
    try:
        decoder = Decoder(gain_db=config.gain_db)
    except (OSError, AttributeError) as error:
        log(f"音声は使えません: {error}")
    service = Service(config, Shell(), decoder)
    server = control.listen(service.handle, service.watch)
    if not server:
        sys.exit("すでに動いています")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        service.microphone.ensure()
        service.run()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
        service.stop()


def main():
    parser = argparse.ArgumentParser(prog="dji-vibe-mic", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=COMMANDS, default="status")
    options = parser.parse_args()
    if options.command == "run":
        try:
            return run()
        except (OSError, ValueError) as error:
            sys.exit(f"起動できません: {error}")
    try:
        reply = control.ask("status" if options.command == "devices" else options.command)
        if options.command == "test" and "error" not in reply:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                time.sleep(0.3)
                last = control.ask("status")["last"]
                if last.startswith("音声入力をテスト"):
                    return print(last)
            sys.exit("テストが終わりません")
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("常駐プログラムが動いていません (systemctl --user start dji-vibe-mic)")
    if "error" in reply:
        sys.exit(reply["error"])
    if options.command == "status":
        print(describe(reply))
    if options.command == "devices":
        found = ["  ".join(d) for d in reply["devices"]] + [f"USB  {name}" for name in reply["receivers"]]
        print("\n".join(found) or "DJI のマイクもレシーバーも見つかりません")
    return None


if __name__ == "__main__":
    main()
