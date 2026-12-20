# FUV Gemini for OpenCode

Use your own FUV Gemini Enterprise account to work on a local codebase in OpenCode. A local provider connects an OpenCode chat to a Gemini conversation. OpenCode executes file reads, edits and commands on your computer under its permission settings. The provider sends the prompt, relevant conversation history and tool results to Gemini.

This fork builds on [SairianNg/fuv-gemini-mcp](https://github.com/SairianNg/fuv-gemini-mcp), starting at upstream commit `8ba681c` (v3.3). The original installation, MCP tools, sandbox jobs, quota advice and account rules are preserved in the [upstream guide](README.upstream.md).

## The shortest workflow on a configured machine

1. Open your code folder in OpenCode Desktop and select **FUV Gemini Neon** (`fuv/neon`).
2. In the FUV Gemini web app, open or create the Project for this codebase. Choose **New chat** inside that Project and send your first question. Once Gemini responds, copy the address from the browser. It must include both `/project/` and `/session/`.
3. In your OpenCode chat, send one line, replacing the example with the entire address you copied:

   ```text
   FUV-LINK https://vertexaisearch.cloud.google/home/cid/TENANT/r/project/PROJECT_ID/session/SESSION_ID
   ```

Wait for the local acknowledgement that the chat was linked, then send your coding request. `FUV LINK` with a space also works. For a new folder under a configured tenant, this single command registers the folder and claims the session in one database transaction. No preliminary Knowledge URL or verification note is required.

| What you want to do | What to do in OpenCode |
| --- | --- |
| Continue an existing linked conversation | Reopen the same OpenCode chat and continue typing. The link survives a provider restart. |
| Start another chat in the same Project | Open a fresh Gemini chat inside the Project, then use its session URL with `FUV-LINK` in the new OpenCode chat. |
| Register a folder before you have a session | Optionally send `FUV-PROJECT <Project or Knowledge URL>`. Later use `FUV-LINK` to link a conversation. |
| Code without Gemini Project Knowledge | In an ordinary folder without Brave provisioning enabled, select the model and start chatting. |

**What gets shared?** Two conversations in the same Gemini Project can use its Knowledge documents. Each linked OpenCode chat has its own Gemini session and conversation history. The provider rejects a session already claimed by another chat, and a URL whose Project differs from the folder registration. It validates the tenant and Project in the supplied URL locally. Google controls access to the remote session. Use an address copied directly from your own signed-in browser.

## First-time setup on Windows

The instructions below target OpenCode 2.x (the local integration was exercised with 2.5.1), Python 3.12, PowerShell and the Google Cloud CLI. Use your own FUV licence and private installation settings. Keep credentials and school-specific configuration outside the checkout.

### 1. Set up and sign in

Clone **your fork** and check out the branch containing `opencode-plugin/`. If you downloaded the source ZIP, extract it to a stable directory. Open PowerShell at the repository root and run the following, substituting the actual path to your private settings:

```powershell
.\install.ps1 "C:\private\fuv-settings.json"
python .\bin\fuv-gemini login
```

Complete sign-in in the browser. If you already use a dedicated `CLOUDSDK_CONFIG`, keep the same value during installation, sign-in and serving. Follow the [upstream guide](README.upstream.md) for the Google Cloud CLI prerequisites, optional Playwright checks and sign-in recovery.

### 2. Configure OpenCode

Merge the following entries into `%USERPROFILE%\.config\opencode\opencode.json`. Preserve your existing providers and plugins. Replace `C:/tools/fuv-gemini-mcp` with the **absolute path to this checkout**. The plugin supplies the active folder and chat ID so the server can distinguish sessions.

```json
{
  "model": "fuv/neon",
  "plugins": ["C:/tools/fuv-gemini-mcp/opencode-plugin"],
  "providers": {
    "fuv": {
      "name": "FUV Gemini Enterprise",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {"baseURL": "http://127.0.0.1:8799/v1", "apiKey": "local"},
      "models": {
        "neon": {"name": "FUV Gemini Neon"},
        "carbon": {"name": "FUV Gemini Carbon"},
        "argon": {"name": "FUV Gemini Argon"},
        "hydrogen": {"name": "FUV Gemini Hydrogen"}
      }
    }
  }
}
```

`local` is a placeholder for the loopback provider. Authentication with Google uses the FUV sign-in configured above.

### 3. Configure your first trusted tenant

For **Project linking** on a fresh machine, create `%LOCALAPPDATA%\fuv-gemini\opencode-projects.json`. Add one folder/Project pair that you know belongs to your FUV account. Take the tenant from the segment after `/cid/` in your Project URL and the numeric Project ID from the segment after `/project/`. These differ from the Cloud project and engine used by the installer.

```json
{
  "C:\\Projects\\example-app": {
    "tenant": "REPLACE_WITH_YOUR_TENANT",
    "project": "REPLACE_WITH_YOUR_NUMERIC_PROJECT_ID",
    "brave": false
  }
}
```

Use your actual code folder as the key. If the file already exists, keep its existing entries. This first entry allows the provider to recognize your tenant. After that, `FUV-LINK` can register additional folders in the same tenant without editing JSON. Paths are normalized; moving or renaming a code folder changes its identity.

### 4. Start the provider

From the checkout that contains the changes, run:

```powershell
python .\bin\fuv-gemini serve
```

Leave the terminal running. In another PowerShell window, run `(Invoke-RestMethod http://127.0.0.1:8799/v1/models).data.id`. It should list `neon`, `carbon`, `argon` and `hydrogen`. Restart OpenCode Desktop after changing its plugin settings. A working models endpoint confirms local connectivity; a successful Gemini reply also checks your Google sign-in.

## When Neon takes more than 50 seconds

Select **FUV Gemini Neon** in OpenCode as usual. If a Neon attempt has not produced a complete reply within **50 seconds**, the local provider sends the same prompt to **Hydrogen** automatically. Keep the chat open. You do not need to resend the message, select another model or run `FUV-LINK` again.

For a linked chat, Hydrogen uses the same Gemini session and the same Project Knowledge setting. For a new, unlinked chat without a Gemini session yet, Hydrogen receives the original prompt and the conversation context included in it. OpenCode receives only the accepted reply or tool call. A late Neon tool call is discarded locally. The provider starts the next OpenCode request on Neon again when Neon is still selected.

The 50 seconds apply to an individual Neon attempt. Queueing, Brave session creation and Hydrogen's own response can add time. If both Neon workers are still finishing earlier attempts, the provider can switch immediately. A sign-in error such as HTTP 401 is reported directly. The provider terminal logs the switch, and a saved chat checkpoint records `effective_model` as `hydrogen` when Hydrogen completes the request.

To check context in OpenCode Desktop, give a linked chat a unique marker in one turn. In the same chat, ask for the marker without repeating it. If the terminal reports a switch on that request, compare Hydrogen's reply with the marker. If Neon answers first, the test exercised Neon. For a repeatable local test, run `python tests/test_neon_fallback.py`. It uses a simulated slow server and a shortened deadline to verify the session handoff and rejection of a late tool call.

## Verify the integration

- **Project Knowledge:** Add a short private test note with a unique marker to the Project in Gemini. Open a new web chat in that Project and link it to a new OpenCode chat. Ask for the marker without giving it away in the prompt or a local file. Compare the answer to the note.
- **Isolation:** Give chat A a second marker in conversation only. Link a different web session in the same Project to chat B. Chat B should be able to retrieve the Knowledge marker. Check that A and B have different session URLs and that B does not know A's conversation-only marker.
- **Duplicate protection:** Paste A's session URL into a fresh OpenCode chat. The provider should reject it. A rejected link must leave a previously unregistered folder free to link to the correct Project.
- **Context reuse:** On a matching conversation prefix the provider sends the new portion to Gemini. When the same read tool call returns identical file content, the prompt can refer to the previous result; a changed file is sent again. A chat link reduces setup steps and enables shared Knowledge. It does not guarantee shorter model latency.

## Optional Brave extension (experimental)

Manual `FUV-LINK` is the supported path for a predictable setup. The extension attempts to create a fresh web chat on the first request in a new OpenCode chat, then hands the resulting session URL back to the provider. The user-facing selector and timeout behavior still needs validation against the live FUV web interface.

1. Open `brave://extensions` in the profile signed in to FUV. Enable **Developer mode**, choose **Load unpacked** and select this repository's `brave-extension` folder.
2. For a folder you want to opt in, add its verified folder/tenant/Project entry to `opencode-projects.json` and set `"brave": true`. Registration in SQLite alone does not enable Brave. Keep the Project open in that Brave profile.
3. Start the provider, click **FUV Project Chats** in Brave, and look for `ON`. Send a prompt in a new OpenCode chat. Check that Gemini shows a new chat inside the expected Project.
4. If the extension stops at a draft, a sign-in page or a timeout, keep the draft intact. Create a fresh chat yourself inside the Project and use `FUV-LINK` in the same OpenCode chat. To return a folder to manual linking, set `"brave": false`.

The manifest contains a **public** extension key to keep the unpacked extension ID stable. The extension uses the Gemini web UI and a restricted loopback bridge. The bridge exchanges Project URLs, job status and session URLs. Your coding prompts travel through the provider. Reload the extension in Brave after updating its files.

## Local files and common problems

| Location or symptom | Purpose or action |
| --- | --- |
| `%USERPROFILE%\.config\opencode\opencode.json` | Global provider address and absolute OpenCode plugin path. A project's own `opencode.json` can override the model or address. |
| `%LOCALAPPDATA%\fuv-gemini\settings.json` | Private Cloud project and engine configuration from the installer. |
| `%LOCALAPPDATA%\fuv-gemini\opencode-chats\project-links.sqlite3` | Local folder and chat registrations. The provider manages this database. |
| `%LOCALAPPDATA%\fuv-gemini\opencode-chats\*.json` | Conversation checkpoints for resuming sessions. Keep them with the database when preserving an installation. |
| `ECONNREFUSED` | Check `/v1/models`, the selected model and any folder-specific provider override. The serving port in this guide is 8799. |
| Unknown tenant, wrong Project or missing `/session/` | Check the first trusted tenant entry, the folder shown in the error and the URL copied from **inside a chat**. |
| HTTP 401 / expired sign-in | Run `python .\bin\fuv-gemini login` using the same Google Cloud configuration as the server. |
| Troubleshooting output | Link errors include the folder, recovery steps and relevant local file paths. Review paths and identifiers before sharing a report publicly. |

## Develop and contribute

The OpenCode hook lives in [opencode-plugin](opencode-plugin/index.js). Local command parsing and exclusive session claims are in [project_chat.py](fuv_gemini/project_chat.py); incremental prompts and checkpoint handling are in [serve.py](fuv_gemini/serve.py) and [chat_state.py](fuv_gemini/chat_state.py). The optional browser bridge is in [brave_bridge.py](fuv_gemini/brave_bridge.py) and [worker.js](brave-extension/worker.js).

Run these commands from the checkout root. The bridge and worker tests use fixtures and do not require a signed-in browser:

```powershell
python tests/test_chat_state.py
python tests/test_serve.py
python tests/test_neon_fallback.py
python tests/test_brave_bridge.py
node tests/test_brave_worker.cjs
```

Use `python tests/test_harness.py` for the larger upstream suite, including browser page checks. Those checks require the upstream Playwright setup.

**Publish to hoaitruan/project-sync.** From the prepared Git checkout, push the feature branch with the command below. It leaves the remote default branch untouched and keeps the original repository configured as `upstream`.

```powershell
git push https://github.com/hoaitruan/project-sync.git feature/opencode-project-sessions
```

On GitHub, select `feature/opencode-project-sessions` to see this README. Use the source ZIP for installation or review. To publish from another machine with the full commit history, copy the Git bundle there, run the following commands and then run the push command above.

```powershell
git clone -b feature/opencode-project-sessions ./fuv-gemini-mcp-opencode.bundle project-sync
cd project-sync
```
