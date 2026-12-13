import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from dashcam_studio.core import Project, fingerprint, probe


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / 'test.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=320x180:rate=25', '-t', '2', '-c:v', 'libx264', str(self.source)], check=True)
        self.hash = fingerprint(self.source)
        self.project = Project.create(self.root / 'project')

    def tearDown(self):
        self.tmp.cleanup()

    def test_managed_roundtrip_cache_export(self):
        item = self.project.import_media(self.source)
        self.assertEqual(fingerprint(self.project.path(item)), self.hash)
        self.assertEqual(len(self.project.thumbnails(item)), 12)
        self.assertTrue(Path(self.project.proxy(item)).is_file())
        item.update(in_ms=400, out_ms=1400)
        self.project.save()
        reopened = Project.open(self.project.root)
        self.assertEqual(reopened.data['media'][0]['in_ms'], 400)
        output = self.root / 'cut.mp4'
        self.project.export(item, output)
        self.assertAlmostEqual(probe(output)['duration_ms'], 1000, delta=100)
        with self.assertRaises(ValueError):
            self.project.export(item, output)
        with self.assertRaises(ValueError):
            self.project.export(item, self.source)
        self.assertEqual(fingerprint(self.source), self.hash)

    def test_offline_relink(self):
        item = self.project.import_media(self.source, managed=False)
        moved = self.source.rename(self.root / 'moved.mp4')
        self.assertFalse(self.project.path(item).exists())
        wrong = self.root / 'wrong.mp4'
        wrong.write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            self.project.relink(item, wrong)
        self.project.relink(item, moved)
        self.assertEqual(self.project.path(item), moved)

    def test_invalid_range_and_invalidation(self):
        item = self.project.import_media(self.source, managed=False)
        old = self.project.cache_dir(item)
        item.update(in_ms=1500, out_ms=500)
        with self.assertRaises(ValueError):
            self.project.export(item, self.root / 'bad.mp4')
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                        'color=c=red:size=320x180:rate=25', '-t', '1', '-c:v', 'libx264', str(self.source)], check=True)
        self.project.refresh(item)
        self.assertNotEqual(old, self.project.cache_dir(item))
        self.assertEqual(item['in_ms'], 0)
        self.assertEqual(item['out_ms'], 1000)

    def test_path_traversal(self):
        item = self.project.import_media(self.source)
        item['path'] = '../test.mp4'
        with self.assertRaises(ValueError):
            self.project.path(item)


    def test_zoomed_exports_fill_original_frame(self):
        item = self.project.import_media(self.source)
        frame = self.root / 'view.png'
        clip = self.root / 'view.mp4'
        crop = (.25, .25, .5, .5)
        self.project.save_frame(item, frame, 400, crop)
        item.update(in_ms=400, out_ms=1400)
        self.project.export(item, clip, crop)
        for output in (frame, clip):
            dimensions = subprocess.check_output([
                'ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream=width,height', '-of', 'csv=p=0',
                str(output)], text=True)
            self.assertEqual(dimensions.strip(), '320,180')
        self.assertAlmostEqual(probe(clip)['duration_ms'], 1000, delta=80)
        self.assertEqual(fingerprint(self.source), self.hash)


    def test_audio_export_multiple_mutes_with_nonzero_in(self):
        source = self.root / 'sound.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(self.source), '-f', 'lavfi',
                        '-i', 'sine=frequency=440:sample_rate=48000', '-shortest',
                        '-c:v', 'copy', '-c:a', 'aac', str(source)], check=True)
        item = self.project.import_media(source)
        item.update(in_ms=300, out_ms=1700)
        silent = self.root / 'silent.mp4'
        self.project.export(item, silent, include_audio=False)
        self.assertFalse(any(s['codec_type'] == 'audio' for s in probe(silent)['streams']))
        edited = self.root / 'muted.mp4'
        progress = []
        self.project.export(item, edited, muted=[(500, 800), (1100, 1400)],
                            progress=lambda stage, percent: progress.append((stage, percent)))
        values = [percent for _, percent in progress]
        self.assertEqual(values[0], -1)
        self.assertIn(0, values)
        self.assertEqual(values[-2:], [99, 100])
        self.assertEqual(values, sorted(values))
        from array import array
        pcm = array('h', subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(edited),
                                                   '-map', '0:a:0', '-f', 's16le', 'pipe:1']))
        def peak(seconds):
            index = round(seconds * 48000)
            return max(map(abs, pcm[index:index+480]))
        for seconds in (.33, .94):
            self.assertLess(peak(seconds), 50)
        for seconds in (.10, .64, 1.23):
            self.assertGreater(peak(seconds), 500)
        paths, duration = self.project.export_thumbnails(edited)
        self.assertEqual(len(paths), 12)
        self.assertAlmostEqual(duration, 1400, delta=80)


if __name__ == '__main__':
    unittest.main()
