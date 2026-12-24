"""Unified secret manager backed by Windows Credential Manager (keyring) with env fallback.

Priority:
1. OS keyring (service namespace "ULTRON")
2. os.environ (case-insensitive fallback via optional env_fallback key or uppercased key)

Never logs, prints, or returns raw secret values in error messages.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

SERVICE_NAME = "ULTRON"


def _load_keyring():
    try:
        import keyring  # type: ignore
        return keyring
    except Exception:
        return None


def keyring_available() -> bool:
    """Return True if the keyring library is importable and has a usable backend."""
    kr = _load_keyring()
    if kr is None:
        return False
    try:
        backend = kr.get_keyring()
        return backend is not None
    except Exception:
        return False


def get_secret(key: str, env_fallback: Optional[str] = None) -> Optional[str]:
    """Retrieve a secret from keyring first, falling back to environment variables.

    Returns None when not found or empty. Never logs the secret value.
    """
    norm_key = (key or "").strip()
    if not norm_key:
        return None

    kr = _load_keyring()
    if kr is not None:
        try:
            val = kr.get_password(SERVICE_NAME, norm_key)
            if val is not None and str(val).strip() != "":
                return str(val)
        except Exception as exc:
            logger.debug("keyring get_password failed for key=%s: %s", norm_key, type(exc).__name__)

    candidates = []
    if env_fallback:
        candidates.append(env_fallback)
    candidates.append(norm_key.upper())
    candidates.append(norm_key)
    for env_name in candidates:
        raw = os.environ.get(env_name)
        if raw is not None and str(raw).strip() != "":
            return str(raw)
    return None


def set_secret(key: str, value: str) -> bool:
    """Store a secret in the OS keyring. Returns True on success, False otherwise."""
    norm_key = (key or "").strip()
    if not norm_key:
        raise ValueError("Secret key must be non-empty")
    if value is None:
        raise ValueError("Secret value must not be None")
    kr = _load_keyring()
    if kr is None:
        logger.warning("keyring unavailable; cannot persist secret for key=%s", norm_key)
        return False
    try:
        kr.set_password(SERVICE_NAME, norm_key, str(value))
        return True
    except Exception as exc:
        logger.warning("keyring set_password failed for key=%s: %s", norm_key, type(exc).__name__)
        return False


def delete_secret(key: str) -> bool:
    """Delete a secret from the OS keyring. Returns True if deleted or absent."""
    norm_key = (key or "").strip()
    if not norm_key:
        return False
    kr = _load_keyring()
    if kr is None:
        return False
    try:
        kr.delete_password(SERVICE_NAME, norm_key)
        return True
    except Exception as exc:
        # PasswordDeleteError when missing is non-fatal
        name = type(exc).__name__.lower()
        if "delete" in name or "notfound" in name or "not found" in str(exc).lower():
            return True
        logger.debug("keyring delete_password failed for key=%s: %s", norm_key, type(exc).__name__)
        return False


def has_secret(key: str, env_fallback: Optional[str] = None) -> bool:
    """Return True if a non-empty secret exists in keyring or env fallback."""
    return get_secret(key, env_fallback=env_fallback) is not None
