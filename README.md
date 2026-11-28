# ScreenSource

Ferramenta leve de captura, OCR nativo offline e gravacao de tela com audio (microfone + som do sistema via WASAPI Loopback) no Windows 10, acionada pelo atalho global `Win + Shift + S`.

## Recursos atuais (v0.1.0)
- **Atalho global `Win + Shift + S`:** abre a barra seletora flutuante no topo da tela.
- **Print:** recorte de regiao ou tela inteira, copia direto para a area de transferencia e salva PNG em `Imagens\ScreenSource`.
- **Texto (OCR):** extrai texto offline usando o motor OCR nativo do Windows (`pt-BR`) e copia direto para a area de transferencia.
- **Gravar (MP4):** gravacao de regiao ou tela inteira via FFmpeg (`gdigrab`) com selecao independente de **Microfone** e **Som do Sistema** (WASAPI Loopback, sem precisar de driver virtual). Salva em `Videos\ScreenSource`.

## Como rodar
- Modo silencioso (sem terminal): execute `run_screensource.vbs`
- Modo debug (com terminal): execute `run_screensource.bat`
