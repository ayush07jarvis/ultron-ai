# Local AI via Ollama (100% Private)

ULTRON works offline with local LLMs powered by [Ollama](https://ollama.com/download).

## Option 1: HUD Auto-Install (Permission-Gated)
1. Open ULTRON HUD → **Settings (`[S]`)** → **First-Run Setup / Integrations**.
2. Click **Allow** on the **Local AI (Ollama)** card.
3. ULTRON probes `http://127.0.0.1:11434/api/tags`. If Ollama is missing, it runs:
   ```powershell
   winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
   ```
4. Once installed, ULTRON starts `ollama serve` and pulls the default lightweight model (`qwen2.5:3b`).

## Option 2: Manual Setup
```powershell
winget install -e --id Ollama.Ollama
ollama serve
ollama pull qwen2.5:3b
```

Verify with:
```powershell
python main.py --doctor
```
Look for `Offline Core (Ollama)` in the output.
