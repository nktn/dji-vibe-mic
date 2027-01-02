import QtQuick
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// バーのアイコンと、クリックで開くパネル。右クリックで一時停止と再開。
Panel {
  id: root
  moduleName: "nktn.dji-vibe-mic"
  ipcTarget: "nktn.dji-vibe-mic"

  readonly property var service: bar?.shell?.serviceFor("nktn.dji-vibe-mic") ?? null
  readonly property var status: service ? service.status : null
  readonly property string state_: status ? status.state : "stopped"
  readonly property bool usable: (state_ === "ready" || state_ === "practice") && status.microphone
  readonly property bool linked: !!status && status.device !== ""
  readonly property string problem: {
    if (!status) return "常駐プログラムが動いていません。"
    if (service.error !== "") return service.error
    return status.warning
  }

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  // キーボードとマウスで共有する選択位置。0 は見出しのスイッチ、1 からは rows。
  property int cursor: 0
  property bool cursorActive: false

  readonly property var glyphs: ({ dictate: "󰍬", send: "󰒊", undo: "󰕌" })
  readonly property var names: ({ dictate: "音声入力", send: "送信", undo: "取り消し" })

  // 選択バーと同じ順に並べた、ボタンでできること。
  readonly property var actions: !status ? [] : status.dictation_only ? ["dictate"] : status.order

  function keyFor(action) {
    if (action === "dictate") return status.dictation
    return status.keys[action].split("+").map(function(part) {
      return part.charAt(0).toUpperCase() + part.slice(1)
    }).join("+")
  }

  // 今の状態で、次に何をすればよいか。
  readonly property string guide: {
    if (!status) return "常駐プログラムが動いていません。下の「起動する」で始めます。"
    if (state_ === "paused") return "ボタンを押しても何も起きません。右上のスイッチで待ち受けを開始します。"
    if (state_ === "calibrating") return "画面下の案内に沿って、送信機のリンクボタンを押してください。"
    if (state_ === "waiting") return status.connection === "receiver"
      ? "送信機とペアリングしたレシーバーを、USB でつないでください。"
      : status.connection === "bluetooth" ? "送信機の電源を入れ、Bluetooth で接続してください。"
      : "送信機の電源を入れ、Bluetooth で接続するか、レシーバーを USB でつないでください。"
    if (state_ === "check") return "動作を確かめていないレシーバーです。下の「試し押し」を始めて、送信機のリンクボタンを 1 回押してください。"
    if (state_ === "practice") return "試し押し中です。押しても選ぶだけで、キーは送信しません。"
    if (state_ === "uncalibrated") return "初めに調整が必要です。送信機のリンクボタンを 1 回押すと始まります。"
    if (status.dictation_only) return "送信機のリンクボタンを 1 回押して音声入力を開始、もう 1 回で終了します。"
    return "送信機のリンクボタンを 1 回押すと、画面下に選択バーが出ます。目的のアイコンが光ったら、もう 1 回押して確定します。"
  }

  readonly property var rows: !status ? [
    { glyph: "󰐊", label: "起動する", run: "systemctl --user start dji-vibe-mic" }
  ] : [
    { section: "試す",
      glyph: "󰝁", label: status.practicing ? "試し押しを完了" : "試し押し", hint: "キーを送信せずに、ボタンの操作を練習する",
      ask: "practice", off: !linked },
    { glyph: "󰙨", label: "音声入力をテスト", hint: "声が音声入力まで届くか確かめる。文字は入力しない", ask: "test", off: !linked },
    status.state === "calibrating"
      ? { section: "調整", glyph: "󰜺", label: "調整をキャンセル", hint: "設定は変更されません", ask: "cancel" }
      : { section: "調整", glyph: "󰓾", label: status.delay === null ? "調整" : "再調整",
          hint: status.link === "receiver" ? "調整不要（レシーバー）" : status.dictation_only ? "調整不要（音声入力のみ）"
            : status.delay === null ? "要調整。押すタイミングのずれを測る" : "調整済み。押すタイミングがずれるときにやり直す",
          ask: "calibrate", off: !linked || status.dictation_only || status.link === "receiver" },
    { section: "うまく動かないとき",
      glyph: "󰑐", label: "再接続", hint: "ボタンが反応しないときに試す", ask: "reconnect" },
    { glyph: "󰆏", label: "診断情報をコピー", hint: "状態をまとめてクリップボードに入れる", run: "$HOME/.local/bin/dji-vibe-mic status | wl-copy" },
    { section: "設定",
      glyph: "󰒓", label: "設定ファイルを開く", hint: "接続方法、アクションの順序、1 拍の長さ、ショートカットを変える",
      run: "omarchy-launch-editor \"${XDG_CONFIG_HOME:-$HOME/.config}/dji-vibe-mic/config.toml\"" }
  ]

  function move(step) {
    if (!cursorActive) {
      cursorActive = true
      return
    }
    cursor = Math.max(status ? 0 : 1, Math.min(rows.length, cursor + step))
  }

  function point(index) {
    cursorActive = true
    cursor = index
  }

  function activate(index) {
    if (index === 0) {
      if (status) service.ask("toggle-pause")
      return
    }
    var row = rows[index - 1]
    if (!row || row.off) return
    if (row.ask) service.ask(row.ask)
    else if (bar) bar.run(row.run)
    // 案内は画面の下に出るので、パネルが重ならないように閉じる。開いたままだとキーも送れない。
    if (row.ask !== "reconnect") close()
  }

  onOpenedChanged: if (opened) {
    cursorActive = false
    cursor = status ? 0 : 1
    if (service) service.error = ""
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.usable || root.state_ === "calibrating" ? "󰍬" : "󰍭"
    active: !!root.status && root.status.reading
    opacity: root.usable ? 1 : 0.6
    tooltipText: "DJI Mic: " + (root.status ? root.status.text : "停止中")
    onPressed: function(which) {
      if (which === Qt.RightButton) root.activate(0)
      else root.toggle()
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(360))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(720))

    content: PanelKeyCatcher {
      anchors.fill: parent
      implicitHeight: column.implicitHeight
      onMoveRequested: function(dx, dy) { if (dy !== 0) root.move(dy) }
      onActivateRequested: if (root.cursorActive) root.activate(root.cursor)
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Column {
        id: column
        width: parent.width
        spacing: Style.space(12)

        PanelHero {
          id: hero
          width: parent.width
          title: root.linked ? root.status.device : "DJI Mic"
          meta: root.status ? root.status.text : "停止中"
          detail: root.status && root.status.battery !== null ? "󰁹 " + root.status.battery + "%" : ""
          foreground: root.foreground
          fontFamily: root.fontFamily
          iconOpacity: root.usable ? 1 : 0.5
          iconComponent: Component {
            Text {
              textFormat: Text.PlainText
              text: button.text
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.display
            }
          }
          trailingControl: Component {
            ToggleSwitch {
              visible: root.status !== null
              checked: root.status !== null && !root.status.paused
              hasCursor: root.cursorActive && root.cursor === 0
              foreground: root.foreground
              onHovered: function(on) { if (on) root.point(0) }
              onToggled: root.activate(0)
            }
          }
        }

        Text {
          visible: root.problem !== ""
          width: parent.width
          textFormat: Text.PlainText
          wrapMode: Text.Wrap
          text: root.problem
          color: root.urgent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        Text {
          width: parent.width
          textFormat: Text.PlainText
          wrapMode: Text.Wrap
          text: root.guide
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        // ボタンでできること。選択バーと同じ順、同じアイコンで並べる。
        Row {
          id: legend
          visible: root.actions.length > 0
          width: parent.width
          spacing: Style.space(6)

          Repeater {
            model: root.actions

            Rectangle {
              required property string modelData
              required property int index

              width: (legend.width - legend.spacing * (root.actions.length - 1)) / root.actions.length
              height: cell.implicitHeight + Style.space(16)
              radius: Style.cornerRadius
              color: Util.alpha(root.foreground, 0.06)

              Column {
                id: cell
                anchors.centerIn: parent
                width: parent.width
                spacing: Style.space(3)

                Text {
                  width: parent.width
                  horizontalAlignment: Text.AlignHCenter
                  textFormat: Text.PlainText
                  text: root.glyphs[modelData]
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.display
                }

                Text {
                  width: parent.width
                  horizontalAlignment: Text.AlignHCenter
                  textFormat: Text.PlainText
                  text: (root.actions.length > 1 ? (index + 1) + " " : "") + root.names[modelData]
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                }

                Text {
                  width: parent.width
                  horizontalAlignment: Text.AlignHCenter
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  text: root.keyFor(modelData)
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }
            }
          }
        }

        // 録音している間だけ出る、マイクの音量。
        Column {
          visible: root.status !== null && root.status.reading
          width: parent.width
          spacing: Style.space(4)

          PanelSectionHeader {
            text: "仮想マイクのレベル"
            foreground: root.foreground
            fontFamily: root.fontFamily
          }

          Rectangle {
            width: parent.width
            height: Math.max(Style.space(4), 2)
            radius: Math.min(Style.cornerRadius, height / 2)
            color: Util.alpha(root.foreground, 0.15)

            Rectangle {
              width: parent.width * (root.status ? root.status.level : 0)
              height: parent.height
              radius: parent.radius
              color: Commons.Color.accent
              Behavior on width { NumberAnimation { duration: Style.duration(200) } }
            }
          }
        }

        Text {
          visible: root.status !== null
          width: parent.width
          textFormat: Text.PlainText
          elide: Text.ElideRight
          text: root.status ? "直近の確定操作: " + root.status.last : ""
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        PanelSeparator { foreground: root.foreground }

        Column {
          width: parent.width
          spacing: Style.space(4)

          Repeater {
            model: root.rows

            Column {
              id: entry
              required property var modelData
              required property int index

              width: parent.width
              spacing: Style.space(4)

              PanelSectionHeader {
                visible: !!entry.modelData.section
                text: entry.modelData.section || ""
                foreground: root.foreground
                fontFamily: root.fontFamily
                topPadding: entry.index > 0 ? Style.space(8) : 0
                leftPadding: Style.space(10)
              }

              CursorSurface {
                id: row
                width: parent.width
                implicitHeight: labels.implicitHeight + Style.space(14)
                hasCursor: root.cursorActive && root.cursor === entry.index + 1
                foreground: root.foreground
                opacity: entry.modelData.off ? 0.45 : 1

                Text {
                  id: glyph
                  anchors.left: parent.left
                  anchors.leftMargin: Style.space(10)
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(20)
                  horizontalAlignment: Text.AlignHCenter
                  textFormat: Text.PlainText
                  text: entry.modelData.glyph
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.icon
                }

                Column {
                  id: labels
                  anchors.left: glyph.right
                  anchors.leftMargin: Style.space(10)
                  anchors.right: parent.right
                  anchors.rightMargin: Style.space(10)
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(1)

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    text: entry.modelData.label
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                  }

                  Text {
                    visible: text !== ""
                    width: parent.width
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    text: entry.modelData.hint || ""
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }

                MouseArea {
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: entry.modelData.off ? Qt.ArrowCursor : Qt.PointingHandCursor
                  onEntered: root.point(entry.index + 1)
                  onClicked: root.activate(entry.index + 1)
                }
              }
            }
          }
        }
      }
    }
  }
}
