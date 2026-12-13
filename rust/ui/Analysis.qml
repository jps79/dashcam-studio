import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: panel
    required property var peaks
    required property var ranges
    signal mute(int start, int end)
    signal unmute(int index)
    required property var frames
    required property var tracks
    required property real duration
    required property real position
    required property real markIn
    required property real markOut
    signal marks(real start, real end)
    signal seek(real ms)
    spacing: 3
    RowLayout {
        Label {
            text: "Zeitverlauf"
            Layout.fillWidth: true
        }
        ComboBox {
            id: size
            model: ["Klein", "Mittel", "Groß"]
            currentIndex: 1
        }
    }
    Item {
        id: strip
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min([44, 92, 160][size.currentIndex], Math.max(38, panel.height * .38))
        Row {
            anchors.fill: parent
            Repeater {
                model: panel.frames
                Item {
                    required property string modelData
                    required property int index
                    width: strip.width / panel.frames.length
                    height: strip.height
                    Image {
                        anchors.fill: parent
                        fillMode: Image.PreserveAspectCrop
                        source: modelData
                        asynchronous: true
                    }
                    Text {
                        anchors.bottom: parent.bottom
                        text: (index * panel.duration / panel.frames.length / 1000).toFixed(1) + " s"
                        color: "white"
                        style: Text.Outline
                        styleColor: "black"
                        visible: width < parent.width
                    }
                }
            }
        }
        Repeater {
            model: [panel.markIn, panel.markOut, panel.position]
            Rectangle {
                required property real modelData
                required property int index
                x: Math.max(0, Math.min(strip.width - 2, modelData / Math.max(1, panel.duration) * strip.width))
                width: 2
                height: strip.height
                color: ["#20a660", "#dc4654", "#ffd950"][index]
            }
        }
        MouseArea {
            anchors.fill: parent
            onPressed: e => panel.seek(e.x / width * panel.duration)
            onPositionChanged: e => {
                if (pressed)
                    panel.seek(Math.max(0, Math.min(1, e.x / width)) * panel.duration);
            }
        }
        Repeater {
            model: [panel.markIn, panel.markOut]
            Rectangle {
                id: mark
                required property int index
                required property real modelData
                property real draggingMs: -1
                width: 30
                height: 18
                visible: panel.duration > 0
                x: Math.min(strip.width - width, Math.max(0, (draggingMs >= 0 ? draggingMs : modelData) / Math.max(1, panel.duration) * strip.width - width / 2))
                color: index === 0 ? "#148342" : "#c63746"
                Text {
                    anchors.centerIn: parent
                    color: "white"
                    text: mark.index === 0 ? "IN" : "OUT"
                }
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.SizeHorCursor
                    onPressed: mark.draggingMs = mark.modelData
                    onPositionChanged: e => {
                        if (!pressed)
                            return;
                        const t = Math.round(mapToItem(strip, e.x, 0).x / strip.width * panel.duration);
                        mark.draggingMs = mark.index === 0 ? Math.max(0, Math.min(t, panel.markOut - 1)) : Math.min(panel.duration, Math.max(panel.markIn + 1, t));
                    }
                    onReleased: {
                        const t = mark.draggingMs;
                        mark.draggingMs = -1;
                        panel.marks(mark.index === 0 ? t : panel.markIn, mark.index === 1 ? t : panel.markOut);
                    }
                    onCanceled: mark.draggingMs = -1
                }
            }
        }
    }
    Canvas {
        id: wave
        visible: panel.peaks.length > 0
        Layout.fillWidth: true
        Layout.preferredHeight: Math.max(28, Math.min(80, panel.height * .15))
        property real begin: -1
        property real finish: -1
        onBeginChanged: requestPaint()
        onFinishChanged: requestPaint()
        Connections {
            target: panel
            function onPeaksChanged() {
                wave.requestPaint();
            }
            function onRangesChanged() {
                wave.requestPaint();
            }
            function onPositionChanged() {
                wave.requestPaint();
            }
        }
        onPaint: {
            const c = getContext("2d");
            c.reset();
            c.fillStyle = "#151b24";
            c.fillRect(0, 0, width, height);
            c.fillStyle = "#894843";
            for (let r of panel.ranges)
                c.fillRect(r[0] / panel.duration * width, 0, (r[1] - r[0]) / panel.duration * width, height);
            if (begin >= 0) {
                c.fillStyle = "#956c3e";
                c.fillRect(begin, 0, finish - begin, height);
            }
            c.fillStyle = "#55aadd";
            for (let i = 0; i < panel.peaks.length; i++) {
                let h = panel.peaks[i] * height;
                c.fillRect(i / panel.peaks.length * width, (height - h) / 2, 1, Math.max(1, h));
            }
            c.fillStyle = "white";
            c.fillRect(panel.position / Math.max(1, panel.duration) * width, 0, 1, height);
        }
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            onPressed: e => {
                if (e.button === Qt.RightButton) {
                    let t = e.x / width * panel.duration;
                    let i = panel.ranges.findIndex(r => r[0] <= t && t < r[1]);
                    if (i >= 0)
                        panel.unmute(i);
                } else {
                    wave.begin = e.x;
                    wave.finish = e.x;
                }
            }
            onPositionChanged: e => {
                if (pressedButtons & Qt.LeftButton)
                    wave.finish = Math.min(width, Math.max(0, e.x));
            }
            onReleased: e => {
                if (wave.begin < 0)
                    return;
                if (Math.abs(wave.finish - wave.begin) > 3) {
                    panel.mute(Math.round(Math.min(wave.begin, wave.finish) / width * panel.duration), Math.round(Math.max(wave.begin, wave.finish) / width * panel.duration));
                } else
                    panel.seek(wave.begin / width * panel.duration);
                wave.begin = -1;
            }
        }
    }
    Repeater {
        model: ["gps", "acceleration"]
        Canvas {
            id: chart
            required property string modelData
            readonly property bool gps: modelData === "gps"
            readonly property var samples: panel.tracks[modelData] || []
            visible: samples.length > 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 40
            onSamplesChanged: requestPaint()
            Connections {
                target: panel
                function onPositionChanged() {
                    chart.requestPaint();
                }
            }
            onPaint: {
                const c = getContext("2d");
                c.reset();
                c.fillStyle = "#151b24";
                c.fillRect(0, 0, width, height);
                c.fillStyle = "white";
                c.fillText(gps ? "GPS · km/h" : "G-Sensor · Rohwerte", 6, 14);
                let scale = gps ? 60 : 1;
                for (const s of samples) {
                    if (gps)
                        scale = Math.max(scale, s.speed_kmh || 0);
                    else
                        for (const n of s.channels)
                            scale = Math.max(scale, Math.abs(n));
                }
                for (let k = 0; k < (gps ? 1 : 3); k++) {
                    c.beginPath();
                    c.strokeStyle = ["#48aadd", "#ed686b", "#68bc77"][k];
                    let start = true;
                    for (const s of samples) {
                        let n = gps ? s.speed_kmh : s.channels[k];
                        if (n == null) {
                            start = true;
                            continue;
                        }
                        let x = s.ms / Math.max(1, panel.duration) * width, y = 18 + (height - 20) * (gps ? 1 - n / scale : .5 - .5 * n / scale);
                        if (start)
                            c.moveTo(x, y);
                        else
                            c.lineTo(x, y);
                        start = false;
                    }
                    c.stroke();
                }
                c.fillStyle = "white";
                c.fillRect(panel.position / Math.max(1, panel.duration) * width, 0, 1, height);
            }
        }
    }
}
