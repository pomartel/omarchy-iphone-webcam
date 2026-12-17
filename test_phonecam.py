"""Run with python3 -B -m unittest from the plugin directory. No hardware needed."""

import io
import json
import os
import struct
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import phonecam as p


def segment(marker, body):
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def jpeg(width=1280, height=720, sof=0xC0, scan=b"\x12\xff\x00\xff\xd0\x34", end=b"\xff\xd9"):
    size = segment(sof, struct.pack(">BHHB", 8, height, width, 3) + bytes(9))
    return b"\xff\xd8" + segment(0xE1, b"\xff\xd8\xff\xd9") + segment(0xDB, bytes(65)) + size \
        + segment(0xDA, bytes(10)) + scan + end


class WebcamTests(unittest.TestCase):
    def setUp(self):
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.multiple(p, STATE=state, **{
            f"{name}_FILE": os.path.join(state, name) for name in ("ENABLED", "HEIGHT", "CAMERA", "MIRROR")}))
        self.app = p.App()
        self.app.enabled = True
        self.app.emit = Mock()
        self.app.clear_preview = Mock()
        self.usb = self.enterContext(patch.object(p, "usb_device", return_value=1))
        self.present = self.enterContext(patch.object(p, "iphone_present", return_value=True))
        self.enterContext(patch.object(p, "UNPLUG_GRACE", 0))
        self.enterContext(patch.object(p, "announce"))
        self.output = self.enterContext(patch.object(p, "loopback_device", return_value="mock"))
        self.stream = self.enterContext(patch.object(p, "open_stream"))
        self.frame = self.enterContext(patch.object(p, "read_frame", side_effect=[b"jpeg", ConnectionError()]))
        self.ready = self.enterContext(patch.object(p, "is_capturing", return_value=False))
        self.camera = self.enterContext(patch.object(p, "Camera")).return_value
        self.camera.started = False
        self.camera.deadline = float("inf")

    def test_microphone_requires_live_phone(self):
        with patch("microphone.threading.Thread") as worker:
            self.app.mic.start(lambda: self.app.phone)
            worker.assert_not_called()

    def test_video_loss_stops_microphone(self):
        self.ready.return_value = True
        self.app.mic = Mock()
        self.app.step()
        self.app.mic.stop.assert_called_once()

    def test_off_until_turned_on(self):
        app = p.App()
        app.emit = Mock()
        app.step()
        self.assertEqual(app.state, ("off", ""))
        self.stream.assert_not_called()

    def test_choice_survives_restart(self):
        for enabled in (True, False):
            self.app.set_enabled(enabled)
            self.assertEqual(p.App().enabled, enabled)

    def test_settings_survive_restart(self):
        self.assertIsNone(self.app.camera)
        self.assertEqual(self.app.height, 720)
        with patch.object(p.sys, "stdin", ["camera 3\n", "height 1080\n", "mirror off\n"]), \
                patch.object(p.os, "_exit"), patch.object(p.shutil, "rmtree"):
            self.app.read_commands()
        app = p.App()
        self.assertEqual((app.camera, app.height, app.load(p.MIRROR_FILE)), (3, 1080, "off"))

    def test_invalid_settings_are_ignored(self):
        for content in (b"", b"\xff", b"-1", b"999999", b"\xc2\xb2"):
            for path in (p.CAMERA_FILE, p.HEIGHT_FILE):
                with open(path, "wb") as file:
                    file.write(content)
            app = p.App()
            self.assertEqual((app.camera, app.height), (None, 720))

    def test_unreadable_choice_means_off(self):
        for content in (b"", b"\xff", b"yes"):
            with open(p.ENABLED_FILE, "wb") as file:
                file.write(content)
            self.assertFalse(p.App().enabled)

    def test_manual_off_survives_mux_failure_and_unplug(self):
        self.app.enabled = False
        self.usb.side_effect = [TimeoutError(), None, None]
        for _ in range(2):
            self.app.step()
            self.assertFalse(self.app.enabled)
            self.assertEqual(self.app.state, ("off", ""))
        self.present.return_value = False
        self.app.step()
        self.assertEqual(self.app.state, ("absent", ""))
        self.usb.side_effect = None
        self.app.step()
        self.assertEqual(self.app.state, ("off", ""))
        self.stream.assert_not_called()

    def test_cleanup_failure_still_closes_camera(self):
        self.app.clear_preview.side_effect = PermissionError()
        self.app.step()
        self.camera.close.assert_called_once()

    def test_wait_for_capture(self):
        self.app.step()
        self.assertNotIn(unittest.mock.call(state="live", error=""), self.app.emit.call_args_list)
        self.assertEqual(self.app.state, ("error", "stream"))

    def test_output_timeout(self):
        self.camera.deadline = 0
        self.app.step()
        self.assertEqual(self.app.state, ("error", "output"))

    def test_output_permission(self):
        self.camera.write.side_effect = PermissionError()
        self.app.step()
        self.assertEqual(self.app.state, ("error", "output"))

    def test_usb_timeout(self):
        self.usb.side_effect = TimeoutError()
        self.app.step()
        self.assertEqual(self.app.state, ("error", "usb"))

    def test_unplugging_is_not_an_error(self):
        self.ready.return_value = True
        self.app.show_preview = Mock()
        self.present.return_value = False
        self.app.step()  # the stream breaks
        self.usb.side_effect = ConnectionRefusedError()  # usbmuxd left its socket
        for enabled in (True, False):
            self.app.enabled = enabled
            self.app.step()
            self.assertEqual(self.app.state, ("absent", ""))
        for call in self.app.emit.call_args_list:
            self.assertNotEqual(call.kwargs.get("state"), "error")

    def test_closed_app(self):
        self.stream.side_effect = p.AppClosed()
        self.app.step()
        self.assertEqual(self.app.state, ("waiting", ""))

    def test_reconnect_refreshes_controls(self):
        self.ready.return_value = True
        self.app.camera = 0
        self.app.show_preview = Mock()
        self.app.step()
        self.assertEqual(self.app.camera_wanted, 0)
        self.assertTrue(self.app.info_wanted.is_set())
        self.assertEqual(self.app.session, 1)
        self.assertIsNone(self.app.phone)
        self.app.emit.assert_any_call(state="live", error="")


