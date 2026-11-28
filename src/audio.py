import threading
import wave
from dataclasses import dataclass
from pathlib import Path
import pyaudiowpatch as pyaudio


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
    p = pyaudio.PyAudio()
    try:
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
        p.terminate()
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
        p = pyaudio.PyAudio()
        stream = None
        wf = None
        try:
            wf = wave.open(str(self.output_wav), "wb")
            wf.setnchannels(self.device.channels)
            wf.setsampwidth(p.get_sample_size(pyaudio.paInt16))
            wf.setframerate(self.device.sample_rate)

            frames_per_buffer = 1024

            def callback(in_data, frame_count, time_info, status):
                if wf and in_data:
                    wf.writeframes(in_data)
                    self.has_data = True
                return (None, pyaudio.paComplete if self._stop_event.is_set() else pyaudio.paContinue)

            stream = p.open(
                format=pyaudio.paInt16,
                channels=self.device.channels,
                rate=self.device.sample_rate,
                input=True,
                input_device_index=self.device.index,
                frames_per_buffer=frames_per_buffer,
                stream_callback=callback,
            )
            stream.start_stream()
            while not self._stop_event.is_set() and stream.is_active():
                self._stop_event.wait(0.05)
        except Exception as e:
            self.error = str(e)
        finally:
            if stream:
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
            p.terminate()
