"""Playback instruments; GPS and uncalibrated sensor channels use separate scales."""
import math
from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPalette, QTransform
from PySide6.QtWidgets import QWidget

DEFAULT_COLORS = ('#1683c4', '#e34955', '#2c9b4d', '#a65ee2')


def display_speed(kmh, unit):
    return kmh / 1.609344 if unit == 'mph' else kmh


def dial_limit_kmh(peak):
    return max(200, math.ceil(peak / 50) * 50)


def telemetry_availability(data):
    return (any(row.get('speed_kmh') is not None for row in data.get('gps', [])),
            any(row.get('channels') for row in data.get('acceleration', [])))


class Instruments(QWidget):
    def __init__(self):
        super().__init__()
        self.colors = [QColor(c) for c in DEFAULT_COLORS]
        self.unit = 'km/h'
        self.duration = self.position = 0
        self.speed = None
        self.data = {}
        self.availability = (False, False)
        self.paths = []
        self.visible_channels = [True] * 4
        self.dial_limit = 200
        self.speed_limit = 120
        self.sensor_limit = 1

    def set_tracks(self, data=None, duration=0):
        self.data = data or {}
        self.duration = duration
        self.availability = telemetry_availability(self.data)
        self.setMinimumHeight(52 * sum(self.availability))
        self.position = 0
        self.speed = None
        self.rebuild()

    def rebuild(self):
        samples = self.data.get('gps', [])
        self.dial_limit = dial_limit_kmh(max((r['speed_kmh'] for r in samples
                                              if r.get('speed_kmh') is not None), default=0))
        gps = [(r['ms'], display_speed(r['speed_kmh'], self.unit)
                if r.get('speed_kmh') is not None else None) for r in samples]
        accel = self.data.get('acceleration', [])
        step = 20
        biggest = max((v for _, v in gps if v is not None), default=0)
        self.speed_limit = max(60, math.ceil(biggest / step) * step)
        self.sensor_limit = max(1, max((abs(v) for r in accel for v in r['channels']), default=0))
        self.paths = [self.make_path(gps, self.speed_limit, 0, 500)]
        for channel in range(3):
            self.paths.append(self.make_path([(r['ms'], r['channels'][channel]) for r in accel],
                                             self.sensor_limit * 2, .5, 100))
        self.update()

    def make_path(self, samples, scale, zero, interval):
        path = QPainterPath()
        previous = None
        for ms, value in samples:
            if value is None or not self.duration:
                previous = None
                continue
            x, y = ms / self.duration, 1 - zero - value / scale
            if previous is None or ms - previous > interval:
                path.moveTo(x, y)
                path.lineTo(x + .001, y)
            else:
                path.lineTo(x, y)
            previous = ms
        return path

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        palette = self.palette()
        text = palette.color(QPalette.Text)
        p.fillRect(self.rect(), palette.color(QPalette.Base))
        width = self.width() - 16
        if width < 20:
            return
        band = self.height() // max(1, sum(self.availability))
        top = 0
        for available_data, title, indices, scale in (
            (self.availability[0], f'GPS-Geschwindigkeit · {self.unit}', (0,), f'0–{self.speed_limit}'),
            (self.availability[1], 'G-Sensor · Rohwerte', (1, 2, 3), f'±{self.sensor_limit:.2f}'),
        ):
            if not available_data:
                continue
            rect = QRectF(8, top + 24, width, max(1, band - 30))
            p.setPen(text)
            p.drawText(8, top + 17, title + f'  ({scale})' if any(
                i < len(self.paths) and not self.paths[i].isEmpty() for i in indices) else title)
            p.setPen(palette.color(QPalette.Mid))
            p.drawRect(rect)
            p.save()
            p.setClipRect(rect.adjusted(0, -1, 0, 1))
            transform = QTransform().translate(rect.x(), rect.y()).scale(rect.width(), rect.height())
            available = False
            for i in indices:
                if self.visible_channels[i] and i < len(self.paths) and not self.paths[i].isEmpty():
                    available = True
                    p.setPen(QPen(self.colors[i], 1.6))
                    p.drawPath(transform.map(self.paths[i]))
            if available and self.duration:
                x = rect.left() + rect.width() * min(1, self.position / self.duration)
                p.setPen(QPen(text, 1, Qt.DashLine))
                p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            elif not available:
                p.setPen(text)
                p.drawText(rect, Qt.AlignCenter, 'Keine Daten')
            p.restore()
            top += band

