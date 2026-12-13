"""Waveform preview and export audio range helpers."""
from array import array
import subprocess
import sys

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QWidget


def waveform(path, duration):
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path),
                             '-map', '0:a:0', '-ac', '1', '-ar', '2000',
                             '-t', str(duration/1000), '-f', 's16le', 'pipe:1'],
                            capture_output=True, timeout=60)
    if result.returncode or not result.stdout:
        return []
    samples = array('h')
    samples.frombytes(result.stdout)
    if sys.byteorder != 'little':
        samples.byteswap()
    width = max(1, (duration * 2 + 599) // 600)
    return [max(map(abs, samples[i:i+width]), default=0) / 32768
            for i in range(0, duration * 2, width)]


class AudioTimeline(QWidget):
    rangeSelected = Signal(int, int)
    seekRequested = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(28)
        self.setToolTip('Klicken: springen · Ziehen: Bereich zum Stummschalten markieren')
        self.reset()

    def reset(self, peaks=(), duration=0):
        self.peaks, self.duration, self.position = peaks, duration, 0
        self.start = self.end = None
        self.ranges = []
        self.selected_range = -1
        self.update()

    def select_range(self, index):
        self.selected_range = index
        self.update()

    def time_at(self, x):
        return round(max(0, min(1, x / max(1, self.width()-1))) * self.duration)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.duration:
            self.start = self.end = self.time_at(event.position().x())
            self.update()

    def mouseMoveEvent(self, event):
        if self.start is not None and event.buttons() & Qt.LeftButton:
            self.end = self.time_at(event.position().x())
            self.update()

    def mouseReleaseEvent(self, event):
        if self.start is not None and event.button() == Qt.LeftButton:
            end = self.time_at(event.position().x())
            if end != self.start:
                self.rangeSelected.emit(*sorted((self.start, end)))
            else:
                self.seekRequested.emit(end)
            self.start = self.end = None
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().color(QPalette.Base))
        p.setPen(self.palette().color(QPalette.Text))
        if not self.peaks or not self.duration:
            p.drawText(self.rect(), Qt.AlignCenter, 'Keine Audio-Wellenform')
            return
        scale = (self.width()-1) / self.duration
        ranges = list(self.ranges)
        if self.start is not None:
            ranges.append(sorted((self.start, self.end)))
        for index, (a, b) in enumerate(ranges):
            if index != self.selected_range:
                p.fillRect(QRectF(a*scale, 0, (b-a)*scale, self.height()), QColor(230, 84, 67, 100))
        if 0 <= self.selected_range < len(self.ranges):
            a, b = self.ranges[self.selected_range]
            area = QRectF(a*scale, 0, max(2, (b-a)*scale), self.height()-1)
            p.fillRect(area, QColor(255, 185, 45, 160))
            p.setPen(QColor('#ffb52e'))
            p.drawRect(area)
        p.setPen(self.palette().color(QPalette.Highlight))
        middle = self.height()/2
        for i, peak in enumerate(self.peaks):
            x = i * self.width()/len(self.peaks)
            h = peak * (middle-2)
            p.drawLine(QPointF(x, middle-h), QPointF(x, middle+h))
        p.setPen(self.palette().color(QPalette.Text))
        x = self.position * scale
        p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
