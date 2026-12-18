<p align="left">
  <img src="assets/ayvu-icone.svg" alt="AYVU" width="44" height="44" />
</p>

# ScreenSource by AYVU

Utilitario leve de captura de tela, OCR nativo offline e gravacao MP4 com audio (Microfone + Som do Sistema via WASAPI Loopback) para Windows 10/11, com interface inspirada na **Apple Dynamic Island** construida em **PySide6 (Qt 6)**.

## Recursos (v0.4.0)
- **Atalhos globais diretos** (customizaveis nas Configuracoes):
  - `Win + Shift + S` - Print de regiao ou tela inteira
  - `Win + Shift + T` - Extrair texto (OCR nativo offline em `pt-BR`)
  - `Win + Shift + R` - Gravar tela em MP4 com selecao de Microfone e Som do Sistema
- **Editor Pos-Print (`ss.`):** barra flutuante com retangulo, linha, seta, circulo, desfazer (`Ctrl+Z`), seletor de cores e acoes rapidas (`Copiar`, `Salvar PNG`, `Extrair Texto`).
- **Gravacao com audio WASAPI nativo:** grava microfone e/ou som do sistema (loopback) sem precisar de driver virtual, mixando em MP4 H.264 via FFmpeg.
- **Dynamic Island de gravacao ativa:** cronometro, reguas de nivel, FPS e botao circular Stop.
- **Configuracoes & Recentes:** atalhos editaveis por ferramenta, 30/60fps, iniciar com o Windows, pasta de destino customizavel e historico rapido na bandeja.

## Requisitos
- Windows 10 ou 11
- Python 3.11+
- FFmpeg (`winget install Gyan.FFmpeg`)

## Instalacao e uso
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

- **Modo silencioso (sem terminal):** execute `run_screensource.vbs`
- **Modo debug (com console):** execute `run_screensource.bat`

## Empacotamento e Instalador Windows (Build & Release)

Requisitos de build:
- `pyinstaller` instalado na `.venv` (`.\.venv\Scripts\pip install pyinstaller`)
- **Inno Setup 6** (`winget install -e --id JRSoftware.InnoSetup`)

Para gerar o executavel (`dist\ScreenSource\ScreenSource.exe`) e o instalador Windows (`dist\ScreenSource-Setup.exe`):
```powershell
powershell -ExecutionPolicy Bypass -File .\build_windows.ps1
```

Para gerar apenas o executavel `--onedir` sem compilar o instalador:
```powershell
powershell -ExecutionPolicy Bypass -File .\build_windows.ps1 -SkipInstaller
```

### Validacao e testes automatizados
```powershell
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\dist\ScreenSource\ScreenSource.exe --self-check
```
