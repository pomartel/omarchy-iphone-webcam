# iPhone Webcam for Omarchy

Use your iPhone as a USB webcam with DroidCam, live preview and camera controls.
Open DroidCam on the phone and the Omarchy bar displays a live preview.
The plugin sends video only. Keep using your usual microphone.

![iPhone Webcam panel showing a simulated video call, zoom, focus, light, resolution, mirror and power controls](screenshots/readme.png)

*Simulated video call with an AI-generated portrait in the QML panel.*

## Setup

You need Omarchy, an iPhone with [DroidCam](https://droidcam.app/), and a USB data cable.
The plugin talks directly to the iOS app through usbmuxd. No desktop DroidCam client is required.

On the standard Omarchy kernel, install the dependencies:

```bash
omarchy-pkg-add python ffmpeg usbmuxd linux-omarchy-v4l2loopback v4l2loopback-utils
```

For other kernels, use a matching v4l2loopback module. If you already use
virtual cameras, add a device named **iPhone** with exclusive capabilities
to your existing configuration. Otherwise, on a fresh setup with video10 free:

```bash
echo v4l2loopback | sudo tee /etc/modules-load.d/phone-webcam.conf
echo 'options v4l2loopback devices=1 video_nr=10 card_label="iPhone" exclusive_caps=1' | sudo tee /etc/modprobe.d/phone-webcam.conf
```

Optional browser discovery fix: if a running browser misses the camera,
this rule lets members of the wheel group trigger device events for the
iPhone video device. You can skip it and reopen the browser instead.

```bash
sudo tee /etc/udev/rules.d/71-phone-webcam.rules >/dev/null <<'RULE'
ACTION=="add", SUBSYSTEM=="video4linux", ATTR{name}=="iPhone", RUN+="/usr/bin/chgrp wheel /sys%p/uevent", RUN+="/usr/bin/chmod g+w /sys%p/uevent"
RULE
```

Reboot to load the module and rules, then install the plugin:

```bash
omarchy plugin add https://github.com/pomartel/omarchy-iphone-webcam.git --enable
omarchy bar put pomartel.iphone-webcam --section right
```

## Use

1. Plug in the iPhone, unlock it and trust the computer if prompted.
2. Open DroidCam. The preview opens automatically when the camera is ready.
3. Choose 720p or 1080p before opening the camera in your meeting app.
4. Select **iPhone** as the camera. The bar icon changes color while an app reads it.

Click the zoom value to reset to 1×. Focus, zoom and flashlight controls
act on the phone. Mirroring affects only the preview. Controls depend on
the iOS app and camera. The plugin uses an unofficial DroidCam protocol
that may change with app updates.

**Closing the preview keeps video streaming.** When no app reads the
camera, the plugin reduces decoding to one frame per second. Use **Turn off**
to stop the stream. Reconnecting the phone or restarting the shell can
start it again. Close DroidCam to keep it off.

Preview frames rotate through four temporary JPEGs in the user's runtime
directory and are removed when the preview closes during normal operation.

## Troubleshooting

- No icon? Check the data cable and USB pairing. The icon hides when disconnected.
- Missing virtual camera? Check `v4l2-ctl --list-devices` for **iPhone** and reboot after kernel updates.
- Resolution disabled? Close applications reading the webcam.

## Tests

Run `python3 -B -m unittest` from the repository root. The tests use simulated devices.
