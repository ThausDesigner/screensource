import json
import logging
import subprocess
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from PIL import Image, ImageGrab

from .capture import copy_text_to_clipboard
from .config import get_ocr_history_path

logger = logging.getLogger(__name__)
_OCR_HISTORY_LOCK = threading.Lock()

PS_OCR_SCRIPT = r"""
param([string]$ImagePath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    [Console]::Error.WriteLine("OCR_ENGINE_UNAVAILABLE: Nenhum pacote de idioma OCR disponivel no perfil do Windows.")
    exit 2
}
$langTag = ""
if ($null -ne $engine.RecognizerLanguage) {
    $langTag = [string]$engine.RecognizerLanguage.LanguageTag
}
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

$lines = @()
foreach ($line in $result.Lines) {
    $lines += $line.Text
}
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$payload = [ordered]@{
    lang = $langTag
    text = ($lines -join "`n")
}
Write-Output ($payload | ConvertTo-Json -Compress)
"""


def extract_text_detailed(img: Image.Image) -> tuple[str, str | None, str]:
    """Executa OCR offline WinRT e retorna (texto, mensagem_de_erro, language_tag)."""
    # Upscale imagens pequenas para melhorar precisao do OCR nativo
    w, h = img.size
    if w < 600 or h < 200:
        scale = 2
        img = img.resize((w * scale, h * scale), Image.Resampling.LANCZOS)

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_img:
        img_path = Path(tmp_img.name)
    img.convert("RGB").save(img_path, "PNG")

    with tempfile.NamedTemporaryFile(suffix=".ps1", delete=False, mode="w", encoding="utf-8") as tmp_ps:
        tmp_ps.write(PS_OCR_SCRIPT)
        ps_path = Path(tmp_ps.name)

    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_path), str(img_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            startupinfo=startupinfo,
            timeout=15,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()

        if proc.returncode != 0:
            logger.error("OCR PowerShell falhou (rc=%s): %s", proc.returncode, stderr or stdout)
            if proc.returncode == 2 or "OCR_ENGINE_UNAVAILABLE" in stderr:
                return (
                    "",
                    "Motor de OCR indisponível: verifique os pacotes de idioma do Windows.",
                    "",
                )
            detail = stderr.splitlines()[0] if stderr else f"código {proc.returncode}"
            return ("", f"Erro no OCR do Windows ({detail}).", "")

        if not stdout:
            return ("", None, "")

        try:
            payload = json.loads(stdout)
            if isinstance(payload, dict) and "text" in payload:
                text = str(payload.get("text") or "").strip()
                lang = str(payload.get("lang") or "").strip()
                return (text, None, lang)
        except json.JSONDecodeError:
            pass

        return (stdout, None, "")
    except subprocess.TimeoutExpired:
        logger.error("OCR PowerShell excedeu o tempo limite de 15s.")
        return ("", "Tempo limite excedido ao executar o OCR (15s).", "")
    except Exception as exc:
        logger.exception("Erro inesperado ao executar OCR: %s", exc)
        return ("", f"Erro inesperado no OCR: {exc}", "")
    finally:
        img_path.unlink(missing_ok=True)
        ps_path.unlink(missing_ok=True)


def extract_text_from_image(img: Image.Image) -> str:
    text, _error, _lang = extract_text_detailed(img)
    return text


def append_ocr_history(
    text: str,
    cfg: dict | None = None,
    source: str = "OCR",
) -> Path | None:
    """Anexa uma entrada Markdown UTF-8 ao historico de OCR de forma thread-safe."""
    if not text or not text.strip():
        return None

    clean_text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    clean_source = (source or "OCR").strip() or "OCR"
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"## {ts} · {clean_source}\n{clean_text}\n\n---\n"

    try:
        history_path = get_ocr_history_path(cfg)
        with _OCR_HISTORY_LOCK:
            history_path.parent.mkdir(parents=True, exist_ok=True)
            with open(history_path, "a", encoding="utf-8", newline="\n") as f:
                f.write(entry)
        return history_path
    except Exception as exc:
        logger.exception("Falha ao gravar historico de OCR: %s", exc)
        return None


def capture_and_ocr(bbox: tuple[int, int, int, int]) -> str:
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    text = extract_text_from_image(img)
    if text:
        copy_text_to_clipboard(text)
    return text
