# Omarchy 版（開発中）

初代 DJI Mic Mini を Bluetooth で直接つなぎ、ペアリングボタンで Voxtype の音声入力、送信、取り消しを操作します。

元の macOS 版との違いは [FEATURES.md](FEATURES.md) にまとめています。

**実機ではまだ動作を確かめていません。** 先に下の「実機での確認」を行ってください。

## 使い方

| 状態 | ボタン | 動作 |
| --- | --- | --- |
| 待機中 | 1 回押す | 画面下でマイク（音声入力）→ 紙飛行機（送信）→ 戻る矢印（取り消し）が順に光る |
| 選択中 | 光っている間にもう 1 回押す | その操作を実行する。押さなければ何もしない |
| 音声入力中 | 1 回押す | 音声入力を止める |
| 文字起こし中、画面ロック中 | 押す | 何もしない |

設定で「音声入力のみ」にすると、選択画面を出さず、1 回押すと開始、もう 1 回で停止になります。

素早い 2 度押しは、マイクがレシーバー用に切り替わることがあるので避けてください。

送信は Enter、取り消しは Ctrl+Z です。端末では Ctrl+Z がプログラムを止めてしまうため、代わりに Ctrl+_ を送ります。選んでいる間にウィンドウが変わったときは、キーを送りません。

## 実機での確認

マイクを Bluetooth で接続し、Voxtype で録音していない状態で実行します。

```sh
/usr/bin/python3 dji_probe.py
```

## 導入と校正

```sh
./install.sh
```

最初は、マイクをつないでボタンを 1 回押すと校正が始まります。画面の案内に沿って 7 回操作します。Bluetooth ではボタンの報告が遅れて届くため、その遅れを測っています。校正が終わるまで、ボタンでの操作は実行しません。

校正はマイクごと、1 つの長さごとに保存します。途中で失敗したときは、何も保存しません。

削除は `./install.sh remove` です。

`install.sh` は次の設定も加えます。

- Voxtype のサービスにだけ、仮想マイク `dji_vibe_mic` を使わせます。ほかのアプリの設定は変えません。
- DJI のマイクを通常の Bluetooth 音声機器から外します。通話用の音声接続が始まると、ボタンの信号が止まるためです。

## 操作と設定

アプリ一覧の「DJI Vibe Mic」で設定ウィンドウが開きます。コマンドでも操作できます。

| コマンド | 内容 |
| --- | --- |
| `dji-vibe-mic` | 設定ウィンドウを開く |
| `dji-vibe-mic status` | 状態と診断情報を表示する |
| `dji-vibe-mic toggle-pause` | ボタンの監視を止める、再開する |
| `dji-vibe-mic practice` | キーを送らない試し押しを始める、終える（10 分で自動終了） |
| `dji-vibe-mic calibrate` / `cancel` / `reset-calibration` | 校正する、やめる、消す |
| `dji-vibe-mic test` | Voxtype の録音と音声のつながりを確かめる。文字は入力しない |
| `dji-vibe-mic reconnect` | つなぎ直す |

ログは `journalctl --user -u dji-vibe-mic -f` です。

Waybar に出す場合は、次の項目を加えます。

```json
"custom/dji-vibe-mic": {
  "exec": "~/.local/bin/dji-vibe-mic status --waybar",
  "return-type": "json",
  "interval": 5,
  "on-click": "~/.local/bin/dji-vibe-mic",
  "on-click-right": "~/.local/bin/dji-vibe-mic toggle-pause"
}
```

設定は `~/.config/dji-vibe-mic/config.toml` に保存します。手で書き換えたときは `systemctl --user restart dji-vibe-mic` で反映します。省略した項目は次の初期値です。

```toml
pace = "normal"                        # fast / normal / relaxed。変えたら校正し直す
order = ["dictate", "send", "undo"]
dictation_only = false                 # 音声入力のみ
color = "blue"                         # green / mint / purple / pink / orange / "#RRGGBB"
transmitter = ""                       # 使うマイクのアドレス。空なら自動
gain_db = 6                            # 音量を上げる量。大きい音は割れないよう抑える

[keys]
send = "Return"
undo = "ctrl+z"
undo_terminal = "ctrl+underscore"
```

## テスト

```sh
python3 Tests/test_core.py
python3 Tests/test_service.py   # 約 40 秒。模擬マイクでの通し確認
```
