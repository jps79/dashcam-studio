"""Opt-in online basemaps. Track and playback marker are drawn locally."""
from bisect import bisect_right
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QStandardPaths, Qt, QUrl, QTimer, QSettings
from PySide6.QtGui import QColor, QPainter, QPalette, QPen, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkDiskCache, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider, QStackedWidget, QVBoxLayout, QWidget

from .instruments import RouteView


def mercator(lat, lon):
    lat = math.radians(max(-85.05112878, min(85.05112878, lat)))
    return (lon + 180) / 360, (1 - math.asinh(math.tan(lat)) / math.pi) / 2


def tile_url(layer, z, x, y):
    if layer == 'osm':
        return f'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
    raise ValueError(f'Unbekannte Online-Karte: {layer}')


class TileCanvas(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.layer = 'local'
        self.points = []
        self.times = []
        self.position = 0
        self.zoom = 9
        self.center = (.5, .5)
        self.follow_percent = 50
        self.follow_timer = QTimer(self)
        self.follow_timer.setInterval(16)
        self.follow_timer.timeout.connect(self.follow_step)
        self.tiles = {}
        self.pending = {}
        self.failed = set()
        self.network = QNetworkAccessManager(self)
        cache = QNetworkDiskCache(self.network)
        directory = QStandardPaths.writableLocation(QStandardPaths.CacheLocation)
        cache.setCacheDirectory(str(Path(directory) / 'tiles'))
        cache.setMaximumCacheSize(128 * 1024 * 1024)
        self.network.setCache(cache)
        self.setMinimumHeight(100)

    def set_tracks(self, data=None):
        self.follow_timer.stop()
        self.position = 0
        rows = [row for row in (data or {}).get('gps', []) if row.get('fix')
                and 'latitude' in row and 'longitude' in row]
        self.times = [row['ms'] for row in rows]
        self.points = [mercator(row['latitude'], row['longitude']) for row in rows]
        if self.points:
            origin = self.points[0][0]
            self.points = [(origin + (x-origin+.5) % 1-.5, y) for x, y in self.points]
            xs, ys = zip(*self.points)
            self.center = ((min(xs)+max(xs))/2, (min(ys)+max(ys))/2)
            self.fit_zoom()
        self.update()

    def fit_zoom(self):
        if self.points:
            xs, ys = zip(*self.points)
            span = max(max(xs)-min(xs), max(ys)-min(ys), 1e-8)
            extent = max(64, min(self.width(), self.height()) - 36)
            self.zoom = min(self.max_zoom(), max(0, int(math.log2(extent / (256 * span)))))

    def max_zoom(self):
        return 18

    def set_layer(self, layer):
        self.layer = layer
        if layer == 'local':
            self.follow_timer.stop()
            for reply in tuple(self.pending.values()):
                reply.abort()
        else:
            self.failed.clear()
            self.fit_zoom()
        self.update()

    def marker_index(self):
        i = bisect_right(self.times, self.position) - 1
        return i if i >= 0 and self.position - self.times[i] < 500 else None

    def set_position(self, value):
        self.position = value
        self.check_follow()
        self.update()

    def check_follow(self):
        index = self.marker_index()
        if self.layer == 'local' or index is None:
            return
        x, y = self.points[index]
        world = 256 * (1 << self.zoom)
        margin = .5 - self.follow_percent / 100
        if (abs(x - self.center[0]) * world > self.width() * margin
                or abs(y - self.center[1]) * world > self.height() * margin):
            if not self.follow_timer.isActive():
                self.follow_timer.start()

    def follow_step(self):
        index = self.marker_index()
        if index is None or self.layer == 'local':
            self.follow_timer.stop()
            return
        x, y = self.points[index]
        cx, cy = self.center
        dx, dy = x - cx, y - cy
        self.center = cx + .09 * dx, cy + .09 * dy
        if max(abs(dx), abs(dy)) * 256 * (1 << self.zoom) < 1:
            self.follow_timer.stop()
        self.update()

    def visible_tiles(self):
        count = 1 << self.zoom
        world = 256 * count
        left = self.center[0] * world - self.width() / 2
        top = self.center[1] * world - self.height() / 2
        for y in range(max(0, math.floor(top/256)), min(count, math.ceil((top+self.height())/256))):
            for x in range(math.floor(left/256), math.ceil((left+self.width())/256)):
                yield (self.layer, self.zoom, x % count, y), QRectF(x*256-left, y*256-top, 256, 256)

    def zoom_by(self, amount):
        index = self.marker_index()
        old = self.zoom
        self.zoom = max(0, min(self.max_zoom(), old + amount))
        if index is not None and self.zoom > old:
            x, y = self.points[index]
            factor = 2 ** (old - self.zoom)
            self.center = (x + (self.center[0] - x) * factor,
                           y + (self.center[1] - y) * factor)
        self.check_follow()
        self.update()

    def request_tile(self, key):
        if key in self.pending or key in self.failed or len(self.pending) >= 12:
            return
        layer, z, x, y = key
        request = QNetworkRequest(QUrl(tile_url(layer, z, x, y)))
        request.setRawHeader(b'User-Agent', b'DashCamStudio/0.1 (+https://github.com/jps79/dashcam-studio)')
        request.setTransferTimeout(10000)
        reply = self.network.get(request)
        self.pending[key] = reply
        reply.finished.connect(lambda: self.finish_tile(key, reply))

    def finish_tile(self, key, reply):
        self.pending.pop(key, None)
        pixmap = QPixmap()
        if reply.error() == QNetworkReply.NoError and pixmap.loadFromData(reply.readAll()):
            if len(self.tiles) >= 160:
                self.tiles.pop(next(iter(self.tiles)))
            self.tiles[key] = pixmap
        elif reply.error() != QNetworkReply.OperationCanceledError:
            self.failed.add(key)
        reply.deleteLater()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().color(QPalette.Base))
        p.setPen(self.palette().color(QPalette.Text))
        if self.layer == 'local' or not self.points:
            p.drawText(self.rect(), Qt.AlignCenter, 'Keine GPS-Daten')
            return
        count = 1 << self.zoom
        world = count * 256
        left = self.center[0] * world - self.width() / 2
        top = self.center[1] * world - self.height() / 2
        for key, target in self.visible_tiles():
            if key in self.tiles:
                tile = self.tiles[key]
                p.drawPixmap(target, tile, QRectF(tile.rect()))
            elif key in self.failed:
                p.drawText(target.intersected(QRectF(self.rect())), Qt.AlignCenter, 'Bild nicht verfügbar')
            else:
                self.request_tile(key)
        p.setRenderHint(QPainter.Antialiasing)
        points = [QPointF(x*world-left, y*world-top) for x, y in self.points]
        p.setPen(QPen(QColor('#1679db'), 3))
        for i in range(1, len(points)):
            if self.times[i] - self.times[i-1] <= 500:
                p.drawLine(points[i-1], points[i])
        i = bisect_right(self.times, self.position) - 1
        if i >= 0 and self.position - self.times[i] < 500:
            p.setPen(QPen(Qt.white, 2))
            p.setBrush(QColor('#ee3845'))
            p.drawEllipse(points[i], 5, 5)


