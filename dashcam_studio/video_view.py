"""Render decoded frames independently of the playback controls."""
import subprocess

from PySide6.QtCore import QPointF, QRectF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, qRgb
from PySide6.QtMultimedia import QVideoSink, QVideoFrame
from PySide6.QtWidgets import QInputDialog, QMenu, QWidget


def first_video_frame(path):
    try:
        result = subprocess.run(
            ['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path), '-map', '0:v:0',
             '-frames:v', '1', '-vf', "scale='min(1280,iw)':-2",
             '-c:v', 'png', '-f', 'image2pipe', 'pipe:1'],
            capture_output=True, timeout=10)
        return result.stdout if result.returncode == 0 else b''
    except (OSError, subprocess.TimeoutExpired):
        return b''


class VideoView(QWidget):
    cropChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode = 'Farbe'
        self.levels = (0, 255)
        self.compare = False
        self.filtered_key = None
        self.filtered = QImage()
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip('Mausrad zum Zoomen · Ziehen zum Verschieben · Rechtsklick für Bildansichten')
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self.receive_frame)
        self.image = QImage()
        self.reset_zoom()
        self.drag = None
        self.frame_ms = None
        self.setMinimumSize(150, 100)

    @Slot(QVideoFrame)
    def receive_frame(self, frame):
        if frame.isValid():
            image = frame.toImage()
            if not image.isNull():
                self.image = image
                self.frame_ms = frame.startTime() // 1000 if frame.startTime() >= 0 else None
                self.update()

    def show_first_frame(self, data):
        image = QImage.fromData(data)
        if not image.isNull():
            self.image = image
            self.frame_ms = 0
            self.update()

    def clear(self):
        self.image = QImage()
        self.frame_ms = None
        self.reset_zoom()

    def reset_zoom(self):
        self.crop = QRectF(0, 0, 1, 1)
        self.cropChanged.emit()
        self.update()

    def copy_view(self, other):
        self.mode, self.levels = other.mode, other.levels
        self.image = other.image
        self.frame_ms = other.frame_ms
        self.crop = QRectF(other.crop)
        self.update()

    def crop_tuple(self):
        return self.crop.getRect()

    def destination(self):
        if self.image.isNull():
            return QRectF()
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        width, height = self.image.width() * scale, self.image.height() * scale
        return QRectF((self.width()-width)/2, (self.height()-height)/2, width, height)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.black)
        if not self.image.isNull():
            w, h = self.image.width(), self.image.height()
            c = self.crop
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            source = QRectF(c.x()*w, c.y()*h, c.width()*w, c.height()*h)
            target = self.destination()
            if self.mode == 'Farbe' or self.compare:
                painter.drawImage(target, self.image, source)
                return
            rect = source.toAlignedRect().intersected(self.image.rect())
            key = (self.image.cacheKey(), rect, self.mode, self.levels)
            if key != self.filtered_key:
                self.filtered = self.process_crop(rect)
                self.filtered_key = key
            painter.drawImage(target, self.filtered, source.translated(-rect.x(), -rect.y()))
            if self.mode == 'Falschfarben':
                self.draw_legend(painter, target)

    def palette(self):
        low, high = self.levels
        stops = [(35, 12, 72), (45, 80, 145), (28, 145, 135), (145, 204, 82), (255, 241, 95)]
        colors = []
        for value in range(256):
            pos = min(1, max(0, (value-low)/(high-low))) * (len(stops)-1)
            i = min(int(pos), len(stops)-2)
            colors.append(qRgb(*(round(a+(b-a)*(pos-i)) for a, b in zip(stops[i], stops[i+1]))))
        return colors

    def process_crop(self, rect):
        gray = self.image.copy(rect).convertToFormat(QImage.Format_Grayscale8)
        if self.mode == 'Falschfarben':
            gray.reinterpretAsFormat(QImage.Format_Indexed8)
            gray.setColorTable(self.palette())
            return gray

        # A neutral gray detail mask leaves flat areas unchanged in hard-light blending.
        base = gray.convertToFormat(QImage.Format_RGB32)
        surround = gray.scaled(max(1, gray.width()//16), max(1, gray.height()//16),
                               Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        surround.invertPixels()
        mask = base.copy()
        with QPainter(mask) as brush:
            brush.setRenderHint(QPainter.SmoothPixmapTransform)
            brush.setOpacity(0.5)
            brush.drawImage(mask.rect(), surround)
        with QPainter(base) as brush:
            brush.setCompositionMode(QPainter.CompositionMode_HardLight)
            brush.setOpacity(0.55)
            brush.drawImage(0, 0, mask)
        return base

    def draw_legend(self, painter, target):
        box = QRectF(target.left()+6, target.bottom()-26, 118, 20)
        painter.fillRect(box, QColor(0, 0, 0, 190))
        gradient = QLinearGradient(box.left()+28, 0, box.right()-28, 0)
        low, high = self.levels
        table = self.filtered.colorTable()
        for i in range(5):
            gradient.setColorAt(i/4, QColor.fromRgb(table[round(low+(high-low)*i/4)]))
        painter.fillRect(box.adjusted(28, 6, -28, -6), gradient)
        painter.setPen(Qt.white)
        painter.drawText(box.adjusted(2, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, str(low))
        painter.drawText(box.adjusted(0, 0, -2, 0), Qt.AlignRight | Qt.AlignVCenter, str(high))

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.addSection('Bildansicht')
        modes = {}
        for mode in ('Farbe', 'Schwarzweiß mit lokalem Kontrast', 'Falschfarben'):
            action = menu.addAction(mode)
            action.setCheckable(True)
            action.setChecked(self.mode == mode)
            modes[action] = mode
        ranges = menu.addMenu('Falschfarben · Helligkeitsbereich')
        presets = {}
        for label, levels in [('Gesamt (0–255)', (0, 255)), ('Schatten (0–100)', (0, 100)),
                              ('Lichter (155–255)', (155, 255))]:
            action = ranges.addAction(label)
            action.setCheckable(True)
            action.setChecked(levels == self.levels)
            presets[action] = levels
        custom = ranges.addAction('Grenzen einstellen …')
        menu.addSection('V halten zum Farbvergleich')
        selected = menu.exec(event.globalPos())
        if selected in modes:
            self.mode = modes[selected]
        elif selected in presets:
            self.levels = presets[selected]
            self.mode = 'Falschfarben'
        elif selected == custom:
            low, ok = QInputDialog.getInt(self, 'Falschfarben', 'Untere Grenze', self.levels[0], 0, 254)
            if not ok:
                return
            high, ok = QInputDialog.getInt(self, 'Falschfarben', 'Obere Grenze',
                                           max(low+1, self.levels[1]), low+1, 255)
            if not ok:
                return
            self.levels = (low, high)
            self.mode = 'Falschfarben'
        self.setFocus()
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_V and event.modifiers() == Qt.NoModifier:
            self.compare = True
            self.update()
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_V and not event.isAutoRepeat():
            self.compare = False
            self.update()
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self.compare = False
        self.update()
        super().focusOutEvent(event)

    def move_crop(self, x, y, size):
        self.crop = QRectF(min(1-size, max(0, x)), min(1-size, max(0, y)), size, size)
        self.cropChanged.emit()
        self.update()

    def wheelEvent(self, event):
        target = self.destination()
        if not target.contains(event.position()) or not event.angleDelta().y():
            event.ignore()
            return
        x = (event.position().x()-target.x())/target.width()
        y = (event.position().y()-target.y())/target.height()
        old = self.crop.width()
        size = min(1, max(.1, old * 1.2**(-event.angleDelta().y()/120)))
        self.move_crop(self.crop.x()+x*(old-size), self.crop.y()+y*(old-size), size)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.destination().contains(event.position()):
            self.drag = QPointF(event.position())

    def mouseMoveEvent(self, event):
        target = self.destination()
        if self.drag is not None and not target.isEmpty():
            delta = event.position() - self.drag
            self.drag = QPointF(event.position())
            size = self.crop.width()
            self.move_crop(self.crop.x()-delta.x()*size/target.width(),
                           self.crop.y()-delta.y()*size/target.height(), size)

    def mouseReleaseEvent(self, event):
        self.drag = None

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.reset_zoom()
