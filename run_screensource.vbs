Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "C:\Users\matha\Documents\Brain\Projetos\screensource"
WshShell.Run """C:\Users\matha\Documents\Brain\Projetos\screensource\.venv\Scripts\pythonw.exe"" -m src.main", 0, False
