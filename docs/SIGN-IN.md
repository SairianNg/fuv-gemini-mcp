# Sign-in help

The sign-in lasts about 12 hours. After that, fuv-gemini opens it again when it needs it.

## You're on a remote computer

Over SSH, or in Zed connected to another machine, the browser opens on **that** computer, where you can't see it. Use:

```bash
fuv-gemini login --remote
```

(`--ssh` and `--phone` do the same thing.) Open the link on any device, sign in, and paste the code into the terminal.

## It says another sign-in is already running

Another process (for example `fuv-gemini serve`) is waiting for a browser sign-in, which can take up to 5 minutes. You
can wait for it to finish, or press Ctrl+C and run `fuv-gemini login --remote`, which skips the wait and prints a link
straight away.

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
