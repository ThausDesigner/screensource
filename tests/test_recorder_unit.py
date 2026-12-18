import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.recorder import ScreenRecorder, _RecordingSegment


class TestRecorderUnit(unittest.TestCase):
    def test_build_ddagrab_cmd_syntax(self):
        rec = ScreenRecorder()
        out = Path("C:/tmp/out.mp4")
        cmd = rec._build_ddagrab_cmd("ffmpeg", 10, 20, 640, 360, 30, out)
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-filter_complex", cmd)
        flt = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("ddagrab=", flt)
        self.assertIn("framerate=30", flt)
        self.assertIn("offset_x=10", flt)
        self.assertIn("offset_y=20", flt)
        self.assertIn("video_size=640x360", flt)
        self.assertEqual(cmd[-1], str(out))

    def test_build_gdigrab_cmd_syntax(self):
        rec = ScreenRecorder()
        out = Path("C:/tmp/out.mp4")
        cmd = rec._build_gdigrab_cmd("ffmpeg", 0, 0, 1920, 1080, 60, out)
        self.assertIn("gdigrab", cmd)
        self.assertIn("60", cmd)
        self.assertIn("1920x1080", cmd)
        self.assertIn("desktop", cmd)
        self.assertEqual(cmd[-1], str(out))

    def test_mux_fallback_preserves_video_and_sets_warning(self):
        with tempfile.TemporaryDirectory(prefix="ss_rec_mux_") as td:
            tdp = Path(td)
            raw_video = tdp / "raw.mp4"
            raw_video.write_bytes(b"fake-mp4-video-data")
            wav = tdp / "mic.wav"
            wav.write_bytes(b"fake-wav-data" * 20)
            final_out = tdp / "out" / "final.mp4"
            final_out.parent.mkdir(parents=True, exist_ok=True)

            rec = ScreenRecorder()
            failed_proc = subprocess.CompletedProcess(args=["ffmpeg"], returncode=1, stdout=b"", stderr=b"mock mux error")
            with mock.patch.object(rec, "_run_ffmpeg_quiet", return_value=failed_proc):
                rec._mux_video_audio("ffmpeg", raw_video, [wav], final_out)

            self.assertTrue(final_out.exists())
            self.assertEqual(final_out.read_bytes(), b"fake-mp4-video-data")
            self.assertIsNotNone(rec.last_warning)

    def test_stop_creates_missing_parent_dir_before_save(self):
        with tempfile.TemporaryDirectory(prefix="ss_rec_stop_") as td:
            tdp = Path(td)
            raw_video = tdp / "seg_000_video.mp4"
            raw_video.write_bytes(b"fake-mp4-video-data")
            final_out = tdp / "nested_missing" / "final.mp4"

            rec = ScreenRecorder()
            rec.is_recording = True
            rec._temp_dir = tdp / "temp_unused"
            rec._temp_dir.mkdir()
            rec._final_output = final_out
            rec._segments = [_RecordingSegment(video=raw_video, mic_wav=None, sys_wav=None, ffmpeg_log=tdp / "ff.log")]

            with mock.patch("src.recorder.find_ffmpeg", return_value=None):
                result = rec.stop()

            self.assertEqual(result, final_out)
            self.assertTrue(final_out.parent.is_dir())
            self.assertTrue(final_out.exists())
            self.assertEqual(final_out.read_bytes(), b"fake-mp4-video-data")

    def test_idle_audio_levels_and_cancel_noop(self):
        rec = ScreenRecorder()
        self.assertFalse(rec.is_recording)
        self.assertFalse(rec.is_paused)
        self.assertEqual(rec.get_audio_levels(), (0.0, 0.0))
        # Cancel when idle should be a safe no-op
        rec.cancel()
        self.assertFalse(rec.is_recording)


if __name__ == "__main__":
    unittest.main()