class Speedometer(QWidget):
    def __init__(self, instruments):
        super().__init__()
        self.instruments = instruments
        self.setMinimumSize(175, 160)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        palette = self.palette()
        p.fillRect(self.rect(), palette.color(QPalette.Base))
        p.setPen(palette.color(QPalette.Text))
        p.drawText(10, 20, 'Geschwindigkeit (GPS)')
        data = self.instruments
        radius = min((self.width() - 24) / 2, (self.height() - 38) / 2)
        center = QPointF(self.width() / 2, (self.height() + 24) / 2)
        dial = QRectF(center.x()-radius, center.y()-radius, radius*2, radius*2)
        p.setPen(QPen(palette.color(QPalette.Mid), 3))
        p.drawEllipse(dial)
        limit = data.dial_limit
        red_sweep = round(270 * (limit - 130) / limit * 16)
        band = dial.adjusted(7, 7, -7, -7)
        p.setPen(QPen(QColor('#234b79'), 8))
        p.drawArc(band, 225 * 16, -(270 * 16 - red_sweep))
        p.setPen(QPen(QColor('#962c39'), 8))
        p.drawArc(band, -45 * 16 + red_sweep, -red_sweep)
        major_step = max(20, math.ceil(limit / 200) * 10)
        ticks = sorted(set(range(0, limit, major_step // 2)) | {limit})
        for kmh in ticks:
            angle = math.radians(225 - kmh * 270 / limit)
            direction = QPointF(math.cos(angle), -math.sin(angle))
            major = kmh % major_step == 0 or kmh == limit
            color = QColor('#ff5361') if kmh > 130 else palette.color(QPalette.Text)
            p.setPen(QPen(color, 2 if major else 1))
            p.drawLine(center + direction*(radius-4), center + direction*(radius-(13 if major else 8)))
            if major:
                point = center + direction*(radius-23)
                p.drawText(QRectF(point.x()-18, point.y()-9, 36, 18), Qt.AlignCenter,
                           str(round(display_speed(kmh, data.unit))))
        speed = None if data.speed is None else display_speed(data.speed, data.unit)
        if speed is not None:
            angle = math.radians(225 - 270 * min(1, data.speed / limit))
            p.setPen(QPen(QColor('#ed4352'), 4))
            p.drawLine(center, center + QPointF(math.cos(angle), -math.sin(angle))*(radius-16))
        p.setPen(palette.color(QPalette.Text))
        font = p.font()
        font.setBold(True)
        font.setPixelSize(max(16, int(radius*.29)))
        p.setFont(font)
        p.drawText(QRectF(center.x()-radius, center.y()+radius*.20, radius*2, radius*.42),
                   Qt.AlignCenter, '—' if speed is None else f'{speed:.0f}')
        font.setPixelSize(12)
        p.setFont(font)
        p.drawText(QRectF(center.x()-radius, center.y()+radius*.60, radius*2, 20), Qt.AlignCenter, data.unit)


class RouteView(QWidget):
    """Local GPS geometry only; no network or basemap requests."""
    def __init__(self):
        super().__init__()
        self.setMinimumSize(175, 160)
        self.projected = []
        self.times = []
        self.position = 0

    def set_tracks(self, data=None):
        rows = (data or {}).get('gps', [])
        fixes = [r for r in rows if r.get('fix') and 'latitude' in r and 'longitude' in r]
        self.times = [r['ms'] for r in fixes]
        if fixes:
            lat = fixes[0]['latitude']
            lon = fixes[0]['longitude']
            scale = math.cos(math.radians(lat))
            self.projected = [QPointF(((r['longitude']-lon+180)%360-180)*scale, lat-r['latitude'])
                              for r in fixes]
        else:
            self.projected = []
        self.update()

    def paintEvent(self, event):
        from bisect import bisect_right
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        palette = self.palette()
        p.fillRect(self.rect(), palette.color(QPalette.Base))
        p.setPen(palette.color(QPalette.Text))
        p.drawText(10, 20, 'GPS-Spur · ohne Karte')
        if not self.projected:
            p.drawText(self.rect(), Qt.AlignCenter, 'Keine GPS-Daten')
            return
        rect = QRectF(self.rect()).adjusted(14, 34, -14, -16)
        xs = [v.x() for v in self.projected]
        ys = [v.y() for v in self.projected]
        cx, cy = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
        scale = min(rect.width()/max(max(xs)-min(xs), 1e-8),
                    rect.height()/max(max(ys)-min(ys), 1e-8))
        points = [rect.center()+QPointF((q.x()-cx)*scale, (q.y()-cy)*scale) for q in self.projected]
        p.setPen(QPen(palette.color(QPalette.Mid), 1))
        p.drawRect(rect)
        p.setPen(QPen(QColor('#228bd1'), 3))
        for i in range(1, len(points)):
            if self.times[i]-self.times[i-1] <= 500:
                p.drawLine(points[i-1], points[i])
        p.setBrush(QColor('#228bd1'))
        p.drawEllipse(points[0], 3, 3)
        i = bisect_right(self.times, self.position)-1
        if i >= 0 and self.position-self.times[i] < 500:
            p.setPen(palette.color(QPalette.Text))
            p.setBrush(QColor('#ed4352'))
            p.drawEllipse(points[i], 5, 5)


def recorded_distance_km(rows):
    """Sum consecutive valid GPS segments; never bridge missing measurements."""
    distance = 0.0
    segments = 0
    previous = None
    for row in rows:
        if not row.get('fix') or row.get('latitude') is None or row.get('longitude') is None:
            previous = None
            continue
        if previous is not None and 0 < row['ms'] - previous['ms'] <= 500:
            lat1, lat2 = map(math.radians, (previous['latitude'], row['latitude']))
            dlon = math.radians(row['longitude'] - previous['longitude'])
            a = math.sin((lat2 - lat1) / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2)**2
            distance += 12742 * math.asin(math.sqrt(min(1, max(0, a))))
            segments += 1
        previous = row
    return distance if segments else None
