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

  readonly property var rows: !status ? [
    { glyph: "󰐊", label: "起動する", run: "systemctl --user start dji-vibe-mic" }
  ] : [
    { glyph: "󰝁", label: status.practicing ? "試し押しを完了" : "試し押し", hint: "キーを送らずに、押すタイミングを確かめる",
      ask: "practice", off: !linked },
    status.state === "calibrating"
      ? { glyph: "󰜺", label: "調整をキャンセル", hint: "画面の案内に沿って操作しています", ask: "cancel" }
      : { glyph: "󰓾", label: status.delay === null ? "調整" : "再調整", hint: status.dictation_only ? "調整不要（音声入力のみ）"
            : status.delay === null ? "要調整" : "調整済み（遅れ " + status.delay + " ms）",
          ask: "calibrate", off: !linked || status.dictation_only },
    { glyph: "󰙨", label: "音声入力をテスト", hint: "Voxtype まで声が届くか確かめる", ask: "test", off: !linked },
    { glyph: "󰑐", label: "再接続", ask: "reconnect" },
    { glyph: "󰆏", label: "診断情報をコピー", run: "$HOME/.local/bin/dji-vibe-mic status | wl-copy" },
    { glyph: "󰒓", label: "設定ファイルを開く", run: "omarchy-launch-editor \"${XDG_CONFIG_HOME:-$HOME/.config}/dji-vibe-mic/config.toml\"" }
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
    contentWidth: panel.fittedContentWidth(Style.space(340))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(560))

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
          detail: root.status && root.status.battery !== null ? root.status.battery + "%" : ""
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

        // 録音している間だけ動く、マイクの音量。
        Rectangle {
          visible: root.linked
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

            CursorSurface {
              id: row
              required property var modelData
              required property int index

              width: parent.width
              implicitHeight: labels.implicitHeight + Style.space(14)
              hasCursor: root.cursorActive && root.cursor === index + 1
              foreground: root.foreground
              opacity: modelData.off ? 0.45 : 1

              Text {
                id: glyph
                anchors.left: parent.left
                anchors.leftMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(20)
                horizontalAlignment: Text.AlignHCenter
                textFormat: Text.PlainText
                text: row.modelData.glyph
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
                  text: row.modelData.label
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                }

                Text {
                  visible: text !== ""
                  width: parent.width
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  text: row.modelData.hint || ""
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }

              MouseArea {
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: row.modelData.off ? Qt.ArrowCursor : Qt.PointingHandCursor
                onEntered: root.point(row.index + 1)
                onClicked: root.activate(row.index + 1)
              }
            }
          }
        }
      }
    }
  }
}
