# Phoenix on a Windows PC (no Docker)

## Build and install
1. Install the tools once, then close and reopen PowerShell:
   `winget install Python.Python.3.13 OpenJS.NodeJS.LTS JRSoftware.InnoSetup`
2. In the repository folder: `git pull`
3. `powershell -ExecutionPolicy Bypass -File desktop\build.ps1`
4. Run `dist\Phoenix-Setup.exe`.

(The **Windows installer** action on GitHub does the same build when started by hand.)

5. For AI analysis, install Ollama from https://ollama.com/download.
6. Start **Phoenix**. Create your account in the browser. In the Phoenix window, type `y` to download the model.

Keep the Phoenix window open while you work; closing it stops Phoenix. Cases are stored in
`%LOCALAPPDATA%\Phoenix`. Back up that folder; uninstalling does not remove it.

For a smaller model (8 GB of RAM), set the Windows environment variable `AI_MODEL` to `qwen2.5:3b`.

## What differs from the Docker setup
- Phoenix listens only on this PC, but Windows does not block it or Ollama from the internet.
  Use Windows Firewall if your procedure requires that. In Ollama's settings, turn cloud models off.
- Cases from the Docker setup are not moved over.
- Other Windows users or programs on the same PC can reach the local address. Create your account
  straight after installing.
