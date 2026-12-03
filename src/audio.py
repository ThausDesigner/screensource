import logging
import threading
import wave
from dataclasses import dataclass
from pathlib import Path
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
            except Exception:
                pass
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
            except OSError:
                return mics, loopbacks

            default_mic_idx = wasapi_info.get("defaultInputDevice", -1)
            default_spk_idx = wasapi_info.get("defaultOutputDevice", -1)
            default_spk_name = ""
            if default_spk_idx >= 0:
                try:
                    default_spk_name = p.get_device_info_by_index(default_spk_idx)["name"]
                except Exception:
                    pass

            for i in range(p.get_device_count()):
                info = p.get_device_info_by_index(i)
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


class WasapiStreamRecorder:
    """Grava um unico dispositivo WASAPI (mic ou loopback) para arquivo WAV."""

    def __init__(self, device: AudioDevice, output_wav: Path):
        self.device = device
        self.output_wav = output_wav
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: str | None = None
        self.has_data = False

    def start(self) -> None:
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._record_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=4)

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

            wf = wave.open(str(self.output_wav), "wb")
            wf.setnchannels(self.device.channels)
            wf.setsampwidth(sample_width)
            wf.setframerate(self.device.sample_rate)

            while not self._stop_event.is_set():
                data = stream.read(frames_per_buffer, exception_on_overflow=False)
                if data:
                    wf.writeframes(data)
                    self.has_data = True
        except Exception as e:
            self.error = str(e)
            log.warning("Erro ao gravar audio (%s): %s", self.device.name, e)
        finally:
            if stream:
                with _PA_LOCK:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
            if wf:
                try:
                    wf.close()
                except Exception:
                    pass
            _release_pa()
