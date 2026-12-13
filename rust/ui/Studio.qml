import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs
import QtMultimedia
import QtCore
import QtLocation
import QtPositioning

ApplicationWindow {
    id: win
    visible: true
    width: 1180
    height: 800
    minimumWidth: 740
    minimumHeight: 450
    title: "DashCam Studio · Rust"
    property var cardEntries: []
    property var savedFiles: []
    property int libraryIndex: -1
    property var clips: []
    property var frames: []
    property var peaks: []
    property var ranges: []
    property var tracks: ({})
    property int current: -1
    property int pending: -1
    property real duration: 0
    property real markIn: 0
    property real markOut: 0
    property real z: 1
    property real cx: 0
    property real cy: 0
    property bool busy: false
    property bool opened: false
    property bool external: false
    property bool comparison: false
    property int mode: 0
    property int low: 0
    property int high: 255
    property url exportDir
    property string dialogAction
    property string status: "Projekt öffnen oder einen leeren Projektordner wählen."
    readonly property var fix: {
        const gps = tracks.gps || [];
        let lo = 0, hi = gps.length;
        while (lo < hi) {
            const mid = (lo + hi) >> 1;
            if (gps[mid].ms <= player.position)
                lo = mid + 1;
            else
                hi = mid;
        }
        return lo && gps[lo - 1].fix ? gps[lo - 1] : null;
    }
    function startStudio(folder) {
        if (folder)
            ask("open", {
                url: folder
            });
        return true;
    }
    function ask(op, args) {
        if (busy)
            return;
        busy = true;
        status = "In Bearbeitung …";
        backend.request(op, JSON.stringify(args));
    }
    function resetMedia() {
        player.stop();
        player.source = "";
        current = -1;
        frames = [];
        peaks = [];
        ranges = [];
        tracks = {};
        duration = 0;
        markIn = 0;
        markOut = 0;
        resetZoom();
    }
    function resetZoom() {
        z = 1;
        cx = 0;
        cy = 0;
    }
    function choose(i) {
        libraryIndex = i;
        if (i < 0 || busy)
            return;
        resetMedia();
        pending = i;
        ask("select", {
            index: i
        });
    }
    function step(direction) {
        if (current < 0 || busy)
            return;
        if (player.playing) {
            player.position = Math.max(0, Math.min(duration, player.position + direction * 5000));
            return;
        }
        ask("step", {
            index: current,
            direction: direction,
            position: player.position
        });
    }
    function toggle() {
        if (player.playing)
            player.pause();
        else
            player.play();
    }
    function chooseTarget(op) {
        dialogAction = op;
        destination.currentFolder = exportDir;
        destination.nameFilters = op === "frame" ? ["PNG (*.png)"] : ["MP4 (*.mp4)"];
        destination.defaultSuffix = op === "frame" ? "png" : "mp4";
        destination.open();
    }
    function setMarks(a, b) {
        ask("marks", {
            index: current,
            start: Math.round(a),
            end: Math.round(b)
        });
    }
    function time(t) {
        return Math.floor(t / 60000) + ":" + String(Math.floor(t / 1000) % 60).padStart(2, "0") + "." + String(Math.round(t) % 1000).padStart(3, "0");
    }
    Connections {
        target: backend
        function onCompleted(operation, data, error) {
            win.busy = false;
            if (error) {
                win.status = error;
                return;
            }
            const r = JSON.parse(data);
            if (operation === "card") {
                win.cardEntries = r;
                if (r.length)
                    cardDialog.open();
                else {
                    win.status = "Keine Kenwood-Aufnahmen gefunden";
                    return;
                }
            } else if (operation === "step") {
                player.position = r;
            } else if (operation === "proxy") {
                player.source = r;
            } else if (operation === "files") {
                win.savedFiles = r;
                filesDialog.open();
            } else if (operation === "relink") {
                win.choose(win.libraryIndex);
            } else if (["open", "new", "import", "cardImport", "remove"].includes(operation)) {
                win.resetMedia();
                win.opened = true;
                win.clips = r.media;
                win.exportDir = r.exports;
                if (r.media.length)
                    win.choose(["import", "cardImport"].includes(operation) ? r.media.length - 1 : 0);
            } else if (operation === "select") {
                win.current = win.pending;
                win.frames = r.frames;
                win.tracks = r.tracks;
                win.peaks = r.peaks;
                win.ranges = r.item.muted_audio || [];
                win.duration = r.item.duration_ms;
                win.markIn = r.item.in_ms;
                win.markOut = r.item.out_ms;
                sound.checked = r.item.export_audio !== false;
                player.source = r.source;
            } else if (operation === "marks" || operation === "audio") {
                win.clips = r;
                win.ranges = r[win.current].muted_audio || [];
                win.markIn = r[win.current].in_ms;
                win.markOut = r[win.current].out_ms;
            }
            if (!win.busy)
                win.status = ["frame", "clip"].includes(operation) ? "Export gespeichert" : "Bereit";
        }
    }
    Settings {
        id: prefs
        category: "DashCamStudioRust"
        property bool focusVideo: false
        property real upperFraction: .57
    }
    FolderDialog {
        id: folder
        onAccepted: win.ask(win.dialogAction, {
            url: selectedFolder.toString()
        })
    }
    Dialog {
        id: cardDialog
        title: "Aufnahme von der Karte importieren"
        modal: true
        width: Math.min(win.width - 40, 550)
        height: Math.min(win.height - 50, 460)
        anchors.centerIn: parent
        ListView {
            anchors.fill: parent
            clip: true
            model: win.cardEntries
            delegate: ItemDelegate {
                required property int index
                required property string modelData
                text: modelData
                width: ListView.view.width
                onClicked: {
                    cardDialog.close();
                    win.ask("cardImport", {
                        entry: index
                    });
                }
            }
        }
        standardButtons: Dialog.Close
    }
    Dialog {
        id: filesDialog
        title: "Exporte und Fotos"
        modal: true
        width: Math.min(win.width - 40, 550)
        height: 400
        anchors.centerIn: parent
        ListView {
            anchors.fill: parent
            model: win.savedFiles
            clip: true
            delegate: ItemDelegate {
                required property var modelData
                width: ListView.view.width
                text: modelData.name
                onClicked: {
                    filesDialog.close();
                    viewer.file = modelData;
                    viewer.open();
                }
            }
        }
        standardButtons: Dialog.Close
    }
    Dialog {
        id: viewer
        property var file: ({})
        title: file.name || ""
        modal: true
        anchors.centerIn: parent
        width: win.width * .8
        height: win.height * .8
        standardButtons: Dialog.Close
        onOpened: {
            player.pause();
            if (file.video)
                exportPlayer.play();
        }
        onClosed: {
            exportPlayer.stop();
            file = {};
        }
        contentItem: Item {
            Image {
                anchors.fill: parent
                visible: !viewer.file.video
                source: visible ? (viewer.file.url || "") : ""
                fillMode: Image.PreserveAspectFit
            }
            VideoOutput {
                id: exportVideo
                anchors.fill: parent
                visible: !!viewer.file.video
            }
            MediaPlayer {
                id: exportPlayer
                source: viewer.file.video ? viewer.file.url : ""
                videoOutput: exportVideo
                audioOutput: AudioOutput {}
            }
        }
    }
    Dialog {
        id: removeDialog
        title: "Eintrag aus der Projektliste entfernen?"
        modal: true
        anchors.centerIn: parent
        standardButtons: Dialog.Ok | Dialog.Cancel
        Label {
            text: "Die Mediendatei bleibt im Projektordner oder am ursprünglichen Speicherort."
        }
        onAccepted: win.ask("remove", {
            index: win.libraryIndex
        })
    }
    FileDialog {
        id: relinkFile
        onAccepted: win.ask("relink", {
            index: win.libraryIndex,
            url: selectedFile.toString()
        })
    }
    FileDialog {
        id: mediaFile
        nameFilters: ["Videos (*.mp4 *.MP4 *.mov *.MOV *.mkv *.avi)", "Alle Dateien (*)"]
        onAccepted: win.ask("import", {
            url: selectedFile.toString(),
            managed: copy.checked
        })
    }
    FileDialog {
        id: destination
        fileMode: FileDialog.SaveFile
        onAccepted: win.ask(win.dialogAction, {
            index: win.current,
            url: selectedFile.toString(),
            size: win.z,
            x: win.cx,
            y: win.cy,
            start: win.markIn,
            end: win.markOut,
            position: Math.min(win.duration - 1, player.position),
            audio: sound.checked
        })
    }
    MediaPlayer {
        id: player
        videoOutput: video
        audioOutput: AudioOutput {
            volume: volume.value
        }
        onErrorOccurred: (error, errorString) => win.status = errorString
        onPositionChanged: {
            if (playing && playback.currentIndex > 0 && position >= win.markOut) {
                if (playback.currentIndex === 2)
                    position = win.markIn;
                else
                    pause();
            }
        }
        onPlayingChanged: if (playing && playback.currentIndex > 0 && (position < win.markIn || position >= win.markOut))
            position = win.markIn
    }
    Window {
        id: second
        title: "DashCam Studio · Video"
        width: 960
        height: 540
        color: "black"
        onClosing: win.external = false
        onVisibleChanged: if (!visible)
            win.external = false
        Shortcut {
            sequence: "Left"
            onActivated: win.step(-1)
        }
        Shortcut {
            sequence: "Right"
            onActivated: win.step(1)
        }
        Shortcut {
            sequence: "Return"
            enabled: win.current >= 0 && !win.busy
            onActivated: win.chooseTarget("frame")
        }
        Shortcut {
            sequence: "Escape"
            onActivated: second.close()
        }
        Shortcut {
            sequence: "Space"
            onActivated: win.toggle()
        }
    }
    Shortcut {
        sequence: "Space"
        enabled: win.current >= 0
        onActivated: win.toggle()
    }
    Shortcut {
        sequence: "Left"
        onActivated: win.step(-1)
    }
    Shortcut {
        sequence: "Right"
        onActivated: win.step(1)
    }
    Shortcut {
        sequence: "I"
        enabled: win.current >= 0
        onActivated: win.setMarks(player.position, win.markOut)
    }
    Shortcut {
        sequence: "O"
        enabled: win.current >= 0
        onActivated: win.setMarks(win.markIn, player.position)
    }
    Shortcut {
        sequence: "F11"
        onActivated: {
            if (second.visible)
                second.close();
            else {
                win.external = true;
                second.showFullScreen();
            }
        }
    }
    onClosing: e => {
        if (win.busy) {
            e.accepted = false;
            win.status = "Bitte den laufenden Medienvorgang abwarten.";
        } else
            second.close();
    }
    header: ToolBar {
        RowLayout {
            anchors.fill: parent
            ToolButton {
                text: "Neues Projekt"
                enabled: !win.busy
                onClicked: {
                    win.dialogAction = "new";
                    folder.open();
                }
            }
            ToolButton {
                text: "Öffnen"
                enabled: !win.busy
                onClicked: {
                    win.dialogAction = "open";
                    folder.open();
                }
            }
            ToolButton {
                text: "Importieren"
                enabled: win.opened && !win.busy
                onClicked: mediaFile.open()
            }
            ToolButton {
                id: more
                text: "Medien ▾"
                enabled: win.opened && !win.busy
                onClicked: mediaMenu.popup()
                Menu {
                    id: mediaMenu
                    MenuItem {
                        text: "Kenwood-Karte importieren"
                        onTriggered: {
                            win.dialogAction = "card";
                            folder.open();
                        }
                    }
                    MenuItem {
                        text: "Proxy erstellen / nutzen"
                        enabled: win.current >= 0
                        onTriggered: win.ask("proxy", {
                            index: win.current
                        })
                    }
                    MenuItem {
                        text: "Identische Datei neu verknüpfen"
                        enabled: win.libraryIndex >= 0
                        onTriggered: relinkFile.open()
                    }
                    MenuItem {
                        text: "Aus Projektliste entfernen"
                        enabled: win.libraryIndex >= 0
                        onTriggered: removeDialog.open()
                    }
                    MenuItem {
                        text: "Exporte und Fotos"
                        onTriggered: win.ask("files", {})
                    }
                }
            }
            CheckBox {
                id: copy
                text: "Ins Projekt kopieren"
                checked: true
            }
            Item {
                Layout.fillWidth: true
            }
            CheckBox {
                text: "Große Videoansicht"
                checked: prefs.focusVideo
                enabled: !win.external
                onToggled: prefs.focusVideo = checked
            }
        }
    }
    SplitView {
        id: split
        anchors.fill: parent
        orientation: Qt.Vertical
        onResizingChanged: if (!resizing && !win.external && !prefs.focusVideo && height > 0)
            prefs.upperFraction = top.height / height
        ColumnLayout {
            id: top
            SplitView.preferredHeight: split.height * prefs.upperFraction
            SplitView.minimumHeight: controls.implicitHeight + seek.implicitHeight + 10
            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Item {
                    id: localView
                    visible: !win.external
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                }
                ColumnLayout {
                    visible: (win.tracks.gps || []).length > 0
                    Layout.fillWidth: win.external
                    Layout.preferredWidth: Math.min(300, win.width * .24)
                    Layout.fillHeight: true
                    Canvas {
                        id: dial
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.max(56, Math.min(140, top.height * .26))
                        property real speed: win.fix && win.fix.speed_kmh != null ? win.fix.speed_kmh : 0
                        onSpeedChanged: requestPaint()
                        onPaint: {
                            const c = getContext("2d");
                            c.reset();
                            const r = Math.max(2, Math.min(width * .44, height * .82)), x = width / 2, y = height * .92;
                            const max = Math.max(200, Math.ceil(speed / 50) * 50);
                            c.beginPath();
                            c.arc(x, y, r, Math.PI, 2 * Math.PI);
                            c.strokeStyle = "#7199c7";
                            c.lineWidth = 3;
                            c.stroke();
                            for (let i = 0; i <= 10; i++) {
                                let a = Math.PI * (1 + i / 10);
                                c.beginPath();
                                c.moveTo(x + (r - 6) * Math.cos(a), y + (r - 6) * Math.sin(a));
                                c.lineTo(x + r * Math.cos(a), y + r * Math.sin(a));
                                c.stroke();
                            }
                            let a = Math.PI * (1 + speed / max);
                            c.beginPath();
                            c.moveTo(x, y);
                            c.lineTo(x + (r - 6) * Math.cos(a), y + (r - 6) * Math.sin(a));
                            c.strokeStyle = "#ed5264";
                            c.stroke();
                        }
                    }
                    Label {
                        Layout.alignment: Qt.AlignHCenter
                        text: win.fix && win.fix.speed_kmh != null ? win.fix.speed_kmh.toFixed(1) + " km/h" : "GPS · —"
                        font.pixelSize: Math.min(30, Math.max(16, top.height * .07))
                    }
                    ComboBox {
                        id: mapType
                        model: ["Straßenkarte (OSM)", "Offline-GPS-Spur"]
                        Layout.fillWidth: true
                    }
                    Loader {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        sourceComponent: mapType.currentIndex === 0 ? osm : offline
                    }
                    Component {
                        id: osm
                        Map {
                            plugin: Plugin {
                                name: "osm"
                            }
                            center: QtPositioning.coordinate(win.fix ? win.fix.latitude : 0, win.fix ? win.fix.longitude : 0)
                            zoomLevel: 16
                            MapQuickItem {
                                visible: win.fix !== null
                                coordinate: QtPositioning.coordinate(win.fix ? win.fix.latitude : 0, win.fix ? win.fix.longitude : 0)
                                anchorPoint.x: 5
                                anchorPoint.y: 5
                                sourceItem: Rectangle {
                                    width: 10
                                    height: 10
                                    radius: 5
                                    color: "red"
                                }
                            }
                        }
                    }
                    Component {
                        id: offline
                        Canvas {
                            id: route
                            Connections {
                                target: win
                                function onFixChanged() {
                                    route.requestPaint();
                                }
                            }
                            onPaint: {
                                const c = getContext("2d");
                                c.reset();
                                c.fillStyle = "#151b24";
                                c.fillRect(0, 0, width, height);
                                const rows = win.tracks.gps || [];
                                let xmin = 180, xmax = -180, ymin = 90, ymax = -90;
                                for (let s of rows)
                                    if (s.fix) {
                                        xmin = Math.min(xmin, s.longitude);
                                        xmax = Math.max(xmax, s.longitude);
                                        ymin = Math.min(ymin, s.latitude);
                                        ymax = Math.max(ymax, s.latitude);
                                    }
                                if (xmax < xmin)
                                    return;
                                const corr = Math.cos((ymin + ymax) * Math.PI / 360);
                                const scale = Math.min((width - 20) / Math.max(.00001, (xmax - xmin) * corr), (height - 20) / Math.max(.00001, ymax - ymin));
                                function x(s) {
                                    return width / 2 + (s.longitude - (xmin + xmax) / 2) * scale * corr;
                                }
                                function y(s) {
                                    return height / 2 - (s.latitude - (ymin + ymax) / 2) * scale;
                                }
                                c.strokeStyle = "#63bfff";
                                c.lineWidth = 2;
                                c.beginPath();
                                let start = true;
                                for (let s of rows) {
                                    if (!s.fix) {
                                        start = true;
                                        continue;
                                    }
                                    if (start)
                                        c.moveTo(x(s), y(s));
                                    else
                                        c.lineTo(x(s), y(s));
                                    start = false;
                                }
                                c.stroke();
                                if (win.fix) {
                                    c.fillStyle = "#ffcc57";
                                    c.beginPath();
                                    c.arc(x(win.fix), y(win.fix), 4, 0, Math.PI * 2);
                                    c.fill();
                                }
                            }
                        }
                    }
                }
            }
            Slider {
                id: seek
                Layout.fillWidth: true
                from: 0
                to: win.duration
                value: player.position
                onMoved: player.position = value
            }
            Flow {
                id: controls
                Layout.fillWidth: true
                spacing: 4
                Button {
                    text: player.playing ? "Pause" : "Wiedergabe"
                    enabled: win.current >= 0
                    onClicked: win.toggle()
                }
                ComboBox {
                    id: playback
                    model: ["Ganzes Video", "IN–OUT einmal", "IN–OUT Loop"]
                }
                Button {
                    text: "IN"
                    enabled: win.current >= 0 && !win.busy
                    onClicked: win.setMarks(player.position, win.markOut)
                }
                Button {
                    text: "OUT"
                    enabled: win.current >= 0 && !win.busy
                    onClicked: win.setMarks(win.markIn, player.position)
                }
                Button {
                    text: "PNG"
                    enabled: win.current >= 0 && !win.busy
                    onClicked: win.chooseTarget("frame")
                }
                Button {
                    text: "MP4"
                    enabled: win.current >= 0 && !win.busy
                    onClicked: win.chooseTarget("clip")
                }
                CheckBox {
                    id: sound
                    text: "Exportton"
                    checked: true
                    enabled: win.current >= 0 && !win.busy
                    onClicked: win.ask("audio", {
                        index: win.current,
                        audio: checked
                    })
                }
                ComboBox {
                    model: ["0.5×", "1×", "1.5×", "2×"]
                    currentIndex: 1
                    onActivated: player.playbackRate = [.5, 1, 1.5, 2][currentIndex]
                }
                Slider {
                    id: volume
                    width: 80
                    value: .7
                }
                Button {
                    text: win.external ? "Video zurück" : "Externes Video"
                    onClicked: {
                        if (win.external) {
                            second.close();
                            return;
                        }
                        const screens = Application.screens;
                        for (let s of screens)
                            if (s.name !== win.screen.name) {
                                second.screen = s;
                                break;
                            }
                        win.external = true;
                        second.show();
                    }
                }
            }
        }
        SplitView {
            visible: !prefs.focusVideo || win.external
            SplitView.fillHeight: true
            SplitView.minimumHeight: 88
            Analysis {
                SplitView.fillWidth: true
                peaks: win.peaks
                ranges: win.ranges
                enabled: !win.busy
                onMute: (a, b) => win.ask("audio", {
                        index: win.current,
                        audio: sound.checked,
                        add: true,
                        start: a,
                        end: b
                    })
                onUnmute: i => win.ask("audio", {
                        index: win.current,
                        audio: sound.checked,
                        remove: i
                    })
                frames: win.frames
                tracks: win.tracks
                duration: win.duration
                position: player.position
                markIn: win.markIn
                markOut: win.markOut
                onMarks: (a, b) => win.setMarks(a, b)
                onSeek: t => player.position = t
            }
            ListView {
                SplitView.preferredWidth: 220
                clip: true
                model: win.clips
                delegate: ItemDelegate {
                    required property var modelData
                    required property int index
                    width: ListView.view.width
                    text: modelData.name
                    highlighted: index === win.current
                    enabled: !win.busy
                    onClicked: win.choose(index)
                }
            }
        }
    }
    Rectangle {
        id: display
        parent: win.external ? second.contentItem : localView
        anchors.fill: parent
        color: "black"
        clip: true
        Item {
            id: viewport
            anchors.centerIn: parent
            clip: true
            readonly property real aspect: video.sourceRect.height > 0 ? video.sourceRect.width / video.sourceRect.height : 16 / 9
            width: Math.min(parent.width, parent.height * aspect)
            height: width / aspect
            VideoOutput {
                id: video
                width: viewport.width / win.z
                height: viewport.height / win.z
                x: -win.cx * width
                y: -win.cy * height
                layer.enabled: win.mode !== 0 && !win.comparison
                layer.effect: ShaderEffect {
                    property real analysisMode: win.mode
                    property real low: win.low
                    property real high: win.high
                    property vector2d sampleStep: Qt.vector2d(4 / Math.max(1, video.width), 4 / Math.max(1, video.height))
                    fragmentShader: analysisShader
                }
            }
            Rectangle {
                visible: win.mode === 2 && !win.comparison
                z: 1
                anchors.left: parent.left
                anchors.bottom: parent.bottom
                anchors.margins: 6
                color: "#bb10141b"
                width: 140
                height: 22
                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 3
                    Label {
                        text: win.low
                        color: "white"
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        height: 8
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop {
                                position: 0
                                color: "#230c48"
                            }
                            GradientStop {
                                position: .25
                                color: "#2d5091"
                            }
                            GradientStop {
                                position: .5
                                color: "#1c9187"
                            }
                            GradientStop {
                                position: .75
                                color: "#91cc52"
                            }
                            GradientStop {
                                position: 1
                                color: "#fff15f"
                            }
                        }
                    }
                    Label {
                        text: win.high
                        color: "white"
                    }
                }
            }
            MouseArea {
                id: pointer
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                focus: true
                property real px
                property real py
                Keys.onPressed: e => {
                    if (e.key === Qt.Key_V) {
                        win.comparison = true;
                        e.accepted = true;
                    }
                }
                Keys.onReleased: e => {
                    if (e.key === Qt.Key_V && !e.isAutoRepeat)
                        win.comparison = false;
                }
                onActiveFocusChanged: if (!activeFocus)
                    win.comparison = false
                onPressed: e => {
                    forceActiveFocus();
                    px = e.x;
                    py = e.y;
                    if (e.button === Qt.RightButton)
                        views.popup();
                }
                onPositionChanged: e => {
                    if (pressedButtons & Qt.LeftButton) {
                        win.cx = Math.max(0, Math.min(1 - win.z, win.cx - (e.x - px) * win.z / width));
                        win.cy = Math.max(0, Math.min(1 - win.z, win.cy - (e.y - py) * win.z / height));
                        px = e.x;
                        py = e.y;
                    }
                }
                onDoubleClicked: win.resetZoom()
                onWheel: e => {
                    const next = Math.max(.1, Math.min(1, win.z * Math.pow(1.2, -e.angleDelta.y / 120)));
                    win.cx = Math.max(0, Math.min(1 - next, win.cx + e.x / width * (win.z - next)));
                    win.cy = Math.max(0, Math.min(1 - next, win.cy + e.y / height * (win.z - next)));
                    win.z = next;
                }
                Dialog {
                    id: levelDialog
                    title: "Helligkeitsbereich"
                    modal: true
                    anchors.centerIn: Overlay.overlay
                    standardButtons: Dialog.Ok | Dialog.Cancel
                    contentItem: ColumnLayout {
                        Label {
                            text: Math.round(limits.first.value) + " – " + Math.round(limits.second.value)
                        }
                        RangeSlider {
                            id: limits
                            from: 0
                            to: 255
                            stepSize: 1
                        }
                    }
                    onAccepted: {
                        win.low = Math.min(254, Math.round(limits.first.value));
                        win.high = Math.max(win.low + 1, Math.round(limits.second.value));
                        win.mode = 2;
                    }
                }
                Menu {
                    id: views
                    MenuItem {
                        text: "Farbe"
                        onTriggered: win.mode = 0
                    }
                    MenuItem {
                        text: "Schwarzweiß · lokaler Kontrast"
                        onTriggered: win.mode = 1
                    }
                    MenuItem {
                        text: "Falschfarben · Gesamt"
                        onTriggered: {
                            win.mode = 2;
                            win.low = 0;
                            win.high = 255;
                        }
                    }
                    MenuItem {
                        text: "Falschfarben · Schatten"
                        onTriggered: {
                            win.mode = 2;
                            win.low = 0;
                            win.high = 100;
                        }
                    }
                    MenuItem {
                        text: "Falschfarben · Lichter"
                        onTriggered: {
                            win.mode = 2;
                            win.low = 155;
                            win.high = 255;
                        }
                    }
                    MenuItem {
                        text: "Eigene Helligkeitsgrenzen …"
                        onTriggered: {
                            limits.first.value = win.low;
                            limits.second.value = win.high;
                            levelDialog.open();
                        }
                    }
                }
            }
        }
    }
    footer: Label {
        text: win.status + "    " + win.time(player.position) + " / " + win.time(win.duration) + "    IN " + win.time(win.markIn) + "    OUT " + win.time(win.markOut)
        elide: Text.ElideRight
        padding: 4
    }
}
