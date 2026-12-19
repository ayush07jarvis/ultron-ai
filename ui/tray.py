from __future__ import annotations

import logging
import threading
from typing import Any, Callable

logger = logging.getLogger(__name__)


class TrayController:
    def __init__(self, on_toggle_hud: Callable[[], None] | None = None,
                 on_toggle_privacy: Callable[[], None] | None = None,
                 on_toggle_focus: Callable[[], None] | None = None,
                 on_toggle_voiceprint: Callable[[], None] | None = None,
                 on_reload_protocols: Callable[[], None] | None = None,
                 on_quit: Callable[[], None] | None = None):
        self.on_toggle_hud = on_toggle_hud
        self.on_toggle_privacy = on_toggle_privacy
        self.on_toggle_focus = on_toggle_focus
        self.on_toggle_voiceprint = on_toggle_voiceprint
        self.on_reload_protocols = on_reload_protocols
        self.on_quit = on_quit
        self.icon = None
        self._thread: threading.Thread | None = None

    def available(self) -> bool:
        try:
            import pystray  # noqa: F401
            from PIL import Image, ImageDraw  # noqa: F401
            return True
        except Exception:
            return False

    def _make_image(self):
        from PIL import Image, ImageDraw
        size = 64
        img = Image.new('RGBA', (size, size), (10, 10, 13, 255))
        d = ImageDraw.Draw(img)
        d.ellipse((8, 8, 56, 56), outline=(212, 26, 42, 255), width=3)
        d.ellipse((24, 24, 40, 40), fill=(212, 26, 42, 255))
        return img

    def start(self) -> bool:
        try:
            import pystray
            from pystray import MenuItem as Item, Menu
        except Exception as e:
            logger.warning('Tray unavailable (pystray/Pillow missing): %s', e)
            return False

        def _call(cb):
            if not cb:
                return
            try:
                cb()
            except Exception as e:
                logger.warning('Tray action failed: %s', e)

        menu = Menu(
            Item('Show / Hide HUD', lambda: _call(self.on_toggle_hud)),
            Item('Toggle Privacy Mode', lambda: _call(self.on_toggle_privacy)),
            Item('Toggle Focus Shield', lambda: _call(self.on_toggle_focus)),
            Item('Toggle Voiceprint Mode', lambda: _call(self.on_toggle_voiceprint)),
            Item('Reload Protocols', lambda: _call(self.on_reload_protocols)),
            Item('Quit ULTRON', lambda: _call(self._quit)),
        )
        self.icon = pystray.Icon('ULTRON', self._make_image(), 'ULTRON', menu)

        def run():
            try:
                self.icon.run()
            except Exception as e:
                logger.warning('Tray run failed: %s', e)

        self._thread = threading.Thread(target=run, daemon=True, name='ultron-tray')
        self._thread.start()
        return True


    def _quit(self):
        try:
            if self.icon:
                self.icon.stop()
        except Exception:
            pass
        if self.on_quit:
            self.on_quit()

    def stop(self):
        try:
            if self.icon:
                self.icon.stop()
        except Exception:
            pass
