# iPhone Webcam for Omarchy

Look sharper on your next call: use your iPhone's camera instead of your laptop's webcam.
Plug it in, open DroidCam, and a live preview appears in your Omarchy bar.
Switch lenses, zoom and refocus from there, without reaching for your phone.

![iPhone Webcam panel showing a simulated video call, with camera, zoom, focus, light, resolution, mirror, microphone and power controls](screenshots/readme.png)

*Simulated video call with an AI-generated portrait in the QML panel.*

## Setup

You need Omarchy, an iPhone with [DroidCam](https://droidcam.app/), and a USB data cable.
The plugin talks directly to the iOS app through usbmuxd. No desktop DroidCam client is required.

On the standard Omarchy kernel, install the dependencies:

```bash
omarchy-pkg-add python ffmpeg pipewire-audio speex usbmuxd linux-omarchy-v4l2loopback v4l2loopback-utils
```

For other kernels, use a matching v4l2loopback module. If you already use
virtual cameras, add a device named **iPhone Camera** with exclusive capabilities
to your existing configuration. Otherwise, on a fresh setup with video10 free:

```bash
echo v4l2loopback | sudo tee /etc/modules-load.d/phone-webcam.conf
echo 'options v4l2loopback devices=1 video_nr=10 card_label="iPhone Camera" exclusive_caps=1' | sudo tee /etc/modprobe.d/phone-webcam.conf
```

Optional browser discovery fix: if a running browser misses the camera,
this rule lets members of the wheel group trigger device events for the
iPhone video device. You can skip it and reopen the browser instead.

```bash
sudo tee /etc/udev/rules.d/71-phone-webcam.rules >/dev/null <<'RULE'
ACTION=="add", SUBSYSTEM=="video4linux", ATTR{name}=="iPhone Camera", RUN+="/usr/bin/chgrp wheel /sys%p/uevent", RUN+="/usr/bin/chmod g+w /sys%p/uevent"
RULE
```

Reboot to load the module and rules, then install the plugin:

```bash
omarchy plugin add https://github.com/pomartel/omarchy-iphone-webcam.git --enable
omarchy bar put pomartel.iphone-webcam --section right
```

## Use

1. Plug in the iPhone, unlock it and trust the computer if prompted.
2. Open DroidCam. The first time, click the bar icon, then the power button: the camera stays off until you turn it on.
   From then on, it starts and the preview opens by themselves whenever DroidCam is ready.
3. Choose 720p or 1080p before opening the camera in your meeting app.
4. Select **iPhone Camera** as the camera. The bar icon changes color while an app reads it.

The microphone starts off. Click it to start audio, then select **iPhone Microphone** in your call. Allow DroidCam microphone access on iOS if prompted. Audio uses Speex and PipeWire (pw-cat), in mono at 16 kHz. Closing the panel leaves the microphone running. Click again to remove the source. Turning off the camera, changing resolution or losing the stream also turns the mic off. Check your meeting app for automatic fallback to another input.

Upgrading from **iPhone**? The old camera name still works. To rename it, update the card label and the optional udev name match above, then reboot.

Click the name of the camera to choose another: front, back, telephoto or ultra wide,
depending on the iPhone. The video freezes for a second or two during the switch.
The front camera has no light.

Click the zoom value to reset to 1×. Focus, zoom and flashlight controls
act on the phone. Mirroring affects only the preview. Controls depend on
the iOS app and camera. The plugin uses an unofficial DroidCam protocol
that may change with app updates.

The plugin remembers the camera, resolution, mirroring and whether the webcam is on,
even after a restart. The microphone always starts off.

**Closing the preview keeps video streaming.** When no app reads the
camera, the plugin reduces decoding to one frame per second. Use the power
button to stop the stream. The camera then stays off, even after reconnecting
the phone or restarting the shell, until you turn it on again.

## Privacy and permissions

The plugin runs with your user permissions inside the Omarchy shell and starts
a Python helper and FFmpeg. It connects to DroidCam through the local usbmuxd
socket. It does not connect over Wi-Fi, upload media or save audio recordings.
The camera is off until you first turn it on, and your last choice is remembered.
Any application with permission to read the virtual camera can receive video
while streaming. The colored icon indicates a reader, not whether the phone
is filming. Mirroring changes only the preview.

Each frame is checked before it is decoded: incomplete images, and those over
4 megapixels, are refused and the stream restarts.

Preview frames rotate through four temporary JPEGs in the user's runtime
directory and are removed when the preview closes during normal operation.

## Troubleshooting

- No icon? Check the data cable and USB pairing. The icon hides when disconnected.
- Missing virtual camera? Check `v4l2-ctl --list-devices` for **iPhone Camera** and reboot after kernel updates.
- Red icon while DroidCam is open? If the error persists, swipe the app closed on the iPhone and open it again. The plugin reconnects by itself.
- Resolution disabled? Close applications reading the webcam.

## Tests

Run `python3 -B -m unittest` from the repository root. The tests use simulated devices.

## Removal

Close DroidCam and applications using the webcam, then run:

```bash
omarchy plugin remove pomartel.iphone-webcam
```

The following cleanup is optional. Run it only if you created these files
during setup and no other camera depends on them. Check their contents first,
especially if you have since added another virtual camera.

```bash
sudo rm -i /etc/modules-load.d/phone-webcam.conf /etc/modprobe.d/phone-webcam.conf
sudo rm -i /etc/udev/rules.d/71-phone-webcam.rules
rm -i "${XDG_STATE_HOME:-$HOME/.local/state}/phone-webcam-"{enabled,height,camera,mirror}
```

Skip the udev command if you did not install the optional rule. The rule
allows members of the wheel group to write to the kernel event attribute of
video devices named iPhone Camera. Reboot after cleanup to discard the current
device permissions and apply the module changes. Shared packages can stay installed.

## License

[MIT](LICENSE). This independent plugin is not affiliated with or endorsed
by Apple or Dev47Apps. iPhone and DroidCam belong to their respective owners.
The license covers this plugin, not the DroidCam app.
