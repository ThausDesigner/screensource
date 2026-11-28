import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .audio import AudioDevice, WasapiStreamRecorder
from .config import find_ffmpeg, get_videos_dir


class ScreenRecorder:
    """Grava regiao da tela via FFmpeg (gdigrab) + audio WASAPI (mic e/ou sistema)."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._mic_rec: WasapiStreamRecorder | None = None
        self._sys_rec: WasapiStreamRecorder | None = None
        self._temp_dir: Path | None = None
        self._raw_video: Path | None = None
        self._mic_wav: Path | None = None
        self._sys_wav: Path | None = None
        self._final_output: Path | None = None
        self._start_time: float = 0.0
        self.is_recording = False

    @property
    def elapsed_seconds(self) -> float:
        if not self.is_recording:
            return 0.0
        return max(0.0, time.monotonic() - self._start_time)

    def start(
        self,
        bbox: tuple[int, int, int, int],
        fps: int = 30,
        mic_device: AudioDevice | None = None,
        system_device: AudioDevice | None = None,
        cfg: dict | None = None,
    ) -> None:
        if self.is_recording:
            return

        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("FFmpeg nao encontrado. Instale via winget install Gyan.FFmpeg.")

        out_dir = get_videos_dir(cfg)
        x1, y1, x2, y2 = bbox
        width = max(16, x2 - x1)
        height = max(16, y2 - y1)
        # libx264 exige dimensoes pares
        width -= width % 2
        height -= height % 2

        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self._final_output = out_dir / f"ScreenSource_{ts}.mp4"
        self._temp_dir = Path(tempfile.mkdtemp(prefix="screensource_"))
        self._raw_video = self._temp_dir / "video.mp4"

        cmd = [
            ffmpeg,
            "-y",
            "-f", "gdigrab",
            "-framerate", str(fps),
            "-offset_x", str(x1),
            "-offset_y", str(y1),
            "-video_size", f"{width}x{height}",
            "-draw_mouse", "1",
            "-i", "desktop",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            str(self._raw_video),
        ]

        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        self._mic_rec = None
        self._sys_rec = None
        self._mic_wav = None
        self._sys_wav = None

        if mic_device:
            self._mic_wav = self._temp_dir / "mic.wav"
            self._mic_rec = WasapiStreamRecorder(mic_device, self._mic_wav)
        if system_device:
            self._sys_wav = self._temp_dir / "system.wav"
            self._sys_rec = WasapiStreamRecorder(system_device, self._sys_wav)

        # Inicia video e audios praticamente no mesmo instante
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            startupinfo=startupinfo,
        )
        if self._mic_rec:
            self._mic_rec.start()
        if self._sys_rec:
            self._sys_rec.start()

        self._start_time = time.monotonic()
        self.is_recording = True

    def stop(self) -> Path | None:
        if not self.is_recording:
            return None
        self.is_recording = False

        # Para gravacao de video de forma limpa enviando 'q' para o FFmpeg
        if self._proc:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write(b"q\n")
                    self._proc.stdin.flush()
                self._proc.wait(timeout=8)
            except Exception:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
                except Exception:
                    self._proc.kill()
            self._proc = None

        if self._mic_rec:
            self._mic_rec.stop()
        if self._sys_rec:
            self._sys_rec.stop()

        audio_inputs: list[Path] = []
        if self._mic_wav and self._mic_wav.exists() and self._mic_wav.stat().st_size > 100:
            audio_inputs.append(self._mic_wav)
        if self._sys_wav and self._sys_wav.exists() and self._sys_wav.stat().st_size > 100:
            audio_inputs.append(self._sys_wav)

        ffmpeg = find_ffmpeg()
        final = self._final_output
        raw_video = self._raw_video

        if raw_video and raw_video.exists() and final:
            if not audio_inputs or not ffmpeg:
                raw_video.replace(final)
            else:
                self._mux_video_audio(ffmpeg, raw_video, audio_inputs, final)

        # Limpa temporarios
        if self._temp_dir and self._temp_dir.exists():
            for f in self._temp_dir.glob("*"):
                f.unlink(missing_ok=True)
            try:
                self._temp_dir.rmdir()
            except Exception:
                pass

        return final if (final and final.exists()) else None

    def _mux_video_audio(self, ffmpeg: str, video_path: Path, audio_paths: list[Path], out_path: Path) -> None:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        cmd = [ffmpeg, "-y", "-i", str(video_path)]
        for ap in audio_paths:
            cmd.extend(["-i", str(ap)])

        if len(audio_paths) == 1:
            cmd.extend([
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                "-shortest",
                str(out_path),
            ])
        else:
            cmd.extend([
                "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=longest:dropout_transition=0[aout]",
                "-map", "0:v:0",
                "-map", "[aout]",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                "-shortest",
                str(out_path),
            ])

        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=startupinfo)
        if res.returncode != 0 or not out_path.exists():
            # Fallback: preserva o video mesmo se o mux falhar
            video_path.replace(out_path)
