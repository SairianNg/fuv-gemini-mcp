# Sign-in help

The sign-in lasts about 12 hours. After that, fuv-gemini opens it again when it needs it.

## You're on a remote computer

Over SSH, or in Zed connected to another machine, the browser opens on **that** computer, where you can't see it. Use:

```bash
fuv-gemini login --phone
```

Open the link on any device, sign in, and paste the code into the terminal.

## It hangs and prints nothing

Another sign-in is probably still waiting, for example one started by `fuv-gemini serve`. That can take 5 minutes
([#13](https://github.com/SairianNg/fuv-gemini-mcp/issues/13)). Press Ctrl+C and sign in directly:

```bash
# Linux, macOS
gcloud auth login --login-config=$HOME/.config/gcloud/fuv-wif-login.json --no-launch-browser
```

```powershell
# Windows (PowerShell)
gcloud auth login --login-config="$env:APPDATA\gcloud\fuv-wif-login.json" --no-launch-browser
```

Without `--no-launch-browser`, the same command opens your browser instead.

## It opens in the wrong browser

Add your browser to `settings.json`, by name or full path:

```json
"browser": "firefox"
```

Keep the lines that are already there. The file is in `~/.local/share/fuv-gemini/`, or `%LOCALAPPDATA%\fuv-gemini\` on Windows.

For one sign-in only:

- Linux: `FUV_GEMINI_BROWSER=firefox fuv-gemini login`
- macOS: `BROWSER=firefox fuv-gemini login`

## Where things are

| File | Linux, macOS | Windows |
| --- | --- | --- |
| FUV's ids and your browser choice (private) | `~/.local/share/fuv-gemini/settings.json` | `%LOCALAPPDATA%\fuv-gemini\settings.json` |
| FUV's sign-in settings (private) | `~/.config/gcloud/fuv-wif-login.json` | `%APPDATA%\gcloud\fuv-wif-login.json` |
