# Omarchy 版（開発中）

初代 DJI Mic Mini を Bluetooth で直接つなぎ、ペアリングボタンで Voxtype の音声入力、送信、取り消しを操作します。

**実機ではまだ動作を確かめていません。** 先に下の「実機での確認」を行ってください。

## 使い方

| 状態 | ボタン | 動作 |
| --- | --- | --- |
| 待機中 | 1 回押す | 画面下でマイク（音声入力）→ 紙飛行機（送信）→ 戻る矢印（取り消し）が順に光る |
| 選択中 | 光っている間にもう 1 回押す | その操作を実行する。押さなければ何もしない |
| 音声入力中 | 1 回押す | 音声入力を止める |
| 文字起こし中 | 押す | 何もしない |

素早い 2 度押しは、マイクがレシーバー用に切り替わることがあるので避けてください。

送信は Enter、取り消しは Ctrl+Z です。端末では Ctrl+Z がプログラムを止めてしまうため、代わりに Ctrl+_ を送ります。選んでいる間にウィンドウが変わったときは、キーを送りません。

## 実機での確認

マイクを Bluetooth で接続し、Voxtype で録音していない状態で実行します。

```sh
/usr/bin/python3 dji_probe.py
```

## 導入

```sh
./install.sh
cd ~/.local/share/dji-vibe-mic && /usr/bin/python3 -m dji_vibe_mic calibrate
systemctl --user start dji-vibe-mic
```

校正が終わるまで、送信と取り消しは実行しません。ログは `journalctl --user -u dji-vibe-mic -f`、削除は `./install.sh remove` です。

`install.sh` は次の設定も加えます。

- Voxtype のサービスにだけ、仮想マイク `dji_vibe_mic` を使わせます。ほかのアプリの設定は変えません。
- DJI Mic Mini を通常の Bluetooth 音声機器から外します。通話用の音声接続が始まると、ボタンの信号が止まるためです。

## 設定

`~/.config/dji-vibe-mic/config.toml`（省略可。値は初期値）

```toml
pace = "normal"                        # fast / normal / relaxed。変えたら校正し直す
order = ["dictate", "send", "undo"]
gain_db = 6                            # 音量を上げる量。大きい音は割れないよう抑える

[keys]
send = "Return"
undo = "ctrl+z"
undo_terminal = "ctrl+underscore"
```

## テスト

```sh
python3 Tests/test_core.py
python3 Tests/test_service.py   # 約 25 秒
```
