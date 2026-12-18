import logging
import math
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pyaudiowpatch as pyaudio

log = logging.getLogger("screensource.audio")

# PortAudio (Pa_Initialize/Pa_OpenStream/Pa_Terminate) nao e thread-safe.
# Compartilhamos uma unica instancia ref-counted protegida por lock global.
_PA_LOCK = threading.Lock()
_PA_INSTANCE: pyaudio.PyAudio | None = None
_PA_REFCOUNT = 0


def _acquire_pa() -> pyaudio.PyAudio:
    global _PA_INSTANCE, _PA_REFCOUNT
    with _PA_LOCK:
        if _PA_INSTANCE is None:
            _PA_INSTANCE = pyaudio.PyAudio()
        _PA_REFCOUNT += 1
        return _PA_INSTANCE


def _release_pa() -> None:
    global _PA_INSTANCE, _PA_REFCOUNT
    with _PA_LOCK:
        _PA_REFCOUNT = max(0, _PA_REFCOUNT - 1)
        if _PA_REFCOUNT == 0 and _PA_INSTANCE is not None:
            try:
                _PA_INSTANCE.terminate()
            except Exception as e:
                log.debug("Erro ao encerrar instancia PortAudio: %s", e)
            _PA_INSTANCE = None


@dataclass
class AudioDevice:
    index: int
    name: str
    channels: int
    sample_rate: int
    is_loopback: bool


def list_audio_devices() -> tuple[list[AudioDevice], list[AudioDevice]]:
    """Retorna (microfones, dispositivos_loopback_sistema) usando WASAPI."""
    mics: list[AudioDevice] = []
    loopbacks: list[AudioDevice] = []
    p = _acquire_pa()
    try:
        with _PA_LOCK:
            try:
                wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                wasapi_idx = wasapi_info["index"]
            except OSError as e:
                log.warning("Host API WASAPI indisponivel: %s", e)
                return mics, loopbacks

            default_mic_idx = wasapi_info.get("defaultInputDevice", -1)
            default_spk_idx = wasapi_info.get("defaultOutputDevice", -1)
            default_spk_name = ""
            if default_spk_idx >= 0:
                try:
                    default_spk_name = p.get_device_info_by_index(default_spk_idx)["name"]
                except Exception as e:
                    log.debug("Falha ao consultar dispositivo padrao de saida (%d): %s", default_spk_idx, e)

            for i in range(p.get_device_count()):
                try:
                    info = p.get_device_info_by_index(i)
                except Exception as e:
                    log.debug("Falha ao consultar dispositivo de audio %d: %s", i, e)
                    continue
                if info.get("hostApi") != wasapi_idx:
                    continue
                max_in = int(info.get("maxInputChannels", 0))
                if max_in <= 0:
                    continue
                is_lb = bool(info.get("isLoopbackDevice", False))
                dev = AudioDevice(
                    index=i,
                    name=info["name"],
                    channels=min(max_in, 2),
                    sample_rate=int(info.get("defaultSampleRate", 48000)),
                    is_loopback=is_lb,
                )
                if is_lb:
                    loopbacks.append(dev)
                else:
                    mics.append(dev)

        # Coloca o dispositivo padrao do Windows em primeiro na lista
        mics.sort(key=lambda d: (0 if d.index == default_mic_idx else 1, d.name.lower()))
        loopbacks.sort(
            key=lambda d: (0 if default_spk_name and default_spk_name in d.name else 1, d.name.lower())
        )
    finally:
        _release_pa()
    return mics, loopbacks


def _compute_normalized_rms(pcm_bytes: bytes) -> float:
    """Calcula nivel RMS normalizado em 0.0..1.0 a partir de frames PCM int16."""
    if not pcm_bytes:
        return 0.0
    # Garante tamanho par para int16 (2 bytes por amostra)
    usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable_len <= 0:
        return 0.0
    samples = np.frombuffer(pcm_bytes, dtype=np.int16, count=usable_len // 2).astype(np.float32)
    if samples.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(samples * samples))) / 32768.0
    if rms <= 1e-6:
        return 0.0
    # Mapeamento perceptual em dBFS (-55 dB .. 0 dB -> 0.0 .. 1.0)
    db = 20.0 * math.log10(rms)
    return max(0.0, min(1.0, (db + 55.0) / 55.0))


