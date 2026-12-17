import QtQuick
import Quickshell.Io

// Runs phonecam.py once for every bar, and holds what the widgets show.
Item {
  id: root

  property var shell: null

  // absent, waiting, starting, live, off or error
  property string phase: "absent"
  property string error: ""
  property string frame: ""
  // An app is reading the camera.
  property bool used: false
  property int videoHeight: 0
  // As the phone reports them; a zoom of 0 is not known yet.
  property real zoom: 0
  property real zoomMin: 1
  property real zoomMax: 1
  property string mic: "off"
  property bool light: false
  property bool hasLight: true
  // DroidCam names its cameras; the index of the one in use is -1 until known.
  property var cameras: []
  property int camera: -1
  property bool openWhenReady: false
  property double interruptedAt: 0
  property bool mirrored: true
  property int previews: 0

  function setCamera(on) { send(on ? "on" : "off") }
  function toggleHeight() { send("height " + (videoHeight === 1080 ? 720 : 1080)) }
  function toggleMirror() {
    mirrored = !mirrored
    send(mirrored ? "mirror on" : "mirror off")
  }
  function send(command) { if (helper.running) helper.write(command + "\n") }

  onPreviewsChanged: {
    if (previews === 0) frame = ""
    send(previews > 0 ? "preview on" : "preview off")
  }
  onPhaseChanged: {
    if (phase !== "live") {
      frame = ""
      zoom = 0
      zoomMin = zoomMax = 1
      mic = "off"
      light = false
      hasLight = true
      cameras = []
      camera = -1
    }
  }

  function openPanel() { if (shell) shell.summon("pomartel.iphone-webcam", "{}") }

  function receive(line) {
    var message
    try { message = JSON.parse(line) } catch (e) { return }
    if (message.mic && phase === "live") {
      mic = message.mic
    } else if (message.frame) {
      if (phase === "live" && previews > 0) frame = "file://" + message.frame
    } else if (message.zoom && phase === "live") {
      zoomMin = message.zoomMin
      zoomMax = message.zoomMax
      zoom = message.zoom
      light = message.light === true
      hasLight = message.light !== null
      cameras = message.cameras
      camera = message.camera
    } else if (message.height) {
      videoHeight = message.height
    } else if (message.mirrored !== undefined) {
      mirrored = message.mirrored === true
    } else if (message.used !== undefined) {
      used = message.used === true
    } else if (message.state) {
      error = message.error || ""
      if (message.state !== "live") {
        if (used) interruptedAt = Date.now()
        used = false
      }
      // The panel opens when the camera connects, not when it is turned back on
      // or when it comes back in the middle of a call.
      if (message.state === "waiting" || message.state === "absent") openWhenReady = true
      if (message.state === "off") openWhenReady = false
      phase = message.state
      if (phase === "live") {
        if (openWhenReady && Date.now() - interruptedAt > 120000) Qt.callLater(openPanel)
        openWhenReady = false
      }
    }
  }

  Process {
    id: helper
    running: true
    stdinEnabled: true
    command: ["python3", "-B", decodeURIComponent(String(Qt.resolvedUrl("phonecam.py")).replace(/^file:\/\//, ""))]
    stdout: SplitParser { onRead: function(line) { root.receive(line) } }
    onStarted: if (root.previews > 0) root.send("preview on")
    onExited: {
      root.used = false
      if (root.phase !== "absent") { root.error = "helper"; root.phase = "error" }
      restart.start()
    }
  }

  Timer { id: restart; interval: 5000; onTriggered: helper.running = true }
}
