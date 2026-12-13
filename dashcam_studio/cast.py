"""Direct Cast session and a single-file, receiver-only HTTP endpoint."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import secrets
import socket
from threading import Event, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit


CAST_HTTP_PORT = 8765


class ClipServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, receiver, *, port=CAST_HTTP_PORT):
        ip = socket.gethostbyname(receiver)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((ip, 8009))
            bind = route.getsockname()[0]
        self.receiver = ip
        self.clip = None
        try:
            super().__init__((bind, port), ClipHandler)
        except OSError as error:
            raise OSError(f'Cast-Medienserver kann {bind}:{port} nicht öffnen: {error}') from error
        self.thread = Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def share(self, path):
        key = '/' + secrets.token_urlsafe(24) + '.mp4'
        self.clip = key, path, Event()
        host, port = self.server_address
        return f'http://{host}:{port}{key}'

    def close(self):
        self.clip = None
        self.shutdown()
        self.server_close()


class ClipHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_HEAD(self):
        self.serve(False)

    def do_GET(self):
        self.serve(True)

    def current_clip(self):
        clip = self.server.clip
        if (clip and self.client_address[0] == self.server.receiver
                and urlsplit(self.path).path == clip[0]):
            return clip
        return None

    def cors_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Expose-Headers', 'Accept-Ranges, Content-Range, Content-Length')

    def do_OPTIONS(self):
        if not self.current_clip():
            self.send_error(404)
            return
        self.send_response(204)
        self.cors_headers()
        self.send_header('Access-Control-Allow-Methods', 'GET, HEAD, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Range')
        self.end_headers()

    def serve(self, write_body):
        clip = self.current_clip()
        if not clip:
            self.send_error(404)
            return
        try:
            handle = clip[1].open('rb')
        except OSError:
            self.send_error(404)
            return
        with handle:
            size = handle.seek(0, 2)
            start, end = 0, size - 1
            byte_range = self.headers.get('Range')
            if byte_range:
                match = re.fullmatch(r'bytes=(\d*)-(\d*)', byte_range)
                if match and match[1]:
                    start = int(match[1])
                    end = min(end, int(match[2])) if match[2] else end
                elif match and match[2]:
                    start = max(0, size-int(match[2]))
                else:
                    start = size
                if start > end:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.end_headers()
                    return
            self.send_response(206 if byte_range else 200)
            self.cors_headers()
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(end-start+1))
            if byte_range:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            if write_body:
                clip[2].set()
                handle.seek(start)
                remaining = end-start+1
                try:
                    while remaining and self.server.clip is clip:
                        block = handle.read(min(65536, remaining))
                        if not block:
                            break
                        self.wfile.write(block)
                        remaining -= len(block)
                except OSError:
                    pass


DEFAULT_RECEIVER = 'CC1AD845'


class CastSession:
    def __init__(self, device):
        self.device = device
        device.wait(timeout=8)
        self.server = ClipServer(device.cast_info.host)
        self.media = device.media_controller
        self.loaded = False
        self.url = None
        self.load_result = None

    def owns_receiver(self):
        return getattr(self.device.status, "app_id", None) == DEFAULT_RECEIVER

    def load(self, path, position_ms=0, *, activate=False):
        self.loaded = False
        if activate or not self.owns_receiver():
            self.device.start_app(DEFAULT_RECEIVER, force_launch=activate, timeout=8)
            until = monotonic() + 3
            while not self.owns_receiver() and monotonic() < until:
                sleep(.05)
            if not self.owns_receiver():
                raise RuntimeError('Der Fernseher hat den Start des Google-Cast-Players nicht bestätigt.')
        self.url = self.server.share(path)
        url = self.url
        self.load_result = None

        def acknowledge(ok, reply):
            if self.url == url:
                self.load_result = ok, (reply or {}).get('type')

        self.media.play_media(url, 'video/mp4', title='DashCam Studio',
                              stream_type='BUFFERED', current_time=position_ms/1000,
                              media_info={'contentUrl': url}, callback_function=acknowledge)
        self.loaded = True

    def close(self):
        try:
            if self.loaded and self.owns_receiver():
                self.media.stop()
        finally:
            try:
                self.device.disconnect(timeout=2)
            finally:
                self.server.close()
