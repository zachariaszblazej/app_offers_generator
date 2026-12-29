"""
Offline notifier: a persistent banner at the top of the window and a one-time
popup when the internet connection is lost.
"""
from tkinter import Label, X, TOP
import tkinter.messagebox

from src.utils.connectivity import OFFLINE_LOST_MESSAGE, OFFLINE_TITLE

BANNER_TEXT = "Brak połączenia z internetem – zmiany nie zostaną zapisane"


class OfflineNotifier:
    """Reacts to connectivity changes on the Tk thread."""

    def __init__(self, root, monitor):
        self.root = root
        self.monitor = monitor
        self.banner = Label(
            root,
            text=BANNER_TEXT,
            bg='#c62828',
            fg='white',
            font=("Arial", 12, "bold"),
            pady=6,
        )
        monitor.subscribe(self.on_state_changed)

    def on_state_changed(self, online: bool):
        if online:
            self._hide_banner()
            return
        self._show_banner()
        # The state may have recovered while this event was queued
        if not self.monitor.is_online():
            tkinter.messagebox.showwarning(OFFLINE_TITLE, OFFLINE_LOST_MESSAGE, parent=self.root)

    def _show_banner(self):
        if self.banner.winfo_manager():
            return
        others = [w for w in self.root.pack_slaves() if w is not self.banner]
        if others:
            self.banner.pack(side=TOP, fill=X, before=others[0])
        else:
            self.banner.pack(side=TOP, fill=X)

    def _hide_banner(self):
        self.banner.pack_forget()