class MapPanel(QWidget):
    def __init__(self, settings=None):
        super().__init__()
        self.setMinimumWidth(175)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.layers = QComboBox()
        self.layers.setToolTip('Online-Karten laden Bildkacheln für den sichtbaren GPS-Bildausschnitt.')
        for title, value in [('GPS-Spur (offline)', 'local'), ('Straßenkarte (OSM)', 'osm')]:
            self.layers.addItem(title, value)
        controls.addWidget(self.layers, 1)
        self.stack = QStackedWidget()
        self.local = RouteView()
        self.online = TileCanvas()
        self.stack.addWidget(self.local)
        self.stack.addWidget(self.online)
        layout.addWidget(self.stack, 1)
        self.attribution = QLabel()
        self.attribution.setWordWrap(True)
        self.attribution.setOpenExternalLinks(True)
        layout.addWidget(self.attribution)
        self.settings = settings if settings is not None else QSettings('DashCam Studio', 'DashCam Studio')
        follow = QHBoxLayout()
        self.follow_label = QLabel()
        self.follow_slider = QSlider(Qt.Horizontal)
        self.follow_slider.setRange(10, 50)
        self.follow_slider.setToolTip("Abstand zum Kartenrand vor dem Nachführen")
        self.follow_slider.setAccessibleName('Nachlauf · Abstand zum Rand in Prozent')
        self.follow_slider.setValue(self.settings.value('map/follow_percent', 50, type=int))
        follow.addWidget(self.follow_label)
        follow.addWidget(self.follow_slider, 1)
        layout.addLayout(follow)
        self.follow_slider.valueChanged.connect(self.change_follow)
        self.change_follow(self.follow_slider.value(), remember=False)
        self.zoom_buttons = []
        for label, amount in [('−', -1), ('+', 1)]:
            button = QPushButton(label)
            button.setToolTip("Karte verkleinern" if amount < 0 else "Karte vergrößern")
            button.setFixedWidth(24)
            button.clicked.connect(lambda checked=False, step=amount: self.online.zoom_by(step))
            controls.addWidget(button)
            self.zoom_buttons.append(button)
        self.layers.setCurrentIndex(self.layers.findData("osm"))
        self.layers.currentIndexChanged.connect(self.change_layer)
        self.change_layer()

    def change_layer(self):
        layer = self.layers.currentData()
        self.online.set_layer(layer)
        self.stack.setCurrentIndex(int(layer == 'osm'))
        for button in self.zoom_buttons:
            button.setVisible(layer == 'osm')
        self.attribution.setVisible(layer == 'osm')
        self.update_attribution()

    def change_follow(self, value, *, remember=True):
        self.follow_label.setText(f'Nachlauf: {value} %')
        self.online.follow_percent = value
        self.online.follow_timer.stop()
        self.online.check_follow()
        if remember:
            self.settings.setValue('map/follow_percent', value)

    def update_attribution(self):
        layer = self.layers.currentData()
        self.attribution.setText(
            '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap-Mitwirkende</a>'
            if layer == 'osm' else '')

    def set_tracks(self, data=None):
        self.local.set_tracks(data)
        self.online.set_tracks(data)

    def set_position(self, value):
        self.local.position = value
        self.online.set_position(value)
        self.stack.currentWidget().update()
