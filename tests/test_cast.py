from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import ANY, Mock, patch

from dashcam_studio.cast import CastSession, ClipServer


class CastTests(unittest.TestCase):
    def test_cast_uses_buffered_media_and_closes_session(self):
        device = Mock()
        device.status.app_id = "YouTube"
        device.start_app.side_effect = lambda *_args, **_kw: setattr(device.status, "app_id", "CC1AD845")
        with patch('dashcam_studio.cast.ClipServer') as factory:
            factory.return_value.share.return_value = 'http://local/test.mp4'
            cast = CastSession(device)
            cast.load(Path('test.mp4'), 1500)
            device.start_app.assert_called_once_with("CC1AD845", force_launch=False, timeout=8)
            device.media_controller.play_media.assert_called_once_with(
                'http://local/test.mp4', 'video/mp4', title='DashCam Studio',
                stream_type='BUFFERED', current_time=1.5,
                media_info={'contentUrl': 'http://local/test.mp4'}, callback_function=ANY)
            device.start_app.reset_mock()
            cast.load(Path('other.mp4'), activate=True)
            device.start_app.assert_called_once_with("CC1AD845", force_launch=True, timeout=8)
            cast.close()
            device.media_controller.stop.assert_called_once()
            factory.return_value.close.assert_called_once()

    def test_http_ranges_and_replaced_token(self):
        try:
            server = ClipServer('127.0.0.1', port=0)
        except PermissionError:
            self.skipTest('Loopback sockets are restricted')
        self.addCleanup(server.close)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'clip.mp4'
            path.write_bytes(b'0123456789')
            url = server.share(path)
            with urlopen(Request(url, headers={'Range': 'bytes=2-5'}), timeout=2) as response:
                self.assertEqual(response.status, 206)
                self.assertEqual(response.headers['Content-Range'], 'bytes 2-5/10')
                self.assertEqual(response.read(), b'2345')
                self.assertEqual(response.headers['Access-Control-Allow-Origin'], '*')
            self.assertTrue(server.clip[2].is_set())
            with urlopen(Request(url, method='HEAD'), timeout=2) as response:
                self.assertEqual(response.headers['Content-Length'], '10')
            server.share(path)
            with self.assertRaises(HTTPError) as error:
                urlopen(url, timeout=2)
            self.assertEqual(error.exception.code, 404)
