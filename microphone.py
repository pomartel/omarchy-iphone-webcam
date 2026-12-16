"""DroidCam v2 wideband Speex to a temporary PipeWire source."""

import ctypes as c
import os
import subprocess
import sys
import threading
from contextlib import contextmanager


class Bits(c.Structure):
    # SpeexBits from speex_bits.h
    _fields_ = [("chars", c.c_void_p), ("fields", c.c_int * 7), ("reserved", c.c_void_p)]


@contextmanager
def decoder():
    lib = c.CDLL("libspeex.so.1")
    lib.speex_lib_get_mode.restype = c.c_void_p
    lib.speex_decoder_init.restype = c.c_void_p
    state = c.c_void_p(lib.speex_decoder_init(c.c_void_p(lib.speex_lib_get_mode(1))))
    if not state:
        raise OSError("cannot initialize Speex")
    bits = Bits()
    lib.speex_bits_init(c.byref(bits))
    pcm = (c.c_int16 * 320)()

    def decode(packet):
        lib.speex_bits_read_from(c.byref(bits), packet, len(packet))
        if lib.speex_decode_int(state, c.byref(bits), pcm) != 0:
            raise ValueError("invalid Speex frame")
        return bytes(pcm)

    try:
        yield decode
    finally:
        lib.speex_bits_destroy(c.byref(bits))
        lib.speex_decoder_destroy(state)


SOURCE = ["pw-cat", "-p", "--raw", "--target", "0", "--rate", "16000", "--channels", "1",
          "--format", "s16", "-P",
          '{"media.class":"Audio/Source","node.name":"iphone_microphone",'
          '"node.description":"iPhone Microphone","priority.session":1,'
          '"node.virtual":true,"node.always-process":true}', "-"]


class Microphone:
    def __init__(self, connect, receive, emit):
        self.connect, self.receive, self.emit = connect, receive, emit
        self.lock = threading.Lock()
        self.token = None
        self.process = None
        self.socket = None

    def stop(self):
        with self.lock:
            if self.token is None:
                return
            self.token = None
            if self.process:
                self.process.kill()
                self.process.wait()
                self.process.stdin.close()
            if self.socket:
                try:
                    self.socket.shutdown(2)
                except OSError:
                    pass
            self.process = self.socket = None
            self.emit(mic="off")

    def start(self, current_phone):
        with self.lock:
            phone = current_phone()
            if phone is None or self.token is not None:
                return
            self.token = object()
            self.emit(mic="starting")
            threading.Thread(target=self.run, args=(phone, self.token), daemon=True).start()

    def run(self, phone, token):
        try:
            with self.connect(phone) as sock, decoder() as decode:
                with self.lock:
                    if token is not self.token:
                        return
                    self.socket = sock
                    sock.sendall(b"CMD /v2/audio")
                if self.receive(sock, 6) != b"-@v02\x02":
                    raise ValueError("unsupported DroidCam audio")
                first = decode(self.receive(sock, 70))
                with self.lock:
                    if token is not self.token:
                        return
                    proc = self.process = subprocess.Popen(SOURCE, stdin=subprocess.PIPE, bufsize=0)
                    os.set_blocking(proc.stdin.fileno(), False)
                    proc.stdin.write(first)
                    self.emit(mic="on")
                while token is self.token:
                    # Nonblocking writes drop frames when the consumer falls behind.
                    proc.stdin.write(decode(self.receive(sock, 70)))
        except (OSError, ValueError) as error:
            if token is self.token:
                print(f"phonecam: audio failed: {error}", file=sys.stderr)
        finally:
            with self.lock:
                if token is self.token:
                    if self.process:
                        self.process.kill()
                        self.process.wait()
                        self.process.stdin.close()
                    self.process = self.socket = self.token = None
                    self.emit(mic="error")
