"""Small independent controller for the TV's default media receiver."""
from pathlib import Path
from time import monotonic
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
                               QDoubleSpinBox, QVBoxLayout)

from .cast import CastSession


def device_label(device):
    info = device.cast_info
    parts = []
    for value in (info.friendly_name or 'Cast-Gerät', info.manufacturer, info.model_name):
        value = (value or '').strip()
        if value and not any(value.casefold() == part.casefold() for part in parts):
            parts.append(value)
    name = ' · '.join(parts)
    return f'{name} ({info.host})' if info.host else name


class CastDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setWindowTitle('Chromecast · Direkte Wiedergabe')
        self.session = None
        self.browser = None
        self.devices = QComboBox()
        self.status = QLabel('TV suchen und auswählen. Nur MP4-Dateien werden direkt übertragen.')
        self.status.setWordWrap(True)
        self.position = QDoubleSpinBox()
        self.position.setRange(0, 86400)
        self.position.setSuffix(' s')
        self.buttons = {}
        layout = QVBoxLayout(self)
        layout.addWidget(self.devices)
        for row in [
            [('TV suchen', self.search), ('Verbinden', self.connect_device), ('Trennen', self.disconnect)],
            [('Aktuellen Clip senden', lambda: self.load_clip(activate=True)), ('Wiedergabe', lambda: self.command('play')),
             ('Pause', lambda: self.command('pause'))],
            [('Zur Position springen', lambda: self.command('seek', self.position.value()))],
        ]:
            bar = QHBoxLayout()
            layout.addLayout(bar)
            for name, callback in row:
                button = QPushButton(name)
                self.buttons[name] = button
                button.clicked.connect(callback)
                bar.addWidget(button)
            if len(row) == 1:
                bar.addWidget(self.position)
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(350)
        self.timer.timeout.connect(self.auto_load)
        window.player.sourceChanged.connect(lambda _: self.timer.start() if self.session else None)
        self.feedback = QTimer(self)
        self.feedback.setInterval(350)
        self.feedback.timeout.connect(self.update_feedback)
        self.awaiting_until = 0
        self.sent_name = ''
        self.refresh()

    def refresh(self):
        connected = self.session is not None
        for name in ('Aktuellen Clip senden', 'Trennen'):
            self.buttons[name].setEnabled(connected)
        for name in ('Wiedergabe', 'Pause', 'Zur Position springen'):
            self.buttons[name].setEnabled(connected and self.session.loaded and self.session.owns_receiver()
                                          and self.session.media.status.content_id == self.session.url)
        self.buttons['TV suchen'].setEnabled(not connected)
        self.buttons['Verbinden'].setEnabled(not connected and self.devices.count() > 0)

    def search(self):
        if self.window.busy:
            return
        try:
            import pychromecast
        except ImportError:
            self.status.setText('PyChromecast fehlt. Installiere requirements-cast.txt in der Projektumgebung.')
            return
        if self.browser:
            self.browser.stop_discovery()
            self.browser = None
        self.devices.clear()
        self.refresh()
        self.status.setText('Suche Cast-Geräte im Heimnetz …')

        def found(result):
            devices, self.browser = result
            for device in devices:
                self.devices.addItem(device_label(device), device)
            self.status.setText('TV auswählen.' if devices else 'Keine Cast-Geräte gefunden.')
            self.refresh()

        self.window.job(lambda: pychromecast.get_chromecasts(timeout=5), found)

    def connect_device(self):
        if self.window.busy or self.session or self.devices.currentData() is None:
            return
        device = self.devices.currentData()

        def connected(session):
            self.session = session
            self.status.setText(f'Verbunden: {device_label(device)}')
            self.refresh()
            self.load_clip(activate=True)

        def connect():
            try:
                return CastSession(device)
            except Exception:
                device.disconnect(timeout=2)
                raise

        self.window.job(connect, connected)

    def auto_load(self):
        if self.session and self.window.player.source().isLocalFile():
            self.load_clip()

    def load_clip(self, *, activate=False):
        if not self.session or self.window.busy:
            return
        player = self.window.player
        path = Path(player.source().toLocalFile())
        if path.suffix.lower() != '.mp4' or not path.is_file():
            self.command('stop') if self.session.loaded else None
            self.session.server.clip = None
            self.session.loaded = False
            self.refresh()
            self.status.setText('Für Chromecast bitte einen MP4-Clip oder einen MP4-Export öffnen.')
            return
        session = self.session
        position = player.position()
        self.feedback.stop()
        self.status.setText('Google-Cast-Standardplayer wird geöffnet …')

        def send():
            try:
                session.load(path, position, activate=activate)
            except Exception as error:
                return str(error)
            return None

        def sent(error):
            if self.session is not session:
                return
            if error is not None:
                self.status.setText(f"Clip konnte nicht gesendet werden: {error}")
                self.refresh()
                return
            player.pause()
            self.sent_name = path.name
            self.awaiting_until = monotonic() + 15
            self.status.setText(f'TV lädt: {self.sent_name} …')
            self.refresh()
            self.feedback.start()

        self.window.job(send, sent)

    def update_feedback(self):
        session = self.session
        if not session:
            self.feedback.stop()
            return
        state = session.media.status
        self.refresh()
        if session.owns_receiver() and state.content_id == session.url:
            if state.player_state in ('PLAYING', 'PAUSED', 'BUFFERING'):
                label = {'PLAYING': 'Wird abgespielt', 'PAUSED': 'Pausiert',
                         'BUFFERING': 'TV puffert'}[state.player_state]
                self.status.setText(f'{label}: {self.sent_name}')
                if state.player_state != "BUFFERING":
                    self.awaiting_until = 0
                    return
            if state.idle_reason == 'ERROR':
                self.status.setText('Der TV hat den Clip abgelehnt. MP4-Format und Heimnetz prüfen.')
                self.feedback.stop()
                return
            if state.idle_reason == 'FINISHED':
                self.status.setText(f'Wiedergabe abgeschlossen: {self.sent_name}')
                return
        if self.awaiting_until and monotonic() > self.awaiting_until:
            clip = session.server.clip
            if clip and clip[2].is_set():
                message = ('Der TV hat MP4-Daten abgerufen, meldet aber keine Wiedergabe. '
                           'Bitte eine MP4 mit H.264 und AAC testen.')
            else:
                host, port = session.server.server_address
                message = (f'Der TV ({session.server.receiver}) hat keine MP4-Daten abgerufen. '
                           f'Medienserver: {host}:{port}/TCP. Firewall und Heimnetz prüfen.')
            if session.load_result and session.load_result[0] is False:
                reply = session.load_result[1]
                message = f'Cast-Ladebefehl fehlgeschlagen ({reply or "keine Antwort"}). ' + message
            self.status.setText(message)
            self.feedback.stop()
        elif not self.awaiting_until and not session.owns_receiver():
            self.status.setText('Der Google-Cast-Player ist nicht mehr aktiv. Clip erneut senden.')
            self.feedback.stop()

    def command(self, action, *args):
        if (self.session and self.session.loaded and self.session.owns_receiver()
                and self.session.media.status.content_id == self.session.url):
            try:
                getattr(self.session.media, action)(*args)
            except Exception as error:
                self.status.setText(str(error))

    def disconnect(self):
        self.timer.stop()
        self.feedback.stop()
        session, self.session = self.session, None
        if session:
            try:
                session.close()
            except Exception as error:
                self.status.setText(str(error))
            else:
                self.status.setText('Getrennt.')
        if self.browser:
            self.browser.stop_discovery()
            self.browser = None
        self.devices.clear()
        self.refresh()
