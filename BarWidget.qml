pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Hidden until an iPhone is plugged in.
BarWidget {
  id: root
  moduleName: "pomartel.iphone-webcam"

  property var service: bar && bar.shell ? bar.shell.serviceFor(moduleName) : null
  readonly property string phase: service ? service.phase : "absent"
  readonly property bool live: phase === "live"
  readonly property real zoom: service ? service.zoom : 0
  readonly property bool used: live && service.used
  readonly property string status: used ? strings.t("used") : phase === "error" ? strings.t("error." + service.error)
    : phase === "absent" ? "" : strings.t(phase)
  // The shell finds the widget by opened, open() and close():
  //   omarchy-shell shell toggle pomartel.iphone-webcam
  property bool opened: false
  property var previewed: null

  function open() { opened = visible }
  function close() { opened = false }

  // Frames are only written while a card shows them.
  function syncPreview() {
    var wanted = opened ? service : null
    if (wanted === previewed) return
    if (previewed) previewed.previews--
    previewed = wanted
    if (previewed) previewed.previews++
  }

  property bool choosingCamera: false
  readonly property real controlHeight: Style.space(30)

  onOpenedChanged: { choosingCamera = false; syncPreview() }
  onLiveChanged: choosingCamera = false
  onServiceChanged: syncPreview()
  onPhaseChanged: if (phase === "absent") close()
  Component.onDestruction: if (previewed) previewed.previews--

  visible: phase !== "absent"
  implicitWidth: visible ? button.implicitWidth : 0
  implicitHeight: visible ? button.implicitHeight : 0

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // Centers the glyph on its ink and gives it one size, which the icon font does not.
  component GlyphButton: Button {
    id: glyphButton
    property string glyph: ""
    property real glyphSize: Style.space(12)
    width: glyph !== "" ? Style.space(33) : implicitWidth

    OpticalGlyph {
      anchors.fill: parent
      visible: glyphButton.glyph !== ""
      text: glyphButton.glyph
      paintedSize: glyphButton.glyphSize
      fontFamily: glyphButton.fontFamily
      fontSize: glyphButton.iconSize
      color: glyphButton.foreground
    }
  }

  component Control: GlyphButton {
    property string command: ""
    property bool on: false
    height: root.controlHeight
    enabled: root.live
    opacity: enabled ? 1 : 0.4
    // The kit's "selected" look is too close to hovered, as right after a click.
    foreground: on ? Commons.Color.accent : Commons.Color.popups.text
    onClicked: root.service.send(command)
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.phase === "off" ? "󱜷" : "󰖠"
    active: root.phase === "error"
    foreground: root.used ? Commons.Color.accent : root.bar ? root.bar.barForeground : Commons.Color.foreground
    dimmed: !root.live && root.phase !== "error"
    tooltipText: root.status
    onPressed: root.opened = !root.opened
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.opened
    contentWidth: popup.fittedContentWidth(Style.space(510))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      width: parent.width
      spacing: Style.space(10)

      Rectangle {
        width: parent.width
        height: Math.round(width * 9 / 16)
        color: "black"
        clip: true

        Image {
          id: preview
          anchors.fill: parent
          visible: root.live && status !== Image.Null
          fillMode: Image.PreserveAspectFit
          mirror: root.service ? root.service.mirrored : false
          // The JPEG decoder scales down as it reads, far cheaper than full size.
          sourceSize.width: 960
          asynchronous: true
          cache: false
          retainWhileLoading: true

          // A frame that arrives during a decode is skipped, not queued.
          readonly property string latest: root.opened && root.service ? root.service.frame : ""
          onLatestChanged: if (latest === "" || status !== Image.Loading) source = latest
        }

        Text {
          anchors.centerIn: parent
          width: parent.width - Style.space(32)
          visible: !preview.visible
          horizontalAlignment: Text.AlignHCenter
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          text: root.live ? strings.t("starting") : root.status
          color: "white"
          font.family: Style.font.family
          font.pixelSize: Style.font.body
        }

        Rectangle {
          anchors.left: parent.left
          anchors.bottom: parent.bottom
          anchors.margins: Style.space(8)
          width: cameraRow.implicitWidth + Style.space(8)
          height: cameraRow.implicitHeight + Style.space(8)
          visible: root.choosingCamera
          color: Commons.Color.popups.background

          Row {
            id: cameraRow
            anchors.centerIn: parent
            spacing: Style.space(4)

            Repeater {
              model: root.service ? root.service.cameras : []

              Button {
                required property string modelData
                required property int index
                text: strings.t("camera." + modelData.toLowerCase(), modelData)
                foreground: root.service && index === root.service.camera ? Commons.Color.accent : Commons.Color.popups.text
                onClicked: {
                  root.service.send("camera " + index)
                  root.choosingCamera = false
                }
              }
            }
          }
        }
      }

      Item {
        width: parent.width
        height: buttons.implicitHeight

        Row {
          anchors.left: parent.left
          spacing: Style.space(6)

          // As wide as the longest name, so that the others stay in place.
          Button {
            readonly property string name: root.live && root.service.cameras[root.service.camera] || ""
            text: name ? strings.t("camera." + name.toLowerCase(), name) : ""
            width: Style.space(80)
            height: root.controlHeight
            leftAlign: true
            horizontalPadding: Style.space(8)
            enabled: root.live && root.service.cameras.length > 1
            tooltipText: strings.t("camera")
            foreground: root.choosingCamera ? Commons.Color.accent : Commons.Color.popups.text
            onClicked: root.choosingCamera = !root.choosingCamera
          }

          Row {
            Control { iconText: "󰍴"; command: "zoom out"; enabled: root.live && !(root.zoom > 0 && root.zoom <= root.service.zoomMin); tooltipText: strings.t("zoomOut") }

            Control {
              width: Style.space(56)
              text: root.live && root.zoom > 0 ? "󰍉 " + Commons.I18n.formatNumber(root.zoom, 1) + "×" : ""
              command: "zoom reset"
              horizontalPadding: 0
              opacity: 1
              tooltipText: strings.t("zoomReset")
            }

            Control { iconText: "󰐕"; command: "zoom in"; enabled: root.live && !(root.zoom > 0 && root.zoom >= root.service.zoomMax); tooltipText: strings.t("zoomIn") }
          }

          Control { glyph: "󰋱"; command: "focus"; tooltipText: strings.t("focus") }
          Control { glyph: "󰉄"; command: "light"; enabled: root.live && root.service.hasLight; on: root.live && root.service.light; tooltipText: strings.t("light") }
        }

        Row {
          id: buttons
          anchors.right: parent.right
          spacing: Style.space(6)

          // An app cannot follow a change of size while it reads the camera.
          Button {
            text: root.service && root.service.videoHeight ? root.service.videoHeight + "p" : ""
            height: root.controlHeight
            enabled: root.live && !root.used
            opacity: enabled ? 1 : 0.4
            tooltipText: strings.t("resolution")
            foreground: Commons.Color.popups.text
            onClicked: root.service.toggleHeight()
          }

          GlyphButton {
            glyph: "󱃧"
            height: root.controlHeight
            tooltipText: strings.t("mirror")
            foreground: root.service && root.service.mirrored ? Commons.Color.accent : Commons.Color.popups.text
            onClicked: root.service.mirrored = !root.service.mirrored
          }

          Control {
            readonly property string mic: root.service ? root.service.mic : "off"
            on: mic === "on"
            glyph: on ? "󰍬" : "󰍭"
            glyphSize: Style.space(13)  // its thin shape looks smaller than the others
            command: on || mic === "starting" ? "mic off" : "mic on"
            tooltipText: strings.t("mic." + mic)
            foreground: mic === "error" ? Commons.Color.urgent
              : on || mic === "starting" ? Commons.Color.accent : Commons.Color.popups.text
          }

          GlyphButton {
            glyph: "󰐥"
            height: root.controlHeight
            // A click would be lost while the helper restarts.
            enabled: !(root.phase === "error" && root.service.error === "helper")
            opacity: enabled ? 1 : 0.4
            tooltipText: strings.t(root.phase === "off" ? "turnOn" : "turnOff")
            foreground: root.phase === "off" ? Commons.Color.popups.text : Commons.Color.accent
            onClicked: root.service.setCamera(root.phase === "off")
          }
        }
      }
    }
  }
}
