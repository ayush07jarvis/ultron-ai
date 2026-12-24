# Private Email Hub (Gmail IMAP/SMTP + Keyring)

Connect your Gmail account safely using a Google **App Password** stored in **Windows Credential Manager** (`keyring`), not in plain-text files.

## Step-by-Step (HUD Wizard)
1. Enable **2-Step Verification** on your Google account.
2. Open [Google App Passwords](https://myaccount.google.com/apppasswords) (or click **Open Google App Passwords** inside ULTRON Settings).
3. Generate a 16-character App Password for **Mail**.
4. In ULTRON HUD → **Settings (`[S]`)** → **Email Wizard**, enter:
   - Your Gmail address
   - The 16-character App Password (spaces are stripped automatically)
5. Click **Test & Save**:
   - ULTRON runs a live **read-only** IMAP login (`INBOX`, `readonly=True`) and SMTP `STARTTLS` login check **before** saving anything.
   - If verification succeeds, the password is stored in Windows Credential Manager under the `ULTRON` service namespace (`imap_password` and `smtp_password`).
   - Failed logins are rejected and never persisted.

## Safe Dry-Run Mode
- Outbound email defaults to **`COMMS_DRY_RUN=true`** so you can test inbox triage and reply drafts without sending real emails.
- Toggle dry-run off in Settings when you are ready for live sends.

## Manual `.env` Fallback
You can also set `IMAP_HOST`, `IMAP_PORT`, `IMAP_USER`, `IMAP_PASSWORD`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, and `SMTP_FROM` in `.env` (see `.env.example`). Keyring always takes precedence over `.env`.
