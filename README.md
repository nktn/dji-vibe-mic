# dji-vibe-mic Omarchy 版（開発中）

DJI Mic Mini のリンクボタン 1 つで、音声入力、送信、取り消しを選べるようにします。[Omarchy](https://omarchy.org) 4（Hyprland）用です。

これは、macOS 用の [Misakago/dji-vibe-mic](https://github.com/Misakago/dji-vibe-mic) を Omarchy で使えるようにしたフォークです。ボタンの信号の読み方、選び方の判定、調整の手順は元のアプリから移植し、画面は Omarchy のシェルに合わせて作り直しました。コードは [Linux](Linux) にあります。macOS 版の使い方は元のリポジトリを見てください。このブランチに残っている [README.ja.md](README.ja.md) などの各言語のファイルは、元の macOS 版の説明のままです。

> [!WARNING]
> **実機ではまだ動作を確かめていません。** 模擬のマイクを使った自動テストと、Omarchy 4.6.3 のシェルを手元で動かした表示の確認までです。Hyprland 上での動作、本物のマイクとの接続、音声入力へのマイクの受け渡しは未確認です。

<p align="center">
  <img src="Linux/screens/selector.png" width="62%" alt="画面の下に出る選択バー。マイク、紙飛行機、戻る矢印が順に光る">&nbsp;
  <img src="Linux/screens/panel.png" width="34%" alt="バーのアイコンから開くパネル。左から、使えるとき、一時停止中、調整前">
</p>

## 対応

| | 状況 |
| --- | --- |
| Omarchy | 4 系。3 系では動きません |
| マイク | 初代 DJI Mic Mini を Bluetooth で直接つなぐ。ほかの機種は名前を認識してつなぎにいくだけの試験対応 |
| USB レシーバー | 未対応 |
| 音声入力 | Omarchy メニューの Setup > Dictation で選んだ Omarchy Dictation か Voxtype |
| 表示 | 日本語のみ |

元の macOS 版の機能との比較は [Linux/FEATURES.md](Linux/FEATURES.md) にまとめています。

## 使い方

| 状態 | ボタン | 動作 |
| --- | --- | --- |
| 待機中 | 1 回押す | 画面下でマイク（音声入力）→ 紙飛行機（送信）→ 戻る矢印（取り消し）が順に光る |
| 選択中 | 光っている間にもう 1 回押す | その操作を実行する。押さなければ何もしない |
| 音声入力中 | 1 回押す | 音声入力を終了する |
| 文字起こし中、画面ロック中 | 押す | 何もしない |

設定ファイルで `dictation_only = true` にすると、選択バーを出さず、1 回押すと開始、もう 1 回で終了します。

素早い 2 度押しは、マイクがレシーバー用に切り替わることがあるので避けてください。

送信は Enter、取り消しは Ctrl+Z です。端末では Ctrl+Z がプログラムを止めてしまうため、代わりに Ctrl+_ を送ります。選んでいる間にウィンドウが変わったときや、Omarchy メニューやパネルが開いているときは、キーを送りません。

## 実機での確認

導入の前に、マイクのボタンの信号が読めるかを確かめるスクリプトです。マイクを Bluetooth で接続し、音声入力で録音していない状態で実行します。

```sh
/usr/bin/python3 Linux/dji_probe.py
```

## 導入と調整

Omarchy 4 が必要です。音声入力は、Omarchy メニューの Setup > Dictation で選んだ Omarchy Dictation か Voxtype を使います。Omarchy 3 では動きません。

```sh
git clone -b omarchy https://github.com/nktn/dji-vibe-mic
cd dji-vibe-mic
Linux/install.sh
```

最初は、マイクをつないでボタンを 1 回押すと調整が始まります。画面の案内に沿って 7 回操作します。Bluetooth ではボタンの報告が遅れて届くため、その遅れを測っています。調整が終わるまで、ボタンでの操作は実行しません。

調整はマイクごと、1 つの長さごとに保存します。途中で失敗したときは、何も保存しません。

削除は `Linux/install.sh remove` です。

`install.sh` は次の設定も加えます。

- リンクボタンで始めた音声入力にだけ、仮想マイク `dji_vibe_mic` を使わせます。Omarchy Dictation では録音を始めるたびに指定し、Voxtype ではそのサービスに設定します。ほかのアプリの設定は変えません。Omarchy Dictation では、キーボードで始めた音声入力は既定のマイクのままです。
- Omarchy のシェルに、選択バーとバーのアイコンを出すプラグイン `nktn.dji-vibe-mic` を加えます。
- `~/.config/omarchy/extensions/omarchy-menu.jsonc` に、DJI Mic の項目を加えます。削除すると元に戻ります。
- DJI のマイクを通常の Bluetooth 音声機器から外します。通話用の音声接続が始まると、ボタンの信号が止まるためです。

## 操作と設定

選択バーとパネルの色、枠、角、文字は、使っている Omarchy のテーマに合わせて変わります。

- **バーのマイクのアイコン**: クリックすると、今の状態と次にすること、ボタンでできる操作と送るキー、試す・調整・うまく動かないとき・設定に分けた操作が出ます。右クリックで待ち受けの一時停止と開始を切り替えます。バーからアイコンを外すと、プラグイン全体が止まり、選択バーも出なくなります。
- **Omarchy メニューの Setup > DJI Mic**: 待ち受けを一時停止、試し押し、調整、音声入力をテスト、再接続、ログイン時に開く、設定ファイル。
- **コマンド**: 下の表のとおりです。

| コマンド | 内容 |
| --- | --- |
| `dji-vibe-mic status` | 状態と診断情報を表示する |
| `dji-vibe-mic devices` | 使えるマイクとアドレスを表示する |
| `dji-vibe-mic toggle-pause` | 待ち受けを一時停止、開始する |
| `dji-vibe-mic practice` | キーを送らない試し押しを開始、完了する（10 分で自動終了） |
| `dji-vibe-mic calibrate` / `cancel` / `reset-calibration` | 調整、キャンセル、クリアする |
| `dji-vibe-mic test` | 音声入力をテストする。録音と音声のつながりを確かめる。文字は入力しない |
| `dji-vibe-mic reconnect` | 再接続する |

ログは `journalctl --user -u dji-vibe-mic -f` です。

設定は `~/.config/dji-vibe-mic/config.toml` に書きます。保存するとすぐに反映します。書き間違いがあれば知らせて、前の設定のまま動き続けます。ファイルを消すと初期値に戻ります。

```toml
pace = "normal"                        # 1 拍の長さ。fast / normal / relaxed。変えたら調整し直す
order = ["dictate", "send", "undo"]   # アクションの順序
dictation_only = false                 # 音声入力のみ
transmitter = ""                       # 使う送信機のアドレス。空なら自動選択
gain_db = 6                            # 音量を上げる量。大きい音は割れないよう抑える

[keys]
send = "Return"
undo = "ctrl+z"
undo_terminal = "ctrl+underscore"
```

## テスト

```sh
python3 Linux/Tests/test_core.py
python3 Linux/Tests/test_service.py   # 約 40 秒。模擬マイクでの通し確認
```

## ライセンスとクレジット

元のアプリは [Misakago/dji-vibe-mic](https://github.com/Misakago/dji-vibe-mic) です。元のコードも、このフォークで加えた Omarchy 版のコードも [MIT](LICENSE) です。

Omarchy 版は、音声の復号に Arch Linux のパッケージの [liblc3](https://github.com/google/liblc3)（Apache 2.0）を使います。リポジトリに含まれる [Vendor/liblc3](Vendor/liblc3/UPSTREAM.txt) は macOS 版のためのものです。

DJI は各権利者の商標で、MIT ライセンスの対象外です。このプロジェクトは DJI とも Omarchy とも関係のない、非公式のものです。
