# -*- coding: utf-8 -*-
"""Canvas refresh modes and monitoring of the screen containing a window."""

from PySide6.QtCore import QObject, Signal
from shiboken6 import isValid


FIXED_REFRESH_RATES = (30, 60, 90, 120)
REFRESH_MODES = ("auto", "vsync", *(str(rate) for rate in FIXED_REFRESH_RATES))
DEFAULT_REFRESH_RATE = 60.0


def supported_refresh_rates(display_rate):
    # A nominal 60/120 Hz display can report 59.94/119.88 Hz.
    return [rate for rate in FIXED_REFRESH_RATES if rate <= display_rate + 0.5]


def effective_refresh_rate(mode, display_rate):
    if mode in ("auto", "vsync"):
        return display_rate
    return min(int(mode), display_rate)


class DisplayRefresh(QObject):
    changed = Signal()

    def __init__(self, widget):
        super().__init__(widget)
        self._window = None
        self._screen = None
        self._set_screen(widget.screen())

    @property
    def detected_rate(self):
        if self._screen is not None and isValid(self._screen):
            rate = self._screen.refreshRate()
            if 1 <= rate <= 1000:
                return rate
        return None

    @property
    def rate(self):
        return self.detected_rate or DEFAULT_REFRESH_RATE

    def bind(self, window):
        if window is None or window is self._window:
            return
        if self._window is not None and isValid(self._window):
            self._window.screenChanged.disconnect(self._set_screen)
        self._window = window
        self._window.screenChanged.connect(self._set_screen)
        self._set_screen(self._window.screen())

    def _set_screen(self, screen):
        if screen is self._screen:
            return
        if self._screen is not None and isValid(self._screen):
            self._screen.refreshRateChanged.disconnect(self._rate_changed)
        self._screen = screen
        if screen is not None:
            screen.refreshRateChanged.connect(self._rate_changed)
        self.changed.emit()

    def _rate_changed(self, _rate):
        self.changed.emit()
