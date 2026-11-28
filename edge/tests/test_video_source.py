"""The bridge serves raw H.264 at GET /v1/video. This serves the same kind of stream from ffmpeg
and checks the edge can decode it. Skipped where ffmpeg or PyAV isn't installed."""

import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from edge.video_source import is_aircraft_feed, open_source

pytest.importorskip("av")
pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


class FakeVideo(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/h264")
        self.end_headers()
        ffmpeg = subprocess.Popen(
            ["ffmpeg", "-loglevel", "quiet", "-re", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
             "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "30", "-f", "h264", "-"],
            stdout=subprocess.PIPE,
        )
        try:
            while chunk := ffmpeg.stdout.read(4096):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            ffmpeg.kill()


def test_decodes_the_bridge_http_stream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeVideo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    source = open_source(f"http://127.0.0.1:{server.server_port}/v1/video")
    try:
        frames, shape, started = 0, None, time.monotonic()
        while time.monotonic() - started < 2:
            ok, frame = source.read()
            if ok:
                frames += 1
                shape = frame.shape
        assert shape == (360, 640, 3)
        assert frames >= 40  # about 30 fps
    finally:
        source.release()
        server.shutdown()


def test_a_wrong_address_gives_a_clear_error():
    with pytest.raises(OSError, match="No video from"):
        open_source("http://127.0.0.1:9/v1/video")


def test_only_drone_feeds_count_as_aircraft_video():
    assert is_aircraft_feed("http://192.168.1.42:8765/v1/video")
    assert is_aircraft_feed("rtsp://127.0.0.1:8554/drone")
    assert not is_aircraft_feed(0)
