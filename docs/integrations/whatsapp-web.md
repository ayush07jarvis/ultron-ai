# WhatsApp Web (On-Demand Isolated Playwright Profile)

ULTRON can pair with WhatsApp Web without touching your personal browser data or wasting background RAM.

## Privacy & Isolation
- Session data is stored exclusively in:
  ```text
  %LOCALAPPDATA%\ULTRON\profiles\whatsapp
  ```
- ULTRON **never** reads your personal Chrome or Edge user data directories or cookies.

## How It Works
1. Install Playwright if not already installed:
   ```powershell
   pip install playwright
   ```
2. Open ULTRON HUD → **Settings (`[S]`)** → **Web WhatsApp** card and click **Allow**.
3. On demand, ULTRON launches an isolated Playwright browser context (`channel="msedge"`, falling back to `channel="chrome"`) to `https://web.whatsapp.com`.
4. Scan the QR code once with your phone.
5. After the idle timeout, the browser closes cleanly so **zero RAM** is used in the background.

Verify profile status with:
```powershell
python main.py --doctor
```
Look for `Web WhatsApp Profile`.