class FrameTests(unittest.TestCase):
    def test_valid_frames(self):
        for frame in (jpeg(), jpeg(1920, 1080), jpeg(sof=0xC2), jpeg(end=b"\xff\xff\xd9")):
            self.assertEqual(p.checked_jpeg(frame), frame)

    def test_drops_what_follows_the_image(self):
        self.assertEqual(p.checked_jpeg(jpeg() + jpeg(60000, 60000)), jpeg())

    def test_refused_frames(self):
        frames = {
            "oversized": jpeg(60000, 60000), "no height": jpeg(height=0), "lossless": jpeg(sof=0xC3),
            "not a JPEG": b"\x89PNG", "empty": b"\xff\xd8\xff\xd9", "no end": jpeg(end=b""),
            "second size": jpeg(end=segment(0xC0, struct.pack(">BHHB", 8, 60000, 60000, 3)) + b"\xff\xd9"),
            "nested": jpeg(end=jpeg()), "scans": jpeg(end=segment(0xDA, bytes(10)) * 16 + b"\xff\xd9"),
        }
        for name, frame in frames.items():
            with self.subTest(name), self.assertRaises(ConnectionError):
                p.checked_jpeg(frame)

    def test_truncated_anywhere(self):
        frame = jpeg()
        for size in range(len(frame)):
            with self.subTest(size), self.assertRaises(ConnectionError):
                p.checked_jpeg(frame[:size])


class DeviceTests(unittest.TestCase):
    def test_only_named_camera(self):
        other, target = MagicMock(), MagicMock()
        other.name, target.name = "video1", "video10"
        (other / "name").read_text.return_value = "OBS"
        (target / "name").read_text.return_value = "iPhone Camera\n"
        with patch.object(p.Path, "glob", side_effect=[[other, target], [other]]):
            self.assertEqual(p.loopback_device(), "/dev/video10")
            self.assertIsNone(p.loopback_device())

    def test_failed_usage_open_reaps_ffmpeg(self):
        with patch.object(p.subprocess, "Popen") as process, patch.object(p, "Usage", side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                p.Camera("mock", p.SIZES[720])
            process.return_value.kill.assert_called_once()
            process.return_value.wait.assert_called_once()

    def test_http_errors(self):
        for status, size in [(403, 2), (200, 65537), (200, 3)]:
            with self.subTest(status=status, size=size), patch.object(p, "connect") as connect:
                sock = connect.return_value.__enter__.return_value
                sock.makefile.return_value = io.BytesIO(
                    f"HTTP/1.1 {status} Test\r\nContent-Length: {size}\r\n\r\n{{}}".encode())
                with self.assertRaises(ValueError):
                    p.http(1, b"GET /v1/camera/info")

    def test_camera_values(self):
        for zoom in [0, 7, float("nan"), "1", True]:
            data = dict(zmValue=zoom, zmMin=1, zmMax=6, led_on=0)
            with patch.object(p, "http", return_value=json.dumps(data)), self.assertRaises(ValueError):
                p.camera_info(1)

    def test_front_camera_has_no_light(self):
        data = dict(zmValue=1, zmMin=1, zmMax=6, led_on=-1, active=0)
        with patch.object(p, "http", return_value=json.dumps(data)):
            info = p.camera_info(1)
        self.assertIsNone(info["light"])
        self.assertEqual(info["camera"], 0)

    def test_camera_list(self):
        with patch.object(p, "http", side_effect=[b"Front\nBack", ValueError()]):
            self.assertEqual(p.camera_list(1), ["Front", "Back"])
            self.assertEqual(p.camera_list(1), [])

    def test_switch_camera(self):
        app = p.App()
        app.phone, app.camera_wanted = 1, 0
        with patch.object(p, "http") as http, patch.object(p, "camera_list", return_value=["Front", "Back"]):
            app.switch_camera()
            app.switch_camera()
            app.camera_wanted = 3  # this iPhone has no such camera
            app.switch_camera()
        http.assert_called_once_with(1, b"PUT /v1/camera/active/0")


if __name__ == "__main__":
    unittest.main()
