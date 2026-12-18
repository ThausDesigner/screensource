import logging
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .audio import AudioDevice, WasapiStreamRecorder
from .capture import get_virtual_screen_rect
from .config import find_ffmpeg, get_videos_dir

log = logging.getLogger("screensource.recorder")


@dataclass
class _RecordingSegment:
    video: Path
    mic_wav: Path | None
    sys_wav: Path | None
    ffmpeg_log: Path


class ScreenRecorder:
    """Grava regiao da tela via FFmpeg (ddagrab/DXGI com fallback gdigrab) + audio WASAPI."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._mic_rec: WasapiStreamRecorder | None = None
        self._sys_rec: WasapiStreamRecorder | None = None
        self._temp_dir: Path | None = None
        self._ffmpeg_log: Path | None = None
        self._ffmpeg_log_fh = None
        self._final_output: Path | None = None
        self._ffmpeg_bin: str | None = None
        self._bbox_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._fps: int = 30
        self._mic_device: AudioDevice | None = None
        self._system_device: AudioDevice | None = None
        self._prefer_gdigrab: bool = False
        self._segments: list[_RecordingSegment] = []
        self._current_segment: _RecordingSegment | None = None
        self._segment_idx: int = 0
        self._segment_start_time: float = 0.0
        self._accumulated_elapsed: float = 0.0
        self._paused: bool = False
        self._warnings: list[str] = []
        self.is_recording = False
        self.last_error: str | None = None
        self.last_warning: str | None = None

    @property
    def is_paused(self) -> bool:
        return bool(self.is_recording and self._paused)

    @property
    def elapsed_seconds(self) -> float:
        if not self.is_recording:
            return 0.0
        if self._paused:
            return self._accumulated_elapsed
        return self._accumulated_elapsed + max(0.0, time.monotonic() - self._segment_start_time)

    def is_alive(self) -> bool:
        if not self.is_recording:
            return False
        if self._paused:
            return True
        return self._proc is not None and self._proc.poll() is None

    def get_audio_levels(self) -> tuple[float, float]:
        """Retorna (mic_level, sys_level) normalizados em 0.0..1.0."""
        if not self.is_recording or self._paused:
            return 0.0, 0.0
        mic = self._mic_rec
        sys_rec = self._sys_rec
        mic_level = mic.current_level if mic is not None else 0.0
        sys_level = sys_rec.current_level if sys_rec is not None else 0.0
        return mic_level, sys_level

    def _add_warning(self, message: str) -> None:
        log.warning("%s", message)
        if message not in self._warnings:
            self._warnings.append(message)
            self.last_warning = "; ".join(self._warnings)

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

    @staticmethod
    def _unique_output_path(out_dir: Path, base_name: str) -> Path:
        candidate = out_dir / f"{base_name}.mp4"
        if not candidate.exists():
            return candidate
        idx = 1
        while True:
            candidate = out_dir / f"{base_name}_{idx:02d}.mp4"
            if not candidate.exists():
                return candidate
            idx += 1

    def _cleanup_temp(self) -> None:
        if self._ffmpeg_log_fh:
            try:
                self._ffmpeg_log_fh.close()
            except Exception as e:
                log.debug("Erro ao fechar log do FFmpeg: %s", e)
            self._ffmpeg_log_fh = None
        if self._temp_dir and self._temp_dir.exists():
            try:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
            except Exception as e:
                log.debug("Erro ao remover diretorio temporario %s: %s", self._temp_dir, e)
        self._temp_dir = None

    def _start_segment(self, idx: int) -> None:
        assert self._temp_dir is not None
        assert self._ffmpeg_bin is not None

        x1, y1, width, height = self._bbox_rect
        fps = self._fps
        ffmpeg = self._ffmpeg_bin

        video_path = self._temp_dir / f"video_{idx:03d}.mp4"
        log_path = self._temp_dir / f"ffmpeg_{idx:03d}.log"
        mic_wav = self._temp_dir / f"mic_{idx:03d}.wav" if self._mic_device else None
        sys_wav = self._temp_dir / f"system_{idx:03d}.wav" if self._system_device else None

        self._ffmpeg_log = log_path
        mic_rec = WasapiStreamRecorder(self._mic_device, mic_wav) if (self._mic_device and mic_wav) else None
        sys_rec = WasapiStreamRecorder(self._system_device, sys_wav) if (self._system_device and sys_wav) else None

        proc = None
        err_msg = ""
        if x1 >= 0 and y1 >= 0 and not self._prefer_gdigrab:
            dda_cmd = self._build_ddagrab_cmd(ffmpeg, x1, y1, width, height, fps, video_path)
            log.info("Iniciando segmento %d com ddagrab: %dx%d @ (%d,%d) %dfps", idx, width, height, x1, y1, fps)
            proc, err_msg = self._launch_ffmpeg(dda_cmd, log_path)
            if proc is None:
                self._prefer_gdigrab = True
                log.warning("ddagrab falhou (%s). Tentando fallback gdigrab...", err_msg)

        if proc is None:
            gdi_cmd = self._build_gdigrab_cmd(ffmpeg, x1, y1, width, height, fps, video_path)
            log.info("Iniciando segmento %d com gdigrab: %dx%d @ (%d,%d) %dfps", idx, width, height, x1, y1, fps)
            proc, gdi_err = self._launch_ffmpeg(gdi_cmd, log_path)
            if proc is None:
                self.last_error = gdi_err or err_msg or "Falha ao iniciar FFmpeg"
                log.error("Falha ao iniciar gravacao (segmento %d): %s", idx, self.last_error)
                raise RuntimeError(f"FFmpeg falhou ao gravar: {self.last_error[:180]}")

        self._proc = proc
        self._mic_rec = mic_rec
        self._sys_rec = sys_rec
        self._current_segment = _RecordingSegment(
            video=video_path,
            mic_wav=mic_wav,
            sys_wav=sys_wav,
            ffmpeg_log=log_path,
        )

        if self._mic_rec:
            self._mic_rec.start()
        if self._sys_rec:
            self._sys_rec.start()

        # Verifica rapidamente falhas imediatas de abertura nos dispositivos WASAPI
        if self._mic_rec and not self._mic_rec.wait_ready(timeout=0.35):
            self._add_warning(f"Microfone indisponivel: {self._mic_rec.last_error}")
        if self._sys_rec and not self._sys_rec.wait_ready(timeout=0.35):
            self._add_warning(f"Audio do sistema indisponivel: {self._sys_rec.last_error}")

    def _stop_current_segment(self, record_warnings: bool = True) -> None:
        # Para gravacao de video de forma limpa enviando 'q' para o FFmpeg
        if self._proc:
            try:
                if self._proc.poll() is None and self._proc.stdin:
                    self._proc.stdin.write(b"q\n")
                    self._proc.stdin.flush()
                self._proc.wait(timeout=8)
            except Exception as e:
                log.debug("Encerramento gracioso do FFmpeg falhou (%s); forcando termino.", e)
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
            self._proc = None

        if self._ffmpeg_log_fh:
            try:
                self._ffmpeg_log_fh.close()
            except Exception as e:
                log.debug("Erro ao fechar handle de log FFmpeg: %s", e)
            self._ffmpeg_log_fh = None

        mic_rec = self._mic_rec
        sys_rec = self._sys_rec
        self._mic_rec = None
        self._sys_rec = None

        if mic_rec:
            mic_rec.stop()
            if record_warnings and mic_rec.last_error:
                self._add_warning(f"Microfone falhou durante a gravacao: {mic_rec.last_error}")
        if sys_rec:
            sys_rec.stop()
            if record_warnings and sys_rec.last_error:
                self._add_warning(f"Audio do sistema falhou durante a gravacao: {sys_rec.last_error}")

        if self._current_segment is not None:
            self._segments.append(self._current_segment)
            self._current_segment = None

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
        self.last_warning = None
        self._warnings = []
        self._segments = []
        self._current_segment = None
        self._segment_idx = 0
        self._accumulated_elapsed = 0.0
        self._paused = False
        self._prefer_gdigrab = False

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
        self._final_output = self._unique_output_path(out_dir, f"ScreenSource_{ts}")
        self._temp_dir = Path(tempfile.mkdtemp(prefix="screensource_"))
        self._ffmpeg_bin = ffmpeg
        self._bbox_rect = (x1, y1, width, height)
        self._fps = fps
        self._mic_device = mic_device
        self._system_device = system_device

        try:
            self._start_segment(0)
        except Exception:
            self._cleanup_temp()
            raise

        self._segment_start_time = time.monotonic()
        self.is_recording = True

    def pause(self) -> None:
        """Pausa a gravacao encerrando o segmento atual e mantendo a sessao aberta."""
        if not self.is_recording or self._paused:
            return
        self._accumulated_elapsed += max(0.0, time.monotonic() - self._segment_start_time)
        self._paused = True
        self._stop_current_segment(record_warnings=True)
        log.info("Gravacao pausada apos %d segmento(s) (%.1fs).", len(self._segments), self._accumulated_elapsed)

    def resume(self) -> None:
        """Retoma a gravacao pausada iniciando um novo segmento no mesmo diretorio temporario."""
        if not self.is_recording or not self._paused:
            return
        self._segment_idx += 1
        self._start_segment(self._segment_idx)
        self._segment_start_time = time.monotonic()
        self._paused = False
        log.info("Gravacao retomada no segmento %d.", self._segment_idx)

    def cancel(self) -> None:
        """Cancela e descarta a gravacao atual sem salvar MP4."""
        if not self.is_recording and self._temp_dir is None:
            return
        was_paused = self._paused
        self.is_recording = False
        self._paused = False
        if not was_paused:
            self._stop_current_segment(record_warnings=False)
        self._segments = []
        self._current_segment = None
        self._final_output = None
        self._accumulated_elapsed = 0.0
        self._cleanup_temp()
        log.info("Gravacao cancelada e arquivos temporarios descartados.")

    def stop(self) -> Path | None:
        if not self.is_recording:
            return None

        if not self._paused:
            self._accumulated_elapsed += max(0.0, time.monotonic() - self._segment_start_time)
            self._stop_current_segment(record_warnings=True)

        self.is_recording = False
        self._paused = False

        valid_segments = [s for s in self._segments if s.video.exists() and s.video.stat().st_size > 0]
        ffmpeg = self._ffmpeg_bin or find_ffmpeg()
        final = self._final_output

        if not valid_segments or not final:
            last_log = self._segments[-1].ffmpeg_log if self._segments else self._ffmpeg_log
            self.last_error = self._read_tail_log(last_log) or "Nenhum dado de video gravado"
            log.error("Gravacao terminou sem arquivo valido: %s", self.last_error)
            self._cleanup_temp()
            return None

        final.parent.mkdir(parents=True, exist_ok=True)

        seg_audio_pairs: list[tuple[_RecordingSegment, list[Path]]] = []
        for seg in valid_segments:
            audios: list[Path] = []
            if seg.mic_wav and seg.mic_wav.exists() and seg.mic_wav.stat().st_size > 100:
                audios.append(seg.mic_wav)
            if seg.sys_wav and seg.sys_wav.exists() and seg.sys_wav.stat().st_size > 100:
                audios.append(seg.sys_wav)
            seg_audio_pairs.append((seg, audios))

        any_audio = any(audios for _, audios in seg_audio_pairs)

        if len(valid_segments) == 1:
            seg, audios = seg_audio_pairs[0]
            if not audios:
                shutil.move(str(seg.video), str(final))
            elif not ffmpeg:
                self._add_warning("FFmpeg indisponivel para mixar audio; video salvo sem audio.")
                shutil.move(str(seg.video), str(final))
            else:
                self._mux_video_audio(ffmpeg, seg.video, audios, final)
        else:
            self._finalize_multi_segment(ffmpeg, seg_audio_pairs, any_audio, final)

        self._cleanup_temp()
        return final if (final and final.exists()) else None

    def _finalize_multi_segment(
        self,
        ffmpeg: str | None,
        seg_audio_pairs: list[tuple[_RecordingSegment, list[Path]]],
        any_audio: bool,
        final: Path,
    ) -> None:
        video_files = [seg.video for seg, _ in seg_audio_pairs]
        if not ffmpeg:
            self._add_warning("FFmpeg indisponivel para concatenar segmentos; salvo apenas o primeiro trecho.")
            shutil.move(str(video_files[0]), str(final))
            return

        if not any_audio:
            ok = self._concat_mp4_segments(ffmpeg, video_files, final)
            if not ok:
                self._add_warning("Falha ao concatenar segmentos de video; salvo apenas o primeiro trecho.")
                shutil.move(str(video_files[0]), str(final))
            return

        # Muxa cada segmento com seu respectivo audio (ou silencio sintetico de mesma taxa)
        # para garantir sincronismo exato de A/V entre pausas e retomadas.
        assert self._temp_dir is not None
        muxed_files: list[Path] = []
        mux_failed = False
        for idx, (seg, audios) in enumerate(seg_audio_pairs):
            muxed_path = self._temp_dir / f"muxed_{idx:03d}.mp4"
            if audios:
                ok = self._mux_segment_uniform(ffmpeg, seg.video, audios, muxed_path)
            else:
                ok = self._mux_segment_silent_audio(ffmpeg, seg.video, muxed_path)
            if not ok:
                mux_failed = True
                break
            muxed_files.append(muxed_path)

        if not mux_failed and self._concat_mp4_segments(ffmpeg, muxed_files, final):
            return

        # Fallback: concatena apenas os segmentos de video sem audio
        self._add_warning("Falha ao mixar audio entre segmentos; video salvo sem audio.")
        if not self._concat_mp4_segments(ffmpeg, video_files, final):
            shutil.move(str(video_files[0]), str(final))

    @staticmethod
    def _run_ffmpeg_quiet(cmd: list[str]) -> subprocess.CompletedProcess:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            startupinfo=startupinfo,
        )

    def _concat_mp4_segments(self, ffmpeg: str, segment_paths: list[Path], out_path: Path) -> bool:
        assert self._temp_dir is not None
        list_file = self._temp_dir / f"concat_{out_path.stem}.txt"
        lines = []
        for p in segment_paths:
            escaped = p.resolve().as_posix().replace("'", "'\\''")
            lines.append(f"file '{escaped}'")
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        cmd = [
            ffmpeg,
            "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",
            "-movflags", "+faststart",
            str(out_path),
        ]
        res = self._run_ffmpeg_quiet(cmd)
        if res.returncode != 0 or not out_path.exists():
            err_tail = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
            log.warning("Concat FFmpeg falhou (rc=%s): %s", res.returncode, err_tail)
            return False
        return True

    def _mux_segment_uniform(self, ffmpeg: str, video_path: Path, audio_paths: list[Path], out_path: Path) -> bool:
        cmd = [ffmpeg, "-y", "-i", str(video_path)]
        for ap in audio_paths:
            cmd.extend(["-i", str(ap)])

        if len(audio_paths) == 1:
            cmd.extend([
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac",
                "-ar", "48000",
                "-ac", "2",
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
                "-ar", "48000",
                "-ac", "2",
                "-b:a", "192k",
                "-shortest",
                str(out_path),
            ])

        res = self._run_ffmpeg_quiet(cmd)
        if res.returncode != 0 or not out_path.exists():
            err_tail = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
            log.warning("Mux de segmento falhou (rc=%s): %s", res.returncode, err_tail)
            return False
        return True

    def _mux_segment_silent_audio(self, ffmpeg: str, video_path: Path, out_path: Path) -> bool:
        cmd = [
            ffmpeg,
            "-y",
            "-i", str(video_path),
            "-f", "lavfi",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac",
            "-ar", "48000",
            "-ac", "2",
            "-b:a", "192k",
            "-shortest",
            str(out_path),
        ]
        res = self._run_ffmpeg_quiet(cmd)
        if res.returncode != 0 or not out_path.exists():
            err_tail = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
            log.warning("Mux de segmento silencioso falhou (rc=%s): %s", res.returncode, err_tail)
            return False
        return True

    def _mux_video_audio(self, ffmpeg: str, video_path: Path, audio_paths: list[Path], out_path: Path) -> None:
        cmd = [ffmpeg, "-y", "-i", str(video_path)]
        for ap in audio_paths:
            cmd.extend(["-i", str(ap)])

        if len(audio_paths) == 1:
            cmd.extend([
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac",
                "-ar", "48000",
                "-ac", "2",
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
                "-ar", "48000",
                "-ac", "2",
                "-b:a", "192k",
                "-movflags", "+faststart",
                "-shortest",
                str(out_path),
            ])

        res = self._run_ffmpeg_quiet(cmd)
        if res.returncode != 0 or not out_path.exists():
            err_tail = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
            log.warning("Mux FFmpeg falhou (rc=%s): %s", res.returncode, err_tail)
            self._add_warning("Falha ao mixar audio; video salvo sem audio.")
            # Fallback: preserva o video mesmo se o mux falhar
            shutil.move(str(video_path), str(out_path))
