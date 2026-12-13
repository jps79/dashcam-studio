"""Qt UI; expensive I/O runs on one serialized worker, never on the GUI thread."""
import sys
import os
import subprocess
from bisect import bisect_left, bisect_right
import fcntl
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import Qt, QUrl, QObject, Signal, QSize, QTimer, QCoreApplication, QEvent, QSettings, QFile, QProcess, QElapsedTimer
from PySide6.QtGui import QShortcut, QKeySequence, QPixmap, QIcon, QImageReader, QPalette, QColor, QFontDatabase
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QListWidget, QSlider, QFileDialog, QMessageBox, QCheckBox,
    QComboBox, QSplitter, QScrollArea, QDialog, QDialogButtonBox, QListWidgetItem, QTabWidget, QStyledItemDelegate, QMenu, QSizePolicy, QColorDialog, QStyle, QProgressBar)
# The zoom view reads frames into CPU images. Avoid driver-backed frame conversions.
os.environ.setdefault('QT_FFMPEG_DECODING_HW_DEVICE_TYPES', ',')
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QMediaDevices
from .displays import DisplaySetup
from .video_view import VideoView, first_video_frame
from .core import Project
from .audio import AudioTimeline, waveform
from .kenwood import CATEGORIES, preview_duration, preview_image, recording_label, recording_time, scan
from .instruments import DEFAULT_COLORS, Instruments, Speedometer, display_speed, recorded_distance_km, telemetry_availability
from .maps import MapPanel
from .timeline import Filmstrip, timestamp


THEMES = ('system', 'light', 'dark')


def system_theme(app):
    # GNOME can report prefer-dark while Qt Fusion still has a light palette.
    if 'GNOME' in os.environ.get('XDG_CURRENT_DESKTOP', '').upper().split(':'):
        try:
            setting = subprocess.check_output(
                ['gsettings', 'get', 'org.gnome.desktop.interface', 'color-scheme'],
                stderr=subprocess.DEVNULL, text=True, timeout=0.5).strip().strip("'")
        except (OSError, subprocess.SubprocessError):
            setting = None
        if setting in ('prefer-dark', 'prefer-light'):
            return setting.removeprefix('prefer-')
    return {Qt.ColorScheme.Dark: 'dark', Qt.ColorScheme.Light: 'light'}.get(
        app.styleHints().colorScheme())


def apply_theme(app, mode):
    if mode == 'system':
        mode = system_theme(app)
        if mode is None:
            app.setPalette(QPalette())
            return
    colors = (
        ('#151b24', '#10161e', '#263244', '#dde5ef', '#8593a5', '#285b79', '#ffffff')
        if mode == 'dark' else
        ('#f3f5f8', '#ffffff', '#e5eaf0', '#202a36', '#687583', '#17618e', '#ffffff')
    )
    window, base, button, text, muted, accent, selected = map(QColor, colors)
    palette = QPalette()
    for role, color in {
        QPalette.Window: window, QPalette.Base: base, QPalette.AlternateBase: button,
        QPalette.Button: button, QPalette.WindowText: text, QPalette.Text: text,
        QPalette.ButtonText: text, QPalette.ToolTipBase: base, QPalette.ToolTipText: text,
        QPalette.Highlight: accent, QPalette.HighlightedText: selected,
    }.items():
        palette.setColor(role, color)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, muted)
    app.setPalette(palette)


class MediaList(QListWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(48, min(144, self.viewport().height() // 5, self.viewport().width() // 3))
        self.setIconSize(QSize(width, round(width * 9 / 16)))

    def mousePressEvent(self, event):
        # A context click should not load another clip just to show its menu.
        if event.button() == Qt.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)


class CheckOnRowClick(QStyledItemDelegate):
    """Let the list handle mouse toggles once, even on the checkbox."""
    def editorEvent(self, event, model, option, index):
        if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                            QEvent.MouseButtonDblClick):
            return False
        return super().editorEvent(event, model, option, index)


def toggle_checked(item):
    item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)


class Bridge(QObject):
    done = Signal(object, object)
    export_progress = Signal(str, int)


class Fullscreen(QDialog):
    def __init__(self, parent, player, original, screen, *, external=False):
        super().__init__(parent)
        self.player, self.original = player, original
        self.setWindowTitle('DashCam Studio · Externes Videofenster' if external else
                            'DashCam Studio — Esc beendet Vollbild')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = video = VideoView(self)
        video.copy_view(original)
        layout.addWidget(video)
        self.player.setVideoSink(video.sink)
        self.setGeometry(screen.geometry() if not external
                         else screen.availableGeometry().adjusted(20, 40, -20, -20))
        self.show()
        self.windowHandle().setScreen(screen)
        if not external:
            self.showFullScreen()
        self.reverse = QTimer(self)
        self.reverse.setInterval(90)
        self.reverse.timeout.connect(self.reverse_step)
        self.reverse_clock = QElapsedTimer()
        self.frames = []
        self.step_index = None
        self.step_key = None
        self.step_repeat = QTimer(self)
        self.step_repeat.timeout.connect(self.repeat_frame_step)
        self.indexer = QProcess(self)
        self.indexer.finished.connect(self.read_index)
        source = player.source().toLocalFile()
        if source:
            self.indexer.start('ffprobe', ['-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'frame=best_effort_timestamp_time:format=start_time',
                '-of', 'default=noprint_wrappers=1', source])
        QShortcut(QKeySequence('Space'), self, activated=self.toggle_playback)
        QShortcut(QKeySequence('F11'), self, activated=self.close)

    def read_index(self, code, status):
        if code or status != QProcess.NormalExit:
            return
        start = 0.0
        times = []
        for line in bytes(self.indexer.readAllStandardOutput()).decode(errors='replace').splitlines():
            key, _, value = line.partition('=')
            try:
                if key == 'start_time':
                    start = float(value)
                elif key == 'best_effort_timestamp_time':
                    times.append(float(value))
            except ValueError:
                continue
        self.frames = sorted({max(0, round((value - start) * 1000)) for value in times})
        self.step_index = None

    def toggle_playback(self):
        self.stop_frame_repeat()
        if self.reverse.isActive():
            self.reverse.stop()
        else:
            self.step_index = None
            self.parent().toggle()

    def reverse_step(self):
        position = max(0, self.reverse_start - self.reverse_clock.elapsed())
        self.player.setPosition(position)
        if position == 0:
            self.reverse.stop()

    def frame_step(self, direction, count):
        if not self.frames:
            return
        if self.step_index is None:
            position = self.view.frame_ms
            if position is None:
                position = self.player.position()
            self.step_index = max(0, bisect_right(self.frames, position) - 1)
        self.step_index = min(len(self.frames)-1, max(0, self.step_index + direction * count))
        self.parent().seek_video(self.frames[self.step_index])

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and event.key() in (Qt.Key_Left, Qt.Key_Right):
            event.accept()
            return True
        return super().event(event)

    def stop_frame_repeat(self):
        self.step_key = None
        self.step_repeat.stop()

    def repeat_frame_step(self):
        if self.step_key is not None:
            self.frame_step(-1 if self.step_key == Qt.Key_Left else 1, 5)
            self.step_repeat.setInterval(180)

    def keyReleaseEvent(self, event):
        if event.key() in (Qt.Key_Left, Qt.Key_Right):
            if not event.isAutoRepeat() and event.key() == self.step_key:
                self.stop_frame_repeat()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self.stop_frame_repeat()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.stop_frame_repeat()
                self.reverse.stop()
                self.player.pause()
                self.parent().save_frame(view=self.view, dialog_parent=self)
            return
        if key not in (Qt.Key_Left, Qt.Key_Right):
            super().keyPressEvent(event)
            return
        if event.isAutoRepeat():
            return
        self.stop_frame_repeat()
        direction = -1 if key == Qt.Key_Left else 1
        if self.reverse.isActive() or self.player.playbackState() == QMediaPlayer.PlayingState:
            self.step_index = None
            if direction > 0:
                self.reverse.stop()
                self.player.play()
            elif not self.reverse.isActive():
                self.reverse_start = self.player.position()
                self.player.pause()
                self.reverse_clock.start()
                self.reverse.start()
        else:
            self.frame_step(direction, 1)
            self.step_key = key
            self.step_repeat.start(400)

    def restore_view(self):
        self.stop_frame_repeat()
        self.reverse.stop()
        if self.indexer.state() != QProcess.NotRunning:
            self.indexer.kill()
            self.indexer.waitForFinished(1000)
        self.original.copy_view(self.view)
        self.player.setVideoSink(self.original.sink)

    def done(self, result):
        self.restore_view()
        super().done(result)

    def closeEvent(self, event):
        self.restore_view()
        super().closeEvent(event)