class WasapiStreamRecorder:
    """Grava um unico dispositivo WASAPI (mic ou loopback) para arquivo WAV com medicao RMS ao vivo."""

    def __init__(self, device: AudioDevice, output_wav: Path):
        self.device = device
        self.output_wav = output_wav
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._level_lock = threading.Lock()
        self._level: float = 0.0
        self._level_ts: float = 0.0
        self.last_error: str | None = None
        self.has_data = False

    @property
    def error(self) -> str | None:
        """Alias retrocompativel para last_error."""
        return self.last_error

    @error.setter
    def error(self, value: str | None) -> None:
        self.last_error = value

    @property
    def current_level(self) -> float:
        """Nivel RMS atual normalizado (0.0..1.0) com decaimento suave, thread-safe."""
        with self._level_lock:
            if self._stop_event.is_set() or self._level <= 0.0:
                return 0.0
            dt = max(0.0, time.monotonic() - self._level_ts)
            if dt > 0.08:
                # Decai suavemente caso o stream nao emita frames (ex: loopback em silencio)
                decayed = self._level * math.exp(-(dt - 0.08) * 6.0)
                return 0.0 if decayed < 0.005 else min(1.0, decayed)
            return min(1.0, self._level)

    def _update_level(self, target: float) -> None:
        now = time.monotonic()
        with self._level_lock:
            prev = self._level
            if target >= prev:
                # Ataque rapido para responder bem a picos
                new_level = prev + (target - prev) * 0.65
            else:
                # Decaimento suave entre frames
                new_level = prev * 0.80 + target * 0.20
            self._level = 0.0 if new_level < 0.005 else min(1.0, new_level)
            self._level_ts = now

    def _reset_level(self) -> None:
        with self._level_lock:
            self._level = 0.0
            self._level_ts = 0.0

    def start(self) -> None:
        self._stop_event.clear()
        self._ready_event.clear()
        self.last_error = None
        self.has_data = False
        self._reset_level()
        self._thread = threading.Thread(target=self._record_loop, daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 0.5) -> bool:
        """Aguarda a abertura do stream WASAPI e retorna True se iniciou sem erro."""
        self._ready_event.wait(timeout=timeout)
        return self.last_error is None

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=4)
        self._reset_level()

    def _record_loop(self) -> None:
        p = _acquire_pa()
        stream = None
        wf = None
        try:
            frames_per_buffer = 1024
            with _PA_LOCK:
                sample_width = p.get_sample_size(pyaudio.paInt16)
                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=self.device.channels,
                    rate=self.device.sample_rate,
                    input=True,
                    input_device_index=self.device.index,
                    frames_per_buffer=frames_per_buffer,
                )

            self.output_wav.parent.mkdir(parents=True, exist_ok=True)
            wf = wave.open(str(self.output_wav), "wb")
            wf.setnchannels(self.device.channels)
            wf.setsampwidth(sample_width)
            wf.setframerate(self.device.sample_rate)
            self._ready_event.set()

            while not self._stop_event.is_set():
                data = stream.read(frames_per_buffer, exception_on_overflow=False)
                if data:
                    wf.writeframes(data)
                    self.has_data = True
                    self._update_level(_compute_normalized_rms(data))
        except Exception as e:
            self.last_error = str(e)
            log.warning("Erro ao gravar audio (%s): %s", self.device.name, e, exc_info=True)
            self._ready_event.set()
        finally:
            self._reset_level()
            if stream:
                with _PA_LOCK:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception as e:
                        log.debug("Erro ao fechar stream de audio (%s): %s", self.device.name, e)
            if wf:
                try:
                    wf.close()
                except Exception as e:
                    log.debug("Erro ao fechar WAV (%s): %s", self.output_wav, e)
            _release_pa()
