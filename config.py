from __future__ import annotations

import os
import sys
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _app_base() -> Path:
    """Stable base dir for runtime files (.env, data, workspace)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # When packaged as dist/ULTRON.exe, prefer project root (parent) if it holds .env/config.
        for cand in (exe_dir, exe_dir.parent, Path.cwd()):
            if (cand / '.env').exists() or (cand / 'mcp_servers.json').exists():
                return cand
        return exe_dir
    # dev: repo/script dir preferred over arbitrary cwd
    here = Path(__file__).resolve().parent
    for cand in (Path.cwd(), here):
        if (cand / '.env').exists() or (cand / 'mcp_servers.json').exists():
            return cand
    return here


def _resolve_env_file() -> str:
    candidates = []
    seen: set[str] = set()
    for base in (_app_base(), Path.cwd(), Path(__file__).resolve().parent):
        p = (base / '.env')
        key = str(p).lower()
        if key in seen:
            continue
        seen.add(key)
        candidates.append(p)
    for p in candidates:
        if p.exists():
            return str(p)
    # fall back to default name (pydantic will also check cwd)
    return '.env'


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_resolve_env_file(),
        env_file_encoding='utf-8',
        extra='ignore',
        case_sensitive=False,
    )

    # LLM
    llm_provider: str = Field(default='openai')
    llm_base_url: str = Field(default='')
    llm_api_key: str = Field(default='')
    llm_model: str = Field(default='gpt-4o-mini')
    llm_timeout_seconds: float = Field(default=12.0)
    llm_max_tokens: int = Field(default=256)

    # Assistant
    assistant_name: str = Field(default='ULTRON')
    wake_word: str = Field(default='ultron')
    voice_name: str = Field(default='en-US-ChristopherNeural')
    workspace_dir: Path = Field(default=Path('./workspace'))

    # Feature flags
    text_mode_default: bool = Field(default=False)
    enable_voice: bool = Field(default=True)
    enable_ui: bool = Field(default=True)
    enable_mcp: bool = Field(default=False)
    require_confirmation: bool = Field(default=True)
    demo_mode: bool = Field(default=False)

    # Voice / audio (Milestone 2)
    wake_word_enabled: bool = Field(default=True)
    ptt_hotkey: str = Field(default='ctrl+shift+space')
    listen_window_seconds: int = Field(default=60)
    sfx_volume: float = Field(default=0.35)
    voice_volume: float = Field(default=0.85)
    fx_enabled: bool = Field(default=True)
    barge_in_enabled: bool = Field(default=False)
    mic_device: str = Field(default='')
    speaker_device: str = Field(default='')
    stt_model: str = Field(default='base.en')
    duck_volume: float = Field(default=0.15)
    # HUD/runtime preferences (Milestone 14; persisted via data/user_prefs.json)
    tts_speech_rate: int = Field(default=-6)
    fx_depth: float = Field(default=0.65)
    default_visual_mode: str = Field(default='wake')
    auto_tuck_on_standby: bool = Field(default=False)
    privacy_mode_default: bool = Field(default=False)

    # Voiceprint lock (Milestone 7)
    voiceprint_mode: str = Field(default='auto')  # auto|off|confirm_only|strict
    voiceprint_threshold: float = Field(default=0.78)
    voiceprint_path: Path = Field(default=Path('./data/voiceprint.npy'))

    # Telegram bridge (Milestone 8)
    ultron_telegram_token: str = Field(default='')
    ultron_allowed_telegram_ids: str = Field(default='')  # comma-separated Telegram user IDs

    # Offline failover / local LLM (Milestone 9)
    ollama_base_url: str = Field(default='http://127.0.0.1:11434')
    ollama_model: str = Field(default='llama3.2')
    offline_check_url: str = Field(default='https://www.gstatic.com/generate_204')
    offline_check_timeout_seconds: float = Field(default=2.0)

    # Timeline / privacy (Milestone 11)
    timeline_enabled: bool = Field(default=True)
    timeline_interval_seconds: int = Field(default=7)
    timeline_retention_hours: int = Field(default=24)

    # Daily briefing (Milestone 12)
    daily_briefing_enabled: bool = Field(default=True)

    # Focus shield (Milestone 13)
    focus_shield_enabled: bool = Field(default=True)
    focus_shield_processes: str = Field(default='zoom.exe,ms-teams.exe,teams.exe,discord.exe,slack.exe,obs64.exe,obs32.exe,webex.exe')

    # Optional integrations
    tavily_api_key: str = Field(default='')
    brave_api_key: str = Field(default='')
    spotify_client_id: str = Field(default='')
    spotify_client_secret: str = Field(default='')
    spotify_redirect_uri: str = Field(default='')
    smtp_host: str = Field(default='')
    smtp_port: int = Field(default=587)
    smtp_user: str = Field(default='')
    smtp_password: str = Field(default='')
    smtp_from: str = Field(default='')

    # Email hub (Milestone 15) - IMAP for read/search, SMTP reused for send/reply
    imap_host: str = Field(default='')
    imap_port: int = Field(default=993)
    imap_user: str = Field(default='')
    imap_password: str = Field(default='')
    imap_use_ssl: bool = Field(default=True)
    email_poll_interval_sec: int = Field(default=0)  # 0 disables background VIP watcher
    comms_dry_run: bool = Field(default=False)

    # Telephony / Call-Me-To-Verify (Milestone 16)
    twilio_account_sid: str = Field(default='')
    twilio_auth_token: str = Field(default='')
    twilio_phone_number: str = Field(default='')
    owner_phone_number: str = Field(default='')
    public_webhook_base_url: str = Field(default='')
    ultron_verify_pin: str = Field(default='')
    call_verify_enabled: bool = Field(default=False)
    call_verify_delay_sec: int = Field(default=25)
    away_idle_sec: int = Field(default=120)
    call_answer_mode: str = Field(default='screen')  # screen | assistant | voicemail_only

    # Instagram Graph API (Milestone 17) - official Meta Graph API only
    ig_access_token: str = Field(default='')
    ig_user_id: str = Field(default='')
    ig_graph_version: str = Field(default='v21.0')

    # WhatsApp Cloud API (Milestone 17, optional)
    whatsapp_access_token: str = Field(default='')
    whatsapp_phone_number_id: str = Field(default='')
    whatsapp_verify_token: str = Field(default='')

    # Derived paths
    data_dir: Path = Field(default=Path('./data'))
    memory_db_path: Path = Field(default=Path('./data/ultron.db'))
    trash_dir: Path = Field(default=Path('./.ultron_trash'))

    def ensure_dirs(self) -> None:
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.memory_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.trash_dir.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    s = Settings()
    base = _app_base()
    # Resolve default relative paths against the app base so packaged/shortcut launches
    # use the same .env/data/workspace as the project/install folder.
    for name in ('workspace_dir', 'data_dir', 'memory_db_path', 'trash_dir', 'voiceprint_path'):
        v = getattr(s, name, None)
        if isinstance(v, Path) and not v.is_absolute():
            setattr(s, name, (base / v).resolve())
    s.ensure_dirs()
    return s