NO_TELEMETRY = "— km/h · Keine GPS-Daten   |   G-Sensor · Keine Daten"


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.project = self.item = None
        self.settings = QSettings("DashCam Studio", "DashCam Studio")
        self.telemetry_tracks = []
        self.photo_rows = []
        self.project_lock = None
        self.full = None
        self.external_screen = None
        self.display_setup = None
        self.cast_dialog = None
        self.busy = False
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.bridge = Bridge()
        self.bridge.done.connect(self.finished)
        self.setWindowTitle('DashCam Studio · 0.1')
        self.resize(1280, 850)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        bar = QHBoxLayout()
        layout.setSpacing(6)
        bar.addWidget(QLabel('<b>DashCam Studio</b>'))
        layout.addLayout(bar)
        self.actions = []
        for title, fn in [('Neues Projekt', self.new), ('Öffnen', self.open), ('Importieren', self.import_media),
                          ('Kenwood-SD importieren', self.import_card), ('Entfernen', self.remove_selected), ('Relink', self.relink), ('Proxy erstellen / nutzen', self.proxy), ('Export IN–OUT', self.export)]:
            button = QPushButton(title)
            button.setToolTip(title)
            button.clicked.connect(fn)
            bar.addWidget(button)
            self.actions.append(button)
        self.copy = QCheckBox('Ins Projekt kopieren')
        self.copy.setChecked(True)
        self.copy.setToolTip("Importierte Dateien ins Projekt kopieren")
        bar.addWidget(self.copy)
        theme = QComboBox()
        theme.setToolTip("Farbschema wählen")
        theme.setAccessibleName('Farbschema')
        for label, mode in zip(('System', 'Hell', 'Dunkel'), THEMES):
            theme.addItem(label, mode)
        theme.setCurrentIndex(max(0, theme.findData(self.settings.value('appearance/theme', 'system'))))
        theme.currentIndexChanged.connect(lambda _: self.set_theme(theme.currentData()))
        self.theme_selector = theme
        self.set_theme(theme.currentData(), remember=False)
        QApplication.instance().styleHints().colorSchemeChanged.connect(self.refresh_system_theme)
        appearance = QHBoxLayout()
        self.video_focus = QCheckBox('Große Videoansicht')
        self.video_focus.setToolTip('Zeitverlauf und Medienliste ausblenden, um das Videobild zu vergrößern')
        self.video_focus.setChecked(self.settings.value('display/videoFocus', False, type=bool))
        appearance.addWidget(self.video_focus)
        appearance.addStretch()
        appearance.addWidget(QLabel('Farbschema:'))
        appearance.addWidget(theme)
        layout.addLayout(appearance)
        self.height_splitter = QSplitter(Qt.Vertical)
        self.height_splitter.setChildrenCollapsible(False)
        self.height_splitter.setHandleWidth(8)
        layout.addWidget(self.height_splitter, 1)
        self.preview_section = QWidget()
        preview_layout = QVBoxLayout(self.preview_section)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        self.height_splitter.addWidget(self.preview_section)
        splitter = QSplitter()
        self.preview_splitter = splitter
        preview_layout.addWidget(splitter, 1)
        self.media = MediaList()
        self.media.setIconSize(QSize(72, 41))
        self.library_previews = []
        self.preview_generation = 0
        self.preview_pending = None
        self.preview_worker = ThreadPoolExecutor(max_workers=1)
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(100)
        self.preview_timer.timeout.connect(self.update_library_previews)
        self.media.setContextMenuPolicy(Qt.CustomContextMenu)
        self.media.customContextMenuRequested.connect(self.media_context_menu)
        self.media.currentRowChanged.connect(self.select)

        panel = QWidget()
        self.preview_panel = panel
        pv = QVBoxLayout(panel)
        self.video = VideoView()
        pv.addWidget(self.video, 1)
        self.photo_view = QLabel(alignment=Qt.AlignCenter)
        self.photo_view.hide()
        pv.addWidget(self.photo_view, 1)
        self.telemetry = QLabel(NO_TELEMETRY)
        self.telemetry.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.telemetry.setFixedHeight(self.telemetry.fontMetrics().height() + 6)
        preview_layout.addWidget(self.telemetry)
        self.instruments = Instruments()
        settings_row = QHBoxLayout()

        self.speed_unit = QComboBox()
        self.speed_unit.setToolTip("Einheit für Geschwindigkeit")
        self.speed_unit.addItems(['km/h', 'mph'])
        self.speed_unit.setCurrentText(self.settings.value('telemetry/unit', 'km/h'))
        self.instruments.unit = self.speed_unit.currentText()
        self.speed_unit.currentTextChanged.connect(self.change_speed_unit)
        unit_label = QLabel('Tacho-Einheit:')
        self.gps_controls = [unit_label, self.speed_unit]
        self.sensor_controls = []
        settings_row.addWidget(unit_label)
        settings_row.addWidget(self.speed_unit)
        for index, (label, default) in enumerate(zip(('GPS', 'Kanal 1', 'Kanal 2', 'Kanal 3'), DEFAULT_COLORS)):
            color = QColor(self.settings.value(f'telemetry/color{index}', default))
            self.instruments.colors[index] = color if color.isValid() else QColor(default)
            button = QPushButton()
            self.update_color_button(button, label, index)
            button.clicked.connect(lambda checked=False, i=index, name=label, b=button:
                                   self.choose_line_color(i, name, b))
            settings_row.addWidget(button)
            (self.sensor_controls if index else self.gps_controls).append(button)
            if index:
                visible = QCheckBox()
                visible.setAccessibleName(f'{label} anzeigen')
                visible.setToolTip(f'{label} ein-/ausblenden')
                visible.setChecked(True)
                visible.toggled.connect(lambda checked, i=index: self.show_channel(i, checked))
                settings_row.addWidget(visible)
                self.sensor_controls.append(visible)
        settings_row.addStretch()
        splitter.addWidget(panel)
        self.speedometer = Speedometer(self.instruments)
        self.route = MapPanel(self.settings)
        dial_panel = QWidget()
        dial_layout = QVBoxLayout(dial_panel)
        dial_layout.setContentsMargins(0, 0, 0, 0)
        dial_layout.addWidget(self.speedometer, 1)
        details = QHBoxLayout()
        self.clip_clock = QLabel()
        self.clip_stats = QLabel()
        for label in (self.clip_clock, self.clip_stats):
            label.setWordWrap(True)
            label.setMinimumHeight(84)
            label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            label.setFrameShape(QLabel.StyledPanel)
            label.setMargin(5)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        details.addWidget(self.clip_clock, 2)
        details.addWidget(self.clip_stats, 3)
        dial_layout.addLayout(details)
        self.update_clip_stats()
        splitter.addWidget(dial_panel)
        splitter.addWidget(self.route)
        self.gps_dial_panel = dial_panel
        self.set_gps_visibility()
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 2)
        splitter.setSizes([710, 260, 260])
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoSink(self.video.sink)
        self.audio.setVolume(.7)
        self.player.errorOccurred.connect(lambda *_: self.statusBar().showMessage(self.player.errorString()))
        self.player.positionChanged.connect(self.position)
        self.player.mediaStatusChanged.connect(self.handle_media_end)
        self.player.durationChanged.connect(self.update_duration)
        self.strip = Filmstrip()
        self.strip.seekRequested.connect(self.seek_video)
        self.strip.cutDragged.connect(self.drag_cut)
        self.strip.cutCommitted.connect(self.save_cut)

        self.seek = QSlider(Qt.Horizontal)
        self.seek.setToolTip("Wiedergabeposition ändern")
        self.seek.sliderMoved.connect(self.seek_video)

        controls = QHBoxLayout()
        preview_layout.addLayout(controls)
        for text, fn in [('⏮', lambda: self.seek_video(0)), ('−5 s', lambda: self.jump(-5000)),
                         ('▶ / Ⅱ', self.toggle), ('Stop', self.stop_video), ('+5 s', lambda: self.jump(5000)),
                         ('IN [I]', lambda: self.marker('in_ms')), ('OUT [O]', lambda: self.marker('out_ms'))]:
            button = QPushButton(text)
            button.setToolTip({'⏮': 'Zum Videoanfang', '−5 s': '5 Sekunden zurück',
                               '▶ / Ⅱ': 'Abspielen / Pause (Leertaste)', 'Stop': 'Stoppen und zurückspulen',
                               '+5 s': '5 Sekunden vor', 'IN [I]': 'Schnittanfang setzen (I)',
                               'OUT [O]': 'Schnittende setzen (O)'}[text])
            button.clicked.connect(fn)
            controls.addWidget(button)
        self.time = QLabel('00:00.000 / 00:00.000')
        self.time.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.time.setAlignment(Qt.AlignCenter)
        self.reserve_time_width(0)
        controls.addWidget(self.time)
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setToolTip("Lautstärke ändern")
        self.volume.setRange(0, 100)
        self.volume.setValue(70)
        self.volume.setMaximumWidth(100)
        self.volume.valueChanged.connect(lambda n: self.audio.setVolume(n / 100))
        controls.addWidget(QLabel('Lautstärke'))
        controls.addWidget(self.volume)
        rate = QComboBox()
        rate.setToolTip('Abspielgeschwindigkeit')
        for value in (0.25, 0.5, 1.0, 1.5, 2.0):
            rate.addItem(f'{value:g}×', value)
        rate.setCurrentIndex(2)
        rate.currentIndexChanged.connect(lambda _: self.player.setPlaybackRate(rate.currentData()))
        controls.addWidget(rate)
        full = QPushButton('Vollbild')
        full.setToolTip("Vollbild öffnen (F11)")
        full.clicked.connect(self.fullscreen)
        controls.addWidget(full)
        output = QPushButton('Videoausgabe …')
        output.setToolTip('Kabelmonitor, Funkverbindung und Audiogerät einrichten')
        output.clicked.connect(self.configure_display)
        controls.addWidget(output)
        self.play_mode = QComboBox()
        self.play_mode.addItems(['Ganzes Video', 'IN–OUT einmal', 'IN–OUT Loop'])
        self.play_mode.setAccessibleName('Wiedergabebereich')
        self.play_mode.setToolTip('Ganzes Video, Ausschnitt oder Schleife')
        self.cut_active = False
        self.play_mode.currentIndexChanged.connect(self.change_play_mode)
        controls.addWidget(self.play_mode)
        for name, icon, action in (
            ('Zoom zurücksetzen', 'zoom-original', self.video.reset_zoom),
            ('Einzelbild speichern', 'camera-photo', self.save_frame),
        ):
            fallback = QStyle.SP_BrowserReload if icon == 'zoom-original' else QStyle.SP_DialogSaveButton
            button = QPushButton(QIcon.fromTheme(icon, self.style().standardIcon(fallback)), '')
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.clicked.connect(action)
            controls.addWidget(button)
        export = self.actions[-1]
        export.setIcon(QIcon.fromTheme('document-save-as', self.style().standardIcon(QStyle.SP_DialogSaveButton)))
        export.setText('')
        export.setAccessibleName('Export IN–OUT')
        export.setToolTip('IN–OUT als MP4 exportieren')
        controls.addWidget(export)
        lower = QSplitter()
        self.analysis_splitter = lower
        self.height_splitter.addWidget(lower)
        self.height_splitter.handle(1).setToolTip("Ziehen, um Vorschau und Analysebereich in der Höhe anzupassen")
        self.video_focus.toggled.connect(self.change_video_focus)
        self.update_view_layout()
        analysis_panel = QWidget()
        analysis = QVBoxLayout(analysis_panel)
        analysis.setContentsMargins(0, 0, 0, 0)
        strip_header = QHBoxLayout()
        strip_header.addWidget(QLabel('Zeitverlauf · Vorschaubilder'), 1)
        thumbnail_size = QComboBox()
        thumbnail_size.setToolTip('Höhe der Vorschaubilder im Filmstreifen')
        for text, height in [('Klein', 2), ('Mittel', 4), ('Groß', 7)]:
            thumbnail_size.addItem(text, height)
        thumbnail_size.setCurrentIndex(1)
        def size_filmstrip(index):
            self.strip.setMaximumHeight((44, 92, 160)[index])
            analysis.setStretchFactor(self.strip, thumbnail_size.currentData())

        thumbnail_size.currentIndexChanged.connect(size_filmstrip)
        strip_header.addWidget(thumbnail_size)
        analysis.addLayout(strip_header)
        analysis.addWidget(self.strip, thumbnail_size.currentData())
        size_filmstrip(thumbnail_size.currentIndex())
        self.audio_timeline = AudioTimeline()
        self.audio_timeline.seekRequested.connect(self.seek_video)
        self.audio_timeline.rangeSelected.connect(self.add_muted_range)
        analysis.addWidget(self.audio_timeline, 2)
        audio_controls = QHBoxLayout()
        self.export_sound = QCheckBox('Ton exportieren')
        self.export_sound.setChecked(True)
        self.export_sound.setToolTip('Audiospur im MP4-Export behalten')
        self.export_sound.toggled.connect(self.save_export_sound)
        self.muted_list = QComboBox()
        self.muted_list.currentIndexChanged.connect(self.audio_timeline.select_range)
        self.muted_list.setToolTip('Zum Entfernen einen stummen Bereich wählen')
        self.remove_mute = QPushButton('Stummbereich entfernen')
        self.remove_mute.clicked.connect(self.remove_muted_range)
        audio_controls.addWidget(self.export_sound)
        audio_controls.addWidget(self.muted_list, 1)
        audio_controls.addWidget(self.remove_mute)
        analysis.addLayout(audio_controls)
        self.update_audio_controls()
        analysis.addWidget(self.seek)
        analysis.addLayout(settings_row)
        analysis.addWidget(self.instruments, 5)
        analysis_scroll = QScrollArea()
        analysis_scroll.setWidgetResizable(True)
        analysis_scroll.setFrameShape(QScrollArea.NoFrame)
        analysis_scroll.setWidget(analysis_panel)
        lower.addWidget(analysis_scroll)
        self.exports = MediaList()
        self.exports.setIconSize(self.media.iconSize())
        self.exports.setToolTip('Exporte im Projektordner · Anklicken zum Anzeigen')
        self.exports.setContextMenuPolicy(Qt.CustomContextMenu)
        self.exports.customContextMenuRequested.connect(self.export_context_menu)
        self.exports.currentItemChanged.connect(self.select_export)
        self.library_tabs = QTabWidget()
        self.library_tabs.addTab(self.media, 'Projektmedien')
        self.library_tabs.addTab(self.exports, 'Exporte')
        self.library_tabs.currentChanged.connect(self.switch_library)
        lower.addWidget(self.library_tabs)
        lower.setStretchFactor(0, 4)
        lower.setStretchFactor(1, 1)
        lower.setSizes([975, 255])
        self.height_splitter.setSizes([500, 380])
        saved_split = self.settings.value('display/heightSplit')
        if saved_split:
            self.height_splitter.restoreState(saved_split)
        self.height_splitter.splitterMoved.connect(lambda *_: self.settings.setValue(
            'display/heightSplit', self.height_splitter.saveState()))
        self.marks = QLabel('IN —   OUT —')
        cut_row = QHBoxLayout()
        cut_row.addWidget(QLabel('Schnittbereich'))
        cut_row.addWidget(self.marks, 1)
        cut_row.addWidget(QLabel('MP4 · H.264'))
        layout.addLayout(cut_row)
        for key, fn in [('Space', self.toggle), ('I', lambda: self.marker('in_ms')),
                        ('O', lambda: self.marker('out_ms')), ('Left', lambda: self.jump(-5000)),
                        ('Right', lambda: self.jump(5000)), ('F11', self.fullscreen)]:
            QShortcut(QKeySequence(key), self, activated=fn)
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName('Exportfortschritt')
        self.progress_bar.setMinimumWidth(125)
        self.statusBar().addPermanentWidget(self.progress_bar)
        self.progress_bar.hide()
        self.bridge.export_progress.connect(self.show_export_progress)
        self.statusBar().showMessage('Projekt erstellen oder öffnen · Originalmedien bleiben unverändert')

    def job(self, fn, callback=lambda result: None):
        if self.busy:
            return
        self.busy = True
        self.library_tabs.setEnabled(False)
        for action in self.actions:
            action.setEnabled(False)
        self.statusBar().showMessage('Medien werden verarbeitet …')
        future = self.executor.submit(fn)
        future.add_done_callback(lambda f: self.bridge.done.emit(f, callback))

    def show_export_progress(self, stage, percent):
        if not self.busy:
            return
        self.statusBar().showMessage(stage)
        self.progress_bar.setRange(0, 0 if percent < 0 else 100)
        if percent >= 0:
            self.progress_bar.setValue(percent)
        self.progress_bar.show()

    def finished(self, future, callback):
        self.progress_bar.hide()
        self.busy = False
        self.library_tabs.setEnabled(True)
        for action in self.actions:
            action.setEnabled(True)
        try:
            result = future.result()
            self.statusBar().showMessage('Bereit')
            callback(result)
        except Exception as error:
            QMessageBox.warning(self, 'DashCam Studio', str(error))
            self.statusBar().showMessage('Vorgang fehlgeschlagen')

    def guard(self, fn):
        try:
            fn()
        except Exception as error:
            QMessageBox.warning(self, 'Projekt', str(error))

    def refresh_system_theme(self):
        if self.theme_selector.currentData() == 'system':
            self.set_theme('system', remember=False)

    def set_theme(self, mode, *, remember=True):
        apply_theme(QApplication.instance(), mode)
        if remember:
            self.settings.setValue('appearance/theme', mode)
            self.settings.sync()

    def recent_projects(self):
        return self.settings.value('projects/recent', [], type=list)

    def show_project_picker(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('DashCam Studio · Projekt auswählen')
        dialog.resize(650, 330)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('Zuletzt verwendete Projekte'))
        listing = QListWidget()
        layout.addWidget(listing)
        for path in self.recent_projects():
            folder = Path(path)
            entry = QListWidgetItem(f'{folder.name}\n{folder}')
            entry.setData(Qt.UserRole, path)
            listing.addItem(entry)
        if not listing.count():
            layout.addWidget(QLabel('Noch keine zuletzt verwendeten Projekte gespeichert.'))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Cancel).setText('Schließen')
        recent = buttons.addButton('Ausgewähltes öffnen', QDialogButtonBox.ActionRole)
        other = buttons.addButton('Anderes Projekt öffnen …', QDialogButtonBox.ActionRole)
        new = buttons.addButton('Neues Projekt …', QDialogButtonBox.ActionRole)
        management = QHBoxLayout()
        forget = QPushButton('Aus Liste entfernen')
        delete = QPushButton('Projekt löschen …')
        for button, tip in ((recent, 'Markiertes Projekt öffnen'), (other, 'Projektordner auswählen'),
                            (new, 'Neues Projekt erstellen'), (forget, 'Nur den Verlaufseintrag entfernen'),
                            (delete, 'Projektordner in den Papierkorb verschieben'),
                            (buttons.button(QDialogButtonBox.Cancel), 'Auswahl schließen')):
            button.setToolTip(tip)
        management.addWidget(forget)
        management.addWidget(delete)
        management.addStretch()
        layout.addLayout(management)

        def update_actions(entry):
            for button in (recent, forget, delete):
                button.setEnabled(entry is not None)

        def remove_entry(*, delete_project=False):
            entry = listing.currentItem()
            if entry is None:
                return
            path = entry.data(Qt.UserRole)
            if delete_project:
                try:
                    if not self.trash_recent_project(path):
                        return
                except (OSError, ValueError, KeyError) as error:
                    QMessageBox.warning(dialog, 'Projekt löschen', str(error))
                    return
            self.settings.setValue('projects/recent', [p for p in self.recent_projects() if p != path])
            self.settings.sync()
            listing.takeItem(listing.row(entry))

        update_actions(None)
        listing.currentItemChanged.connect(lambda entry, _: update_actions(entry))
        forget.clicked.connect(lambda: remove_entry())
        delete.clicked.connect(lambda: remove_entry(delete_project=True))

        def open_entry(entry):
            if entry:
                self.guard(lambda: self.set_project(Project.open(entry.data(Qt.UserRole))))
                if self.project:
                    dialog.accept()

        def use_picker(callback):
            callback()
            if self.project:
                dialog.accept()

        listing.itemDoubleClicked.connect(open_entry)
        recent.clicked.connect(lambda: open_entry(listing.currentItem()))
        other.clicked.connect(lambda: use_picker(self.open))
        new.clicked.connect(lambda: use_picker(self.new))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if listing.count():
            listing.setCurrentRow(0)
            recent.setDefault(True)
        dialog.exec()

    def trash_recent_project(self, path):
        folder = Path(path)
        if not folder.is_absolute() or folder.resolve() != folder or folder in (Path.home(), Path('/')):
            raise ValueError('Dieser Projektpfad kann nicht gelöscht werden.')
        if self.project and self.project.root == folder:
            raise ValueError('Das aktuell geöffnete Projekt kann nicht gelöscht werden.')
        Project.open(folder)
        answer = QMessageBox.question(
            self, 'Gesamtes Projekt löschen?',
            f'Der gesamte Projektordner wird aus seinem bisherigen Speicherort entfernt:\n{folder}\n\n'
            'Alle darin gespeicherten Daten werden in den Papierkorb verschoben, '
            'einschließlich Videos, Fotos, Telemetrie und Exporten. '
            'Dateien außerhalb des Projektordners bleiben erhalten.',
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes:
            return
        with (folder / '.studio.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('Das Projekt ist in einer anderen Instanz geöffnet.') from error
            if not QFile(str(folder)).moveToTrash():
                raise OSError('Der Projektordner konnte nicht in den Papierkorb verschoben werden.')
        return True

    def new(self):
        folder = QFileDialog.getExistingDirectory(self, 'Leeren Projektordner wählen')
        if folder:
            self.guard(lambda: self.set_project(Project.create(folder)))

    def open(self):
        folder = QFileDialog.getExistingDirectory(self, 'Projektordner öffnen')
        if folder:
            self.guard(lambda: self.set_project(Project.open(folder)))

    def set_project(self, project):
        if self.project and self.project.root == project.root:
            return
        lock = (project.root / '.studio.lock').open('a')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise ValueError('Dieses Projekt ist bereits in einer anderen Instanz geöffnet')
        if self.project_lock:
            self.project_lock.close()
        self.project_lock = lock
        self.player.stop()
        self.player.setSource(QUrl())
        self.project, self.item = project, None
        self.setWindowTitle(f'DashCam Studio · {project.root.name}')
        self.populate()
        path = str(project.root)
        recent = [entry for entry in self.recent_projects() if entry != path]
        self.settings.setValue('projects/recent', [path, *recent][:10])
        self.settings.sync()

    def populate(self):
        self.preview_generation += 1
        self.library_previews.clear()
        self.media.clear()
        for item in self.project.data['media']:
            path = self.project.path(item)
            offline = not path.is_file()
            label = recording_label(item['name'], item['duration_ms'])
            self.add_library_entry(('⚠ ' if offline else '') + label,
                                   None if offline else path, item['name'])
        self.photo_rows = self.project.photos()
        for photo in self.photo_rows:
            self.add_library_entry(recording_label(photo, photo=True), photo, photo.name)
        self.refresh_exports()
        if self.library_previews:
            self.preview_timer.start()

    def refresh_exports(self):
        self.library_previews = [row for row in self.library_previews if row[0] is not self.exports]
        if self.preview_pending and self.preview_pending[1] is self.exports:
            self.preview_pending = None
        self.exports.blockSignals(True)
        self.exports.clear()
        self.exports.blockSignals(False)
        if not self.project:
            return
        folder = self.project.root / 'exports'
        for path in sorted(folder.glob('*')):
            if (not path.name.startswith('.') and path.is_file() and not path.is_symlink()
                    and path.suffix.lower() in ('.mp4', '.png', '.jpg', '.jpeg')):
                try:
                    from datetime import datetime
                    saved = datetime.fromtimestamp(path.stat().st_mtime).strftime('%d.%m.%Y · %H:%M:%S')
                except OSError:
                    continue
                self.add_library_entry(f'{path.name}\n{saved}', path, path.name, listing=self.exports)
        if self.library_previews:
            self.preview_timer.start()

    def switch_library(self, index):
        if index == 1:
            self.refresh_exports()

    def select_export(self, entry, _previous=None):
        if entry is None or self.busy:
            return
        path = Path(entry.data(Qt.UserRole))
        self.media.blockSignals(True)
        self.media.setCurrentRow(-1)
        self.media.blockSignals(False)
        self.select(-1)
        if path.suffix.lower() != '.mp4':
            self.show_photo(path)
        else:
            project = self.project

            def prepare():
                paths, duration = project.export_thumbnails(path)
                return paths, duration, self.read_waveform(path, duration)

            def ready(result):
                paths, duration, peaks = result
                self.strip.set_media(paths, duration)
                self.audio_timeline.reset(peaks, duration)

            def show_first(data):
                self.show_initial_frame(data)
                self.player.setSource(QUrl.fromLocalFile(str(path)))
                self.job(prepare, ready)

            self.job(lambda: first_video_frame(path), show_first)

    def export_context_menu(self, pos):
        entry = self.exports.itemAt(pos)
        if entry is None or self.busy:
            return
        path = Path(entry.data(Qt.UserRole))
        menu = QMenu(self.exports)
        delete = menu.addAction('Export löschen …')
        if menu.exec(self.exports.viewport().mapToGlobal(pos)) == delete:
            self.delete_export(path)
        menu.deleteLater()

    def delete_export(self, path):
        folder = self.project.root / 'exports' if self.project else None
        if (self.busy or folder is None or path.parent != folder or folder.is_symlink()
                or path.is_symlink() or not path.is_file()
                or path.suffix.lower() not in ('.mp4', '.png', '.jpg', '.jpeg')):
            return
        answer = QMessageBox.question(
            self, 'Export löschen?',
            f'„{path.name}“ in den Papierkorb verschieben?',
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes:
            return
        if self.player.source().toLocalFile() == str(path) or (
                self.exports.currentItem() is not None
                and self.exports.currentItem().data(Qt.UserRole) == str(path)):
            self.select(-1)
        if not QFile(str(path)).moveToTrash():
            QMessageBox.warning(self, 'Export löschen', 'Die Datei konnte nicht in den Papierkorb verschoben werden.')
            return
        self.refresh_exports()

    def export_finished(self, title, path):
        self.refresh_exports()
        QMessageBox.information(self, title, path)

    def add_library_entry(self, label, path, filename, *, listing=None):
        listing = self.media if listing is None else listing
        entry = QListWidgetItem(label)
        entry.setToolTip(filename if path is not None else f'Offline · {filename}')
        placeholder = QPixmap(listing.iconSize())
        placeholder.fill(listing.palette().color(QPalette.AlternateBase))
        entry.setIcon(QIcon(placeholder))
        listing.addItem(entry)
        if path is not None:
            entry.setData(Qt.UserRole, str(path))
            self.library_previews.append((listing, entry, path))

    @staticmethod
    def prepare_library_preview(path, include_duration):
        length = preview_duration(path) if include_duration and path.suffix.lower() == '.mp4' else None
        return preview_image(path), length

    def update_library_previews(self):
        if self.preview_pending is not None:
            generation, listing, entry, future = self.preview_pending
            if not future.done():
                return
            self.preview_pending = None
            if generation == self.preview_generation:
                pixmap = QPixmap()
                image, length = future.result()
                if length is not None:
                    entry.setText(f'{entry.text()} · {timestamp(length)}')
                if pixmap.loadFromData(image):
                    entry.setIcon(QIcon(pixmap))
        if not self.library_previews:
            self.preview_timer.stop()
            return
        visible = self.library_tabs.currentWidget()
        viewport = visible.viewport().rect()
        for index, (listing, entry, path) in enumerate(self.library_previews):
            if listing is visible and listing.visualItemRect(entry).intersects(viewport):
                self.library_previews.pop(index)
                self.preview_pending = (self.preview_generation, listing, entry,
                                        self.preview_worker.submit(self.prepare_library_preview, path, listing is self.exports))
                break

    def media_context_menu(self, pos):
        entry = self.media.itemAt(pos)
        if entry is None or self.busy:
            return
        row = self.media.row(entry)
        menu = QMenu(self.media)
        open_action = menu.addAction('Anzeigen')
        remove_action = menu.addAction('Aus Projektliste entfernen')
        action = menu.exec(self.media.viewport().mapToGlobal(pos))
        if action == open_action:
            self.media.setCurrentRow(row)
        elif action == remove_action:
            self.remove_row(row)
        menu.deleteLater()

    def remove_selected(self):
        self.remove_row(self.media.currentRow())

    def remove_row(self, row):
        if not self.project or self.busy or not 0 <= row < self.media.count():
            return
        project = self.project
        count = len(project.data['media'])
        media = project.data['media'][row] if row < count else None
        photo = self.photo_rows[row - count] if row >= count else None

        def remove():
            project.remove_entry(media=media, photo=photo)
            self.populate()
            self.statusBar().showMessage('Aus der Projektliste entfernt. Dateien bleiben erhalten.')

        self.guard(remove)

    def import_media(self):
        if not self.project:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, 'Videos importieren (Quellen nur lesend)')
        if paths:
            project, managed = self.project, self.copy.isChecked()
            def perform():
                errors = []
                for path in paths:
                    try:
                        project.import_media(path, managed)
                    except Exception as error:
                        errors.append(f'{Path(path).name}: {error}')
                return errors
            def completed(errors):
                self.populate()
                if errors:
                    QMessageBox.warning(self, 'Import', '\n'.join(errors))
            self.job(perform, completed)

    def import_card(self):
        if not self.project:
            self.statusBar().showMessage('Bitte zuerst ein Projekt öffnen oder erstellen')
            return
        root = QFileDialog.getExistingDirectory(self, 'Hauptordner der Kenwood-SD-Karte wählen')
        if root:
            self.job(lambda: scan(root), self.choose_card_clips)

    def choose_card_clips(self, clips):
        if not clips:
            QMessageBox.information(self, 'Kenwood-SD', 'Keine Videos oder Fotos in den Kenwood-Ordnern gefunden.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Kenwood-Aufnahmen auswählen')
        dialog.resize(710, 570)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('Videos und Telemetrie werden ins Projekt kopiert, Fotos in den Ordner „photos“.'))
        layout.addWidget(QLabel('Datum und Uhrzeit aus dem Kameradateinamen (Kamerauhr).'))
        layout.addWidget(QLabel('Klicke auf ein Vorschaubild oder eine Zeile, um sie zum Import zu markieren.'))
        tabs = QTabWidget(dialog)
        layout.addWidget(tabs)
        labels = {
            'MANUAL': QCoreApplication.translate('KenwoodImport', 'Manuelle Aufnahmen'),
            'NORMAL': QCoreApplication.translate('KenwoodImport', 'Normale Aufnahmen'),
            'EVENT': QCoreApplication.translate('KenwoodImport', 'Ereignisaufnahmen'),
            'PARKING': QCoreApplication.translate('KenwoodImport', 'Parkaufnahmen'),
            'PICTURE': QCoreApplication.translate('KenwoodImport', 'Fotos'),
        }
        entries = {}
        placeholder = QPixmap(128, 72)
        placeholder.fill(Qt.GlobalColor.darkGray)
        for category in CATEGORIES:
            dated = [(recording_time(clip.video), clip) for clip in clips if clip.category == category]
            dated.sort(key=lambda row: (row[0] is not None, row[0]), reverse=True)
            listing = QListWidget()
            listing.setIconSize(QSize(128, 72))
            listing.setItemDelegate(CheckOnRowClick(listing))
            listing.itemClicked.connect(toggle_checked)
            tabs.addTab(listing, f'{labels[category]} ({len(dated)})')
            entries[listing] = []
            for recorded, clip in dated:
                photo = category == 'PICTURE'
                detail = 'JPEG-Foto' if photo else ('NMEA vorhanden' if clip.sidecar else 'ohne NMEA')
                entry = QListWidgetItem(QIcon(placeholder), recording_label(clip.video, photo=photo))
                entry.setToolTip(f'{clip.video.name} · {detail}')
                entry.setSizeHint(QSize(0, 80))
                entry.setCheckState(Qt.Unchecked)
                listing.addItem(entry)
                entries[listing].append((entry, clip))

        # One frame at a time, prioritizing only rows currently on screen.
        # The worker returns bytes; Qt objects stay on the GUI thread.
        preview_worker = ThreadPoolExecutor(max_workers=1)
        pending = None
        attempted = set()
        timer = QTimer(dialog)

        def prepare_preview(clip):
            duration = preview_duration(clip.video) if clip.category != 'PICTURE' else None
            return preview_image(clip.video), duration

        def update_previews():
            nonlocal pending
            if pending is not None:
                entry, clip, future = pending
                if not future.done():
                    return
                image, duration = future.result()
                pixmap = QPixmap()
                if pixmap.loadFromData(image):
                    entry.setIcon(QIcon(pixmap))
                entry.setText(recording_label(clip.video, duration, photo=clip.category == 'PICTURE'))
                pending = None
            listing = tabs.currentWidget()
            viewport = listing.viewport().rect()
            for entry, clip in entries[listing]:
                if clip.video not in attempted and listing.visualItemRect(entry).intersects(viewport):
                    attempted.add(clip.video)
                    pending = entry, clip, preview_worker.submit(prepare_preview, clip)
                    break

        timer.timeout.connect(update_previews)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        import_button = buttons.button(QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Cancel).setText('Abbrechen')
        buttons.button(QDialogButtonBox.Cancel).setToolTip('Importauswahl schließen')
        import_button.setToolTip('Markierte Medien importieren')

        def selected_clips():
            return [clip for group in entries.values() for entry, clip in group
                    if entry.checkState() == Qt.Checked]

        def update_selection():
            count = len(selected_clips())
            import_button.setText(f'Importieren ({count})')
            import_button.setEnabled(count > 0)

        for listing in entries:
            listing.itemChanged.connect(update_selection)
        update_selection()
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        timer.start(75)
        try:
            result = dialog.exec()
        finally:
            timer.stop()
            preview_worker.shutdown(wait=False, cancel_futures=True)
        if result != QDialog.Accepted:
            return
        selected = selected_clips()
        if not selected:
            return
        project = self.project

        def perform():
            errors, videos, photos = [], 0, 0
            for clip in selected:
                try:
                    if clip.category == 'PICTURE':
                        project.import_photo(clip.video)
                        photos += 1
                    else:
                        project.import_media(clip.video, camera_clip=clip)
                        videos += 1
                except Exception as error:
                    errors.append(f'{clip.video.name}: {error}')
            return errors, videos, photos

        def completed(result):
            errors, videos, photos = result
            self.populate()
            if errors:
                QMessageBox.warning(self, 'Kenwood-Import', '\n'.join(errors))
            if videos:
                self.media.setCurrentRow(len(project.data["media"]) - videos)
            if photos:
                QMessageBox.information(self, 'Fotoimport', f'{photos} Foto(s) in {project.root / "photos"}')

        self.job(perform, completed)

    def select(self, index):
        self.player.stop()
        self.player.setSource(QUrl())
        self.item = None
        self.cut_active = False
        self.video.clear()
        if self.full and self.full.isVisible():
            self.full.view.clear()
        self.strip.set_media()
        self.audio_timeline.reset()
        self.update_audio_controls()
        self.photo_view.clear()
        self.photo_view.hide()
        self.video.show()
        self.update_view_layout()
        self.marks.setText('IN —   OUT —')
        self.telemetry_tracks = []
        self.telemetry.setText(NO_TELEMETRY.replace("km/h", self.instruments.unit))
        self.instruments.set_tracks()
        self.update_clip_stats()
        self.route.set_tracks()
        self.set_gps_visibility()
        self.speedometer.update()
        if index < 0 or not self.project:
            return
        videos = self.project.data['media']
        if index >= len(videos):
            path = self.photo_rows[index - len(videos)]
            self.show_photo(path)
            return
        self.item = videos[index]
        self.update_audio_controls()
        self.update_marks()
        if not self.project.path(self.item).is_file():
            self.statusBar().showMessage('Medium offline · Datei über Relink wieder verbinden')
            return
        project, item = self.project, self.item
        def show_first(data):
            self.show_initial_frame(data)
            def prepare():
                paths = project.thumbnails(item)
                return paths, project.load_telemetry(item), self.read_waveform(project.path(item), item['duration_ms'])
            self.job(prepare, ready)

        def ready(result):
            paths, data, peaks = result
            self.audio_timeline.reset(peaks, item["duration_ms"])
            self.update_audio_controls()
            self.instruments.set_tracks(data, item["duration_ms"])
            self.update_clip_stats()
            self.route.set_tracks(data)
            self.set_gps_visibility(data)
            self.speedometer.update()
            if data:
                self.telemetry_tracks = [([row["ms"] for row in data[key]], data[key])
                                         for key in ("gps", "acceleration")]
                self.update_telemetry(0)
            self.player.setSource(QUrl.fromLocalFile(str(project.path(item))))
            self.strip.set_media(paths, item['duration_ms'])
            self.update_marks()
        self.job(lambda: first_video_frame(project.path(item)), show_first)

    def show_initial_frame(self, data):
        self.video.show_first_frame(data)
        if self.full and self.full.isVisible():
            self.full.view.show_first_frame(data)

    def show_photo(self, path):
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        if reader.size().isValid():
            reader.setScaledSize(reader.size().scaled(self.video.size(), Qt.KeepAspectRatio))
        pixmap = QPixmap.fromImage(reader.read())
        self.photo_view.setText('Foto kann nicht angezeigt werden' if pixmap.isNull() else '')
        if not pixmap.isNull():
            self.photo_view.setPixmap(pixmap)
        self.video.hide()
        self.photo_view.show()
        self.update_view_layout()

    def relink(self):
        if not self.item:
            return
        path, _ = QFileDialog.getOpenFileName(self, 'Identische Mediendatei finden')
        if path:
            project, item = self.project, self.item
            self.job(lambda: project.relink(item, path), lambda _: self.populate())

    def proxy(self):
        if self.item:
            project, item = self.project, self.item
            self.job(lambda: project.proxy(item), lambda path: self.player.setSource(QUrl.fromLocalFile(path)))

    @staticmethod
    def read_waveform(path, duration):
        try:
            return waveform(path, duration)
        except (OSError, subprocess.TimeoutExpired):
            return []

    def update_audio_controls(self):
        item = self.item or {}
        self.export_sound.blockSignals(True)
        self.export_sound.setChecked(item.get('export_audio', True))
        self.export_sound.blockSignals(False)
        self.export_sound.setEnabled(self.item is not None)
        ranges = item.get('muted_audio', [])
        self.audio_timeline.ranges = ranges
        self.audio_timeline.update()
        self.muted_list.clear()
        for start, end in ranges:
            self.muted_list.addItem(f'Stumm: {timestamp(start)} – {timestamp(end)}')
        self.remove_mute.setEnabled(bool(ranges))

    def save_export_sound(self, checked):
        if self.item and not self.busy:
            self.item['export_audio'] = checked
            self.guard(self.project.save)

    def add_muted_range(self, start, end):
        if self.item and not self.busy and self.audio_timeline.peaks:
            self.item.setdefault('muted_audio', []).append([start, end])
            self.update_audio_controls()
            self.muted_list.setCurrentIndex(self.muted_list.count() - 1)
            self.guard(self.project.save)

    def remove_muted_range(self):
        if self.item and not self.busy and self.muted_list.currentIndex() >= 0:
            self.item['muted_audio'].pop(self.muted_list.currentIndex())
            self.update_audio_controls()
            self.guard(self.project.save)

    def export(self):
        if not self.item or self.busy:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Sichtbaren IN–OUT-Ausschnitt speichern',
                                             str(self.project.root / 'exports' / 'schnitt.mp4'), 'MP4 (*.mp4)')
        if path:
            project, item, crop = self.project, dict(self.item), self.active_video().crop_tuple()
            include_audio = item.get('export_audio', True)
            muted = tuple(tuple(pair) for pair in item.get('muted_audio', ()))
            self.job(lambda: project.export(item, path, crop, include_audio=include_audio, muted=muted,
                                            progress=self.bridge.export_progress.emit),
                     lambda p: self.export_finished('Export fertig', p))
            self.show_export_progress('Export wird vorbereitet …', -1)

    def save_frame(self, *, view=None, dialog_parent=None):
        view = view if view is not None else self.active_video()
        if not self.item or self.busy or view.image.isNull():
            return
        path, _ = QFileDialog.getSaveFileName(dialog_parent or self, 'Sichtbares Einzelbild speichern',
                                             str(self.project.root / 'exports' / 'einzelbild.png'), 'PNG (*.png)')
        if path:
            project, item, crop = self.project, dict(self.item), view.crop_tuple()
            position = view.frame_ms
            if position is None or self.player.source().toLocalFile() != str(project.path(item)):
                position = self.player.position()
            position = max(0, min(position, item['duration_ms'] - 1))
            self.job(lambda: project.save_frame(item, path, position, crop),
                     lambda p: self.export_finished('Einzelbild gespeichert', p))

    def drag_cut(self, handle, value):
        if not self.item or self.busy:
            return
        item = self.item
        if handle == 0:
            item['in_ms'] = max(0, min(value, item['out_ms'] - 1))
            value = item['in_ms']
        else:
            item['out_ms'] = min(item['duration_ms'], max(value, item['in_ms'] + 1))
            value = item['out_ms']
        self.update_marks()
        self.player.pause()
        self.seek_video(min(value, item['duration_ms'] - 1))

    def save_cut(self):
        if self.project and self.item and not self.busy:
            self.guard(self.project.save)

    def marker(self, key):
        if self.item and not self.busy and self.player.source().isValid():
            self.drag_cut(int(key == 'out_ms'), self.player.position())
            self.save_cut()

    def update_marks(self):
        item = self.item
        start, end = item['in_ms'], item['out_ms']
        self.strip.set_cut(start, end)
        self.marks.setText(f'IN {timestamp(start)}    OUT {timestamp(end)}    ·    Länge {timestamp(end-start)}')

    def handle_media_end(self, status):
        if status == QMediaPlayer.EndOfMedia:
            QTimer.singleShot(0, self.restart_loop_at_end)

    def restart_loop_at_end(self):
        if (self.player.mediaStatus() == QMediaPlayer.EndOfMedia and self.cut_active
                and self.item and self.play_mode.currentIndex() == 2):
            self.player.setPosition(self.item['in_ms'])
            self.player.play()

    def change_play_mode(self):
        self.cut_active = bool(self.item and self.play_mode.currentIndex())
        if self.cut_active and self.player.playbackState() == QMediaPlayer.PlayingState:
            self.prepare_cut()

    def prepare_cut(self):
        if self.cut_active and not self.item['in_ms'] <= self.player.position() < self.item['out_ms']:
            self.seek_video(self.item['in_ms'])

    def toggle(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.cut_active = bool(self.item and self.play_mode.currentIndex())
            self.prepare_cut()
            self.player.play()

    def seek_video(self, position):
        if self.player.source().isLocalFile():
            if self.player.playbackState() == QMediaPlayer.StoppedState:
                self.player.pause()
            self.player.setPosition(position)

    def stop_video(self):
        self.cut_active = False
        self.player.pause()
        self.seek_video(0)

    def jump(self, delta):
        self.seek_video(max(0, min(self.player.duration(), self.player.position() + delta)))

    def reserve_time_width(self, duration):
        sample = timestamp(duration)
        metrics = self.time.fontMetrics()
        widest = max('0123456789', key=metrics.horizontalAdvance)
        sample = ''.join(widest if char.isdigit() else char for char in sample)
        self.time.setFixedWidth(metrics.horizontalAdvance(f'{sample} / {sample}') + 8)

    def update_duration(self, duration):
        self.seek.setMaximum(duration)
        self.reserve_time_width(duration)
        self.position(self.player.position())

    def position(self, value):
        if (self.cut_active and self.item and self.player.playbackState() == QMediaPlayer.PlayingState
                and value >= self.item['out_ms']):
            if self.play_mode.currentIndex() == 2:
                self.player.setPosition(self.item['in_ms'])
                return
            self.cut_active = False
            self.player.pause()
            self.player.setPosition(min(self.item['out_ms'], max(0, self.player.duration() - 1)))
            return
        if not self.seek.isSliderDown():
            self.seek.setValue(value)
        self.strip.set_position(value)
        self.audio_timeline.position = value
        self.audio_timeline.update()
        self.route.set_position(value)
        self.instruments.position = value
        self.instruments.update()
        self.update_telemetry(value)
        self.time.setText(f'{timestamp(value)} / {timestamp(self.player.duration())}')

    def show_channel(self, index, visible):
        self.instruments.visible_channels[index] = visible
        self.instruments.update()

    @staticmethod
    def clip_heading(icon, title):
        url = QUrl.fromLocalFile(str(Path(__file__).with_name(f'clip-{icon}.svg')))
        return f'<img src="{url.toString(QUrl.FullyEncoded)}" width="16" height="16"> <b>{title}</b>'

    def set_gps_visibility(self, data=None):
        rows = (data or {}).get('gps', [])
        speed, sensor = telemetry_availability(data or {})
        self.gps_dial_panel.setVisible(speed)
        self.telemetry.setVisible(speed or sensor)
        self.instruments.setVisible(speed or sensor)
        for widget in self.gps_controls:
            widget.setVisible(speed)
        for widget in self.sensor_controls:
            widget.setVisible(sensor)
        self.route.setVisible(any(row.get('fix') and row.get('latitude') is not None
                                   and row.get('longitude') is not None for row in rows))
        self.update_preview_visibility()

    def update_clip_stats(self):
        item = self.item
        recorded = recording_time(item['name']) if item else None
        day = recorded.strftime('%d.%m.%Y') if recorded else '—'
        clock = recorded.strftime('%H:%M:%S') if recorded else '—'
        heading = self.clip_heading('clock', 'Datum / Uhrzeit')
        self.clip_clock.setText(f'{heading}<br>{day}<br><b>{clock}</b>')
        self.clip_clock.setToolTip('Aufnahmestart nach Kamerauhr')
        gps = self.instruments.data.get('gps', []) if item else []
        speeds = [row['speed_kmh'] for row in gps if row.get('speed_kmh') is not None]
        unit = self.instruments.unit
        distance = recorded_distance_km(gps)
        distance_label = '—'
        if distance is not None:
            distance_label = f'{display_speed(distance, unit):.2f} {"mi" if unit == "mph" else "km"}'
        duration = timestamp(item['duration_ms']) if item else '—'
        average = f'{display_speed(sum(speeds) / len(speeds), unit):.1f} {unit}' if speeds else '—'
        maximum = f'{display_speed(max(speeds), unit):.1f} {unit}' if speeds else '—'
        heading = self.clip_heading('road', 'GPS-Strecke')
        self.clip_stats.setText(f'{heading}: <b>{distance_label}</b><br>Dauer: {duration}'
                                f'<br>Ø Tempo: {average}<br>Max. Tempo: {maximum}')
        self.clip_stats.setToolTip('Strecke aus gültigen aufeinanderfolgenden GPS-Punkten; '
                                   'Abschnitte ohne GPS werden nicht mitgerechnet.')

    def change_speed_unit(self, unit):
        self.settings.setValue('telemetry/unit', unit)
        self.instruments.unit = unit
        self.instruments.rebuild()
        self.speedometer.update()
        self.update_clip_stats()
        if self.telemetry_tracks:
            self.update_telemetry(self.player.position())
        else:
            self.telemetry.setText(NO_TELEMETRY.replace('km/h', unit))

    def update_color_button(self, button, label, index):
        sample = QPixmap(14, 14)
        sample.fill(self.instruments.colors[index])
        button.setText(label)
        button.setIcon(QIcon(sample))
        button.setToolTip(f'Linienfarbe ändern: {label}')

    def choose_line_color(self, index, label, button):
        color = QColorDialog.getColor(self.instruments.colors[index], self, f'Linienfarbe: {label}')
        if color.isValid():
            self.settings.setValue(f'telemetry/color{index}', color.name())
            self.instruments.colors[index] = color
            self.update_color_button(button, label, index)
            self.instruments.update()

    def update_telemetry(self, value):
        if not self.telemetry_tracks:
            return
        samples = []
        for (times, rows), max_age in zip(self.telemetry_tracks, (500, 100)):
            index = bisect_right(times, value) - 1
            samples.append(rows[index] if index >= 0 and value - times[index] < max_age else {})
        gps, accel = samples
        speed = gps.get('speed_kmh')
        channels = accel.get('channels')
        self.instruments.speed = speed
        self.speedometer.update()
        self.instruments.update()
        unit = self.instruments.unit
        first = (f'— {unit} · Keine GPS-Geschwindigkeit' if speed is None
                 else f'{display_speed(speed, unit):.1f} {unit} · GPS')
        second = 'Keine Daten' if channels is None else ' / '.join(f'{v:+.3f}' for v in channels) + ' (Rohwerte)'
        speed_available, sensor_available = self.instruments.availability
        parts = []
        if speed_available:
            parts.append(first)
        if sensor_available:
            parts.append(f'G-Sensor · {second}')
        text = '   |   '.join(parts) + (' · Zeitzuordnung geschätzt' if parts else '')
        if text != self.telemetry.text():
            self.telemetry.setText(text)

    def configure_cast(self):
        if self.cast_dialog is None:
            from .cast_dialog import CastDialog
            self.cast_dialog = CastDialog(self)
        self.cast_dialog.show()
        self.cast_dialog.raise_()

    def configure_display(self):
        if self.display_setup is None:
            self.display_setup = DisplaySetup(self)
        self.display_setup.refresh()
        self.display_setup.show()
        self.display_setup.raise_()

    def active_video(self):
        return self.full.view if self.full and self.full.isVisible() else self.video

    def change_video_focus(self, checked):
        self.settings.setValue('display/videoFocus', checked)
        self.update_view_layout()

    def update_preview_visibility(self):
        local = self.external_screen is None or not self.photo_view.isHidden()
        self.preview_panel.setVisible(local)
        show_preview = local or not self.gps_dial_panel.isHidden() or not self.route.isHidden()
        self.preview_splitter.setVisible(show_preview)
        self.preview_section.setMaximumHeight(16777215 if show_preview else
                                              self.preview_section.sizeHint().height())

    def update_view_layout(self):
        local = self.external_screen is None
        self.video_focus.setEnabled(local)
        self.analysis_splitter.setVisible(not (local and self.video_focus.isChecked()))
        self.update_preview_visibility()

    def start_external_video(self, screen):
        if self.full and self.full.isVisible():
            self.full.close()
        self.external_screen = screen.name()
        self.full = Fullscreen(self, self.player, self.video, screen, external=True)
        self.full.finished.connect(self.external_video_closed)
        self.update_view_layout()

    def external_video_closed(self, *_):
        self.external_screen = None
        self.update_view_layout()
        self.audio.setDevice(QMediaDevices.defaultAudioOutput())
        if self.display_setup:
            self.display_setup.update_button()

    def stop_external_video(self):
        if self.external_screen is not None and self.full:
            self.full.close()

    def fullscreen(self):
        if self.full and self.full.isVisible():
            self.full.raise_()
            return
        self.full = Fullscreen(self, self.player, self.video, self.screen() or QApplication.primaryScreen())

    def closeEvent(self, event):
        if self.busy:
            QMessageBox.information(self, 'Verarbeitung läuft', 'Bitte den laufenden Vorgang abwarten.')
            event.ignore()
            return
        if self.cast_dialog:
            self.cast_dialog.disconnect()
        self.player.stop()
        if self.full:
            self.full.close()
        if self.project_lock:
            self.project_lock.close()
        self.preview_timer.stop()
        self.preview_worker.shutdown(wait=False, cancel_futures=True)
        self.executor.shutdown(wait=False)
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("DashCam Studio")
    app.setDesktopFileName("dashcam-studio")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("dashcam-studio.svg"))))
    app.setStyle('Fusion')
    window = Window()
    window.show()
    QTimer.singleShot(0, window.show_project_picker)
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
