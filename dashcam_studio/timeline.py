"""Filmstrip with a single time-to-pixel mapping for painting and seeking."""
from PySide6.QtCore import Qt, Signal, QRectF
from PySide6.QtGui import QPainter, QPixmap, QPen, QPalette, QColor
from PySide6.QtWidgets import QWidget


def timestamp(ms):
    seconds, millis = divmod(max(0, int(ms)), 1000)
    minutes, seconds = divmod(seconds, 60)
    return f'{minutes:02}:{seconds:02}.{millis:03}'


class Filmstrip(QWidget):
    seekRequested = Signal(int)
    cutDragged = Signal(int, int)
    cutCommitted = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.frames = []
        self.cut = None
        self.drag_handle = None
        self.duration = 0
        self.position = 0
        self.setMinimumHeight(36)
        self.setMouseTracking(True)

    def set_media(self, paths=(), duration=0):
        self.cut = None
        self.frames = [QPixmap(path) for path in paths]
        self.duration = duration
        self.position = 0
        self.update()

    def set_cut(self, start, end):
        self.cut = start, end
        self.update()

    def set_position(self, value):
        self.position = max(0, min(value, self.duration))
        self.update()

    def time_at(self, x):
        return round(max(0, min(x / max(1, self.width() - 1), 1)) * self.duration)

    def marker_box(self, ms):
        marker = round(max(0, min(1, ms / self.duration)) * (self.width() - 1))
        return marker, min(max(marker - 16, 0), max(0, self.width() - 34))

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or not self.duration:
            return
        if self.cut and event.position().y() < 20:
            x = event.position().x()
            for handle, ms in enumerate(self.cut):
                _, box = self.marker_box(ms)
                if box <= x <= box + 34:
                    self.drag_handle = handle
                    return
        self.seekRequested.emit(self.time_at(event.position().x()))

    def mouseMoveEvent(self, event):
        value = self.time_at(event.position().x())
        self.setToolTip(timestamp(value))
        if event.buttons() & Qt.LeftButton and self.duration:
            if self.drag_handle is None:
                self.seekRequested.emit(value)
            else:
                self.cutDragged.emit(self.drag_handle, value)

    def mouseReleaseEvent(self, event):
        if self.drag_handle is not None:
            self.drag_handle = None
            self.cutCommitted.emit()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().color(QPalette.Base))
        if not self.frames or not self.duration:
            return
        height = self.height()
        first = self.frames[0]
        aspect = first.width() / first.height() if first.height() else 16 / 9
        count = min(len(self.frames), max(1, round(self.width() / (height * aspect))))
        width = self.width() / count
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        active = min(count - 1, int(self.position / self.duration * count))
        for index in range(count):
            frame_index = index * len(self.frames) // count
            frame = self.frames[frame_index]
            rect = QRectF(index * width, 0, width, height)
            if not frame.isNull():
                source = QRectF(frame.rect())
                visible = QRectF(rect)
                visible.setSize(rect.size().scaled(source.size(), Qt.KeepAspectRatio))
                visible.moveCenter(source.center())
                painter.drawPixmap(rect, frame, visible)
            label = timestamp(frame_index * self.duration / len(self.frames))
            label_width = painter.fontMetrics().horizontalAdvance(label) + 6
            label_height = painter.fontMetrics().height()
            if width >= label_width:
                box = QRectF(rect.left(), rect.bottom() - label_height, label_width, label_height)
                painter.fillRect(box, QColor(0, 0, 0, 175))
                painter.setPen(Qt.white)
                painter.drawText(box, Qt.AlignCenter, label)
            if index == active:
                painter.setPen(QPen(self.palette().color(QPalette.Highlight), 2))
                painter.drawRect(rect.adjusted(1, 1, -1, -1))
        if self.cut is not None:
            for name, ms, color in zip(('IN', 'OUT'), self.cut, ('#148342', '#c63746')):
                marker, box = self.marker_box(ms)
                painter.setPen(QPen(QColor(color), 2))
                painter.drawLine(marker, 0, marker, height)
                painter.fillRect(box, 0, 34, 19, QColor(color))
                painter.setPen(Qt.white)
                painter.drawText(QRectF(box, 0, 34, 19), Qt.AlignCenter, name)
        x = self.position / self.duration * (self.width() - 1)
        painter.setPen(QPen(self.palette().color(QPalette.Text), 3))
        painter.drawLine(round(x), 0, round(x), self.height())
