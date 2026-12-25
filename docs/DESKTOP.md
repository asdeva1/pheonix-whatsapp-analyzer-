# Phoenix on a Windows PC (no Docker)

## Install
1. On GitHub open **Actions**, then **Windows installer**, then the newest run with a green tick.
2. Under **Artifacts** download **Phoenix-Setup** (sign in to GitHub first) and unzip it.
3. Run `Phoenix-Setup.exe`. It is not code-signed, so Windows may warn: choose **More info**, then **Run anyway**.
4. For AI analysis, install Ollama from https://ollama.com/download.
5. Start **Phoenix**. Create your account in the browser. In the Phoenix window, type `y` to download the model.

Keep the Phoenix window open while you work; closing it stops Phoenix. Cases are stored in
`%LOCALAPPDATA%\Phoenix`. Back up that folder; uninstalling does not remove it.

For a smaller model (8 GB of RAM), set the Windows environment variable `AI_MODEL` to `qwen2.5:3b`.

## What differs from the Docker setup
- Phoenix listens only on this PC, but Windows does not block it or Ollama from the internet.
  Use Windows Firewall if your procedure requires that. In Ollama's settings, turn cloud models off.
- Cases from the Docker setup are not moved over.
- Other Windows users or programs on the same PC can reach the local address. Create your account
  straight after installing.
