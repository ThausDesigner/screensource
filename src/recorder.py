import logging
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .audio import AudioDevice, WasapiStreamRecorder
from .capture import get_virtual_screen_rect
from .config import find_ffmpeg, get_videos_dir

log = logging.getLogger("screensource.recorder")


class ScreenRecorder:
    """Grava regiao da tela via FFmpeg (ddagrab/DXGI com fallback gdigrab) + audio WASAPI."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._mic_rec: WasapiStreamRecorder | None = None
        self._sys_rec: WasapiStreamRecorder | None = None
        self._temp_dir: Path | None = None
        self._raw_video: Path | None = None
        self._ffmpeg_log: Path | None = None
        self._ffmpeg_log_fh = None
        self._mic_wav: Path | None = None
        self._sys_wav: Path | None = None
        self._final_output: Path | None = None
        self._start_time: float = 0.0
        self.is_recording = False
        self.last_error: str | None = None

    @property
    def elapsed_seconds(self) -> float:
        if not self.is_recording:
            return 0.0
        return max(0.0, time.monotonic() - self._start_time)

    def is_alive(self) -> bool:
        return bool(self.is_recording and self._proc is not None and self._proc.poll() is None)

    def _build_ddagrab_cmd(
        self,
        ffmpeg: str,
        x: int,
        y: int,
        width: int,
        height: int,
        fps: int,
        out_path: Path,
    ) -> list[str]:
        dda_filter = (
            f"ddagrab=output_idx=0:framerate={fps}:offset_x={x}:offset_y={y}:"
            f"video_size={width}x{height}:draw_mouse=1,hwdownload,format=bgra"
        )
        return [
            ffmpeg,
            "-y",
            "-filter_complex", dda_filter,
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out_path),
        ]

    def _build_gdigrab_cmd(
        self,
        ffmpeg: str,
        x: int,
        y: int,
        width: int,
        height: int,
        fps: int,
        out_path: Path,
    ) -> list[str]:
        return [
            ffmpeg,
            "-y",
            "-f", "gdigrab",
            "-framerate", str(fps),
            "-offset_x", str(x),
            "-offset_y", str(y),
            "-video_size", f"{width}x{height}",
            "-draw_mouse", "1",
            "-i", "desktop",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out_path),
        ]

    def _launch_ffmpeg(self, cmd: list[str], log_path: Path) -> tuple[subprocess.Popen | None, str]:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        fh = open(log_path, "wb")
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=fh,
                startupinfo=startupinfo,
            )
        except Exception as e:
            fh.close()
            return None, str(e)

        # Aguarda brevemente para detectar falha imediata na inicializacao
        deadline = time.monotonic() + 0.65
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                fh.close()
                err_txt = self._read_tail_log(log_path)
                return None, err_txt or f"FFmpeg encerrou com codigo {proc.returncode}"
            time.sleep(0.05)

        self._ffmpeg_log_fh = fh
        return proc, ""

    @staticmethod
    def _read_tail_log(log_path: Path | None) -> str:
        if not log_path or not log_path.exists():
            return ""
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            interesting = [ln.strip() for ln in lines if ln.strip()]
            return " | ".join(interesting[-4:]) if interesting else ""
        except Exception:
            return ""

    def _cleanup_temp(self) -> None:
        if self._ffmpeg_log_fh:
            try:
                self._ffmpeg_log_fh.close()
            except Exception:
                pass
            self._ffmpeg_log_fh = None
        if self._temp_dir and self._temp_dir.exists():
            for f in self._temp_dir.glob("*"):
                f.unlink(missing_ok=True)
            try:
                self._temp_dir.rmdir()
            except Exception:
                pass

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

        self.last_error = None
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("FFmpeg nao encontrado. Instale via winget install Gyan.FFmpeg.")

        out_dir = get_videos_dir(cfg)
        v_left, v_top, v_w, v_h = get_virtual_screen_rect()
        v_right = v_left + v_w
        v_bottom = v_top + v_h

        x1, y1, x2, y2 = bbox
        x1 = max(v_left, min(x1, v_right - 16))
        y1 = max(v_top, min(y1, v_bottom - 16))
        x2 = max(x1 + 16, min(x2, v_right))
        y2 = max(y1 + 16, min(y2, v_bottom))

        width = max(16, x2 - x1)
        height = max(16, y2 - y1)
        # libx264 exige dimensoes pares
        width -= width % 2
        height -= height % 2

        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self._final_output = out_dir / f"ScreenSource_{ts}.mp4"
        self._temp_dir = Path(tempfile.mkdtemp(prefix="screensource_"))
        self._raw_video = self._temp_dir / "video.mp4"
        self._ffmpeg_log = self._temp_dir / "ffmpeg.log"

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

        # Tenta ddagrab (DXGI Desktop Duplication - sem flickering no cursor) primeiro
        proc = None
        err_msg = ""
        if x1 >= 0 and y1 >= 0:
            dda_cmd = self._build_ddagrab_cmd(ffmpeg, x1, y1, width, height, fps, self._raw_video)
            log.info("Iniciando gravacao com ddagrab: %dx%d @ (%d,%d) %dfps", width, height, x1, y1, fps)
            proc, err_msg = self._launch_ffmpeg(dda_cmd, self._ffmpeg_log)
            if proc is None:
                log.warning("ddagrab falhou (%s). Tentando fallback gdigrab...", err_msg)

        if proc is None:
            gdi_cmd = self._build_gdigrab_cmd(ffmpeg, x1, y1, width, height, fps, self._raw_video)
            log.info("Iniciando gravacao com gdigrab: %dx%d @ (%d,%d) %dfps", width, height, x1, y1, fps)
            proc, gdi_err = self._launch_ffmpeg(gdi_cmd, self._ffmpeg_log)
            if proc is None:
                self._cleanup_temp()
                self.last_error = gdi_err or err_msg or "Falha ao iniciar FFmpeg"
                log.error("Falha ao iniciar gravacao: %s", self.last_error)
                raise RuntimeError(f"FFmpeg falhou ao gravar: {self.last_error[:180]}")

        self._proc = proc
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
                if self._proc.poll() is None and self._proc.stdin:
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

        if self._ffmpeg_log_fh:
            try:
                self._ffmpeg_log_fh.close()
            except Exception:
                pass
            self._ffmpeg_log_fh = None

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

        if raw_video and raw_video.exists() and raw_video.stat().st_size > 0 and final:
            if not audio_inputs or not ffmpeg:
                shutil.move(str(raw_video), str(final))
            else:
                self._mux_video_audio(ffmpeg, raw_video, audio_inputs, final)
        else:
            self.last_error = self._read_tail_log(self._ffmpeg_log) or "Nenhum dado de video gravado"
            log.error("Gravacao terminou sem arquivo valido: %s", self.last_error)

        self._cleanup_temp()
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
                "-movflags", "+faststart",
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
                "-movflags", "+faststart",
                "-shortest",
                str(out_path),
            ])

        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=startupinfo)
        if res.returncode != 0 or not out_path.exists():
            # Fallback: preserva o video mesmo se o mux falhar
            shutil.move(str(video_path), str(out_path))
