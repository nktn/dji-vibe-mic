"""dji-vibe-mic の入り口。

run                常駐する（通常は systemd が起動する）
status             状態を表示する
devices            接続できるマイクとアドレスを表示する
pause / resume / toggle-pause   ボタンの監視を止める、再開する、切り替える
practice           試し押しを始める、終える。キーは送らない
calibrate / cancel / reset-calibration   校正する、やめる、消す
test               Voxtype と音声のつながりを確かめる
reconnect          つなぎ直す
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


def describe(status):
    """診断にも使う文章。マイクの名前やアドレスは含めない。"""
    delay, battery = status["delay"], status["battery"]
    return "\n".join([
        f"状態: {status['text']}",
        f"マイク: {status['device'] or '未接続'}" + (f" / 電池 {battery}%" if battery is not None else ""),
        f"仮想マイク: {'録音中' if status['reading'] else '使えます' if status['microphone'] else '使えません'}",
        f"選択画面: {'使えます' if status['shell'] else 'Omarchy シェルにつながっていません'}",
        f"校正: {'済み (' + str(delay) + ' ms)' if delay is not None else 'なし'}",
        f"最後の操作: {status['last']}",
        f"中止 {status['withheld']} / 再接続 {status['reconnects']} / 信号の途切れ {status['gaps']}"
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
                if last.startswith("音声入力のテスト"):
                    return print(last)
            sys.exit("テストが終わりません")
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("常駐プログラムが動いていません (systemctl --user start dji-vibe-mic)")
    if "error" in reply:
        sys.exit(reply["error"])
    if options.command == "status":
        print(describe(reply))
    if options.command == "devices":
        print("\n".join("  ".join(d) for d in reply["devices"]) or "DJI のマイクが見つかりません")
    return None


if __name__ == "__main__":
    main()
