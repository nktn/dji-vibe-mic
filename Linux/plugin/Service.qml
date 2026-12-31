import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Beat.js" as Beat

// 常駐プログラムとつながり、選択バーを出す。バーのウィジェットは、ここの status を読む。
// 色、枠線、角の形、文字は Omarchy のテーマに従う。
Item {
  id: root

  readonly property var glyphs: ({ dictate: "󰍬", send: "󰒊", undo: "󰕌" })

  // 常駐プログラムが動いていない間は null。
  property var status: null
  property string error: ""

  property bool opened: false
  property var slots: []
  property double startedAt: 0
  property real elapsed: 0
  property real endsAt: 0
  property int selected: -1
  property string message: ""
  property string messageIcon: ""

  readonly property var windows: slots.map(function(slot) { return [slot[2], slot[3]] })
  readonly property var mark: slots.length > 0 ? Beat.highlight(windows, elapsed, selected, Style.reduceMotion) : null

  function ask(command, args) {
    if (!link.connected) return
    error = ""
    link.write(JSON.stringify(Object.assign({ command: command }, args || {})) + "\n")
    link.flush()
  }

  function receive(line) {
    var order
    try {
      order = JSON.parse(line)
    } catch (e) {
      return
    }
    if (order.status !== undefined) {
      status = order.status
    } else if (order.reply !== undefined) {
      error = order.reply.error || ""
    } else if (order.show !== undefined) {
      hideTimer.stop()
      message = ""
      selected = -1
      startedAt = Date.now() - order.show
      elapsed = order.show
      endsAt = order.end
      slots = order.slots
      opened = true
    } else if (order.select !== undefined) {
      selected = slots.findIndex(function(slot) { return slot[0] === order.select })
    } else if (order.message !== undefined) {
      hideTimer.stop()
      slots = []
      message = order.message
      messageIcon = order.icon ? (glyphs[order.icon] || "") : ""
      opened = true
      if (order.ms > 0) {
        hideTimer.interval = order.ms
        hideTimer.start()
      }
    } else if (order.hide !== undefined) {
      opened = false
    }
  }

  Timer {
    id: hideTimer
    onTriggered: root.opened = false
  }

  FrameAnimation {
    running: root.opened && root.slots.length > 0
    onTriggered: {
      root.elapsed = Date.now() - root.startedAt
      // 常駐プログラムが止まっても、画面に残らないようにする。
      if (root.elapsed > root.endsAt + 1500) root.opened = false
    }
  }

  Socket {
    id: link
    path: Quickshell.env("XDG_RUNTIME_DIR") + "/dji-vibe-mic/control"
    parser: SplitParser { onRead: function(line) { root.receive(line) } }
    onConnectedChanged: {
      if (connected) {
        write('{"command": "watch"}\n')
        flush()
      } else {
        root.status = null
        root.opened = false
      }
    }
  }

  Timer {
    interval: 1000
    repeat: true
    triggeredOnStart: true
    running: !link.connected
    onTriggered: link.connected = true
  }

  OverlayWindow {
    id: panel
    shown: root.opened
    shownKeyboardFocus: WlrKeyboardFocus.None
    WlrLayershell.namespace: "dji-vibe-mic"
    // 表示だけの画面。下のウィンドウのクリックを妨げない。
    mask: Region {}

    // 本当に見えるようになるまで、ボタンの選択を受け付けさせない。
    readonly property bool seen: root.opened && contentRevealed
    onSeenChanged: if (link.connected) {
      link.write(JSON.stringify({ shown: seen }) + "\n")
      link.flush()
    }

    BorderSurface {
      id: card
      readonly property int pad: root.slots.length > 0 ? Style.space(8) : Style.space(16)
      readonly property Item content: root.slots.length > 0 ? dial : note

      width: borderLeft + pad + content.width + pad + borderRight
      height: borderTop + pad + content.height + pad + borderBottom
      anchors.horizontalCenter: parent.horizontalCenter
      anchors.bottom: parent.bottom
      anchors.bottomMargin: Style.space(67)
      color: Util.alpha(Commons.Color.background, 0.97)
      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))
      radius: Style.cornerRadius

      Item {
        id: dial
        readonly property int cell: Style.space(56)

        visible: root.slots.length > 0
        x: card.borderLeft + card.pad
        y: card.borderTop + card.pad
        width: cell * root.slots.length
        height: Style.space(44)

        Rectangle {
          id: highlight
          readonly property bool chosen: root.selected >= 0
          visible: root.mark !== null
          opacity: root.mark ? root.mark.opacity : 0
          width: root.mark ? dial.cell * root.mark.width : 0
          height: root.mark ? dial.height * root.mark.height : 0
          x: root.mark ? dial.cell * (root.mark.at + 0.5) - width / 2 : 0
          y: (dial.height - height) / 2
          radius: Math.min(Style.cornerRadius, height / 2)
          color: chosen ? Commons.Color.accent : Util.alpha(Commons.Color.accent, Style.selectedFillAlpha)
          clip: true

          Rectangle {
            visible: !highlight.chosen
            anchors.left: parent.left
            anchors.bottom: parent.bottom
            anchors.leftMargin: highlight.radius / 2
            width: (parent.width - highlight.radius) * (root.mark ? root.mark.fill : 0)
            height: Math.max(2, Style.space(3))
            color: Commons.Color.accent
          }
        }

        Repeater {
          model: root.slots
          OpticalGlyph {
            required property var modelData
            required property int index
            readonly property bool lit: root.mark !== null && root.mark.width === 1 && root.mark.at === index

            x: dial.cell * index
            width: dial.cell
            height: dial.height
            text: root.glyphs[modelData[0]] || ""
            fontSize: Style.font.display
            paintedSize: Style.space(20)
            color: root.selected === index ? Commons.Color.background : Commons.Color.popups.text
            opacity: lit ? 1 : 0.55
            Accessible.name: modelData[1]
          }
        }
      }

      Row {
        id: note
        visible: root.slots.length === 0
        x: card.borderLeft + card.pad
        y: card.borderTop + card.pad
        spacing: Style.space(11)

        Text {
          visible: root.messageIcon !== ""
          anchors.verticalCenter: parent.verticalCenter
          textFormat: Text.PlainText
          text: root.messageIcon
          font.family: Style.font.family
          font.pixelSize: Style.font.displayLarge
          color: Commons.Color.popups.text
        }

        Text {
          id: noteText
          anchors.verticalCenter: parent.verticalCenter
          width: Math.min(noteSize.advanceWidth + 1, Style.space(420), panel.width * 0.8)
          textFormat: Text.PlainText
          wrapMode: Text.Wrap
          text: root.message
          font: noteSize.font
          color: Commons.Color.popups.text
        }
      }
    }
  }

  TextMetrics {
    id: noteSize
    font.family: Style.font.family
    font.bold: true
    font.pixelSize: Style.font.title
    text: root.message
  }
}
