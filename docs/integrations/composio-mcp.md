# 1-Click Cloud Apps via Composio MCP (Optional)

Connect SaaS apps like **Google Calendar, Drive, Notion, Slack, and GitHub** through Composio's optional streamable-HTTP MCP endpoint — disabled by default and never required to boot ULTRON.

## Setup
1. Open [Composio Connect](https://connect.composio.dev) to link the OAuth apps you want.
2. In ULTRON HUD → **Settings (`[S]`)** → **Composio MCP** card:
   - Toggle **Enable Composio MCP** on.
   - Keep the default MCP URL `https://connect.composio.dev/mcp` (or enter your custom URL).
   - Paste your optional API key (stored securely in Windows Credential Manager under `composio_api_key`).
3. Verify status with:
   ```powershell
   python main.py --doctor
   ```
   Look for `Composio MCP`.

## API Endpoint
You can also configure Composio programmatically via `POST /api/onboarding/composio/configure` (never returns the stored key).
