from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file='.env',
        env_file_encoding='utf-8',
        extra='ignore',
        case_sensitive=False,
    )

    # LLM
    llm_provider: str = Field(default='openai')
    llm_base_url: str = Field(default='')
    llm_api_key: str = Field(default='')
    llm_model: str = Field(default='gpt-4o-mini')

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

    # Voice / audio (Milestone 2)
    wake_word_enabled: bool = Field(default=True)
    ptt_hotkey: str = Field(default='ctrl+shift+space')
    listen_window_seconds: int = Field(default=60)
    sfx_volume: float = Field(default=0.35)
    voice_volume: float = Field(default=0.85)
    fx_enabled: bool = Field(default=False)
    mic_device: str = Field(default='')
    stt_model: str = Field(default='small.en')
    duck_volume: float = Field(default=0.15)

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
    s.ensure_dirs()
    return s
