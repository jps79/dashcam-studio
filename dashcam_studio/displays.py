"""Persistent video output configuration using system displays and audio devices."""
import shutil
import subprocess

from PySide6.QtCore import QProcess
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFormLayout,
                               QLabel, QPushButton, QVBoxLayout)


class DisplaySetup(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setWindowTitle('Externe Videoausgabe')
        self.resize(460, 300)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.screen = QComboBox()
        self.audio = QComboBox()
        form.addRow('Monitor:', self.screen)
        form.addRow('Ton ausgeben über:', self.audio)
        self.active = QPushButton()
        self.active.clicked.connect(self.toggle)
        layout.addWidget(self.active)
        wireless = QPushButton('Mit kabellosem Monitor verbinden …')
        wireless.clicked.connect(self.open_wireless)
        layout.addWidget(wireless)
        cast = QPushButton('Chromecast direkt (Test) …')
        cast.setToolTip('MP4 auf Google TV abspielen, ohne Bildschirmfreigabe')
        cast.clicked.connect(window.configure_cast)
        layout.addWidget(cast)
        self.status = QLabel('Google TV: Chromecast über GNOME Network Displays. '
                             'Apple TV / AirPlay: nicht unterstützt.')
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(65)
        layout.addWidget(self.status)
        close = QPushButton('Schließen')
        close.clicked.connect(self.close)
        layout.addWidget(close)
        self.devices = QMediaDevices(self)
        self.devices.audioOutputsChanged.connect(self.refresh)
        self.audio.currentIndexChanged.connect(self.change_audio)
        QApplication.instance().screenAdded.connect(self.refresh)
        QApplication.instance().screenRemoved.connect(self.screen_removed)
        self.refresh()

    def refresh(self, *_):
        selected = self.screen.currentData()
        selected_audio = self.audio.currentData()
        self.screen.clear()
        for screen in QApplication.screens():
            self.screen.addItem(screen.name(), screen.name())
        i = self.screen.findData(selected)
        if i >= 0:
            self.screen.setCurrentIndex(i)
        elif self.screen.count() > 1:
            primary = QApplication.primaryScreen().name()
            self.screen.setCurrentIndex(next(i for i in range(self.screen.count())
                                             if self.screen.itemData(i) != primary))
        self.audio.blockSignals(True)
        self.audio.clear()
        self.audio.addItem('Systemstandard', None)
        for device in QMediaDevices.audioOutputs():
            self.audio.addItem(device.description(), bytes(device.id()))
        i = self.audio.findData(selected_audio)
        if i >= 0:
            self.audio.setCurrentIndex(i)
        self.audio.blockSignals(False)
        self.update_button()

    def screen_removed(self, screen):
        if self.window.external_screen == screen.name():
            self.window.stop_external_video()
        self.refresh()

    def update_button(self, *_):
        active = self.window.external_screen is not None
        self.active.setText('Videoausgabe deaktivieren' if active else 'Videoausgabe aktivieren')
        self.active.setEnabled(active or bool(self.screen.count()))
        self.screen.setEnabled(not active)

    def toggle(self):
        if self.window.external_screen is not None:
            self.window.stop_external_video()
        else:
            name = self.screen.currentData()
            screen = next((s for s in QApplication.screens() if s.name() == name), None)
            if screen:
                self.window.start_external_video(screen)
                self.change_audio()
                self.raise_()
        self.update_button()

    def change_audio(self):
        if self.window.external_screen is None:
            return
        selected = self.audio.currentData()
        device = next((d for d in QMediaDevices.audioOutputs() if bytes(d.id()) == selected),
                      QMediaDevices.defaultAudioOutput())
        self.window.audio.setDevice(device)

    def open_wireless(self):
        helper = shutil.which('gnome-network-displays')
        args = []
        if not helper:
            flatpak = shutil.which('flatpak')
            if flatpak:
                try:
                    installed = subprocess.run([flatpak, 'info', 'org.gnome.NetworkDisplays'],
                                               capture_output=True, timeout=3).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    installed = False
                if installed:
                    helper, args = flatpak, ['run', 'org.gnome.NetworkDisplays']
        if not helper:
            self.status.setText('GNOME Network Displays ist nicht installiert. '
                                'Nach der Installation kannst du hier Google TV verbinden. '
                                'Apple TV benötigt AirPlay und wird nicht unterstützt.')
            return
        # A mirrored TV is not a QScreen. Make the shareable window on a
        # local screen before the desktop portal lists capture sources.
        created = self.window.external_screen is None
        if created:
            screen = self.window.screen() or QApplication.primaryScreen()
            if screen is None:
                self.status.setText('Kein lokaler Bildschirm für das Freigabefenster verfügbar.')
                return
            self.window.start_external_video(screen)
        self.change_audio()
        self.update_button()
        started, _ = QProcess.startDetached(helper, args)
        if started:
            self.status.setText('Wähle deinen Fernseher. Im Freigabedialog „Fenster“ und '
                                '„DashCam Studio · Externes Videofenster“ auswählen. '
                                'Falls der Ton fehlt, den von GNOME erzeugten Audioausgang auswählen. '
                                'Die Funkverbindung wird in GNOME Network Displays getrennt.')
        else:
            if created:
                self.window.stop_external_video()
            self.update_button()
            self.status.setText('GNOME Network Displays konnte nicht gestartet werden.')
