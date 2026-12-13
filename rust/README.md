# DashCam Studio für Rust

**AI-assisted.** Eigenständige Desktopanwendung mit Rust, Qt 6 Quick und Qt Multimedia. Rust verwaltet Projekte, Kenwood-Telemetrie, Hintergrundaufträge und Exporte. Die Bedienoberfläche ist in QML geschrieben. FFmpeg und FFprobe übernehmen Medienanalyse und Kodierung.

## Bauen und starten

Vorausgesetzt werden eine aktuelle stabile Rust-Toolchain (mindestens Rust 1.89 für die Projektsperre), ein C++-Compiler, Qt 6 mit qmake, Shader Tools (qsb), Quick Controls, Quick Dialogs, Multimedia, Location und Positioning sowie ffmpeg und ffprobe im Suchpfad. Unter Linux kann QMAKE auf den vollständigen Pfad von qmake6 gesetzt werden. Getestet wurde der Linux-Release mit Rust 1.100.1 und Qt 6.12.1.

```sh
cargo build --manifest-path rust/Cargo.toml --release --locked
./rust/target/release/dashcam-studio-rust
```

Ein vorhandenes Projekt lässt sich direkt öffnen.

```sh
./rust/target/release/dashcam-studio-rust desktop "/Pfad/zum/Projekt"
```

Die Python-Anwendung startet wie bisher mit `./start.sh`. Beide Anwendungen lesen und schreiben Schema 1 und verwenden die Datei `.studio.lock` zur gegenseitigen Projektsperre. Zum Wechseln der Anwendung zuerst das Projektfenster schließen. Beim Speichern von Schnittmarken und Tonoptionen bleiben weitere JSON-Felder erhalten.

## Arbeiten im Projekt

- Einen leeren Ordner für ein neues Projekt wählen oder einen vorhandenen Projektordner öffnen. Videos können als geprüfte Kopie oder über ihren absoluten Pfad importiert werden. Das Menü **Medien** enthält Kenwood-SD-Import, Proxy, Relink, das Entfernen eines Listeneintrags sowie die Ansicht für Fotos und Exporte.
- Eine Aufnahme aus der Projektliste wählen. Mausrad zoomt am Zeiger, Ziehen verschiebt den Ausschnitt, Doppelklick zeigt das ganze Bild. Ein Rechtsklick öffnet Farbe, Schwarzweiß mit lokalem Kontrast und Falschfarben mit wählbaren Helligkeitsgrenzen. **V** im fokussierten Videobild halten, um die normale Farbe einzublenden.
- Leertaste steuert die Wiedergabe. Die Pfeiltasten springen im Standbild zum vorherigen oder nächsten Bildzeitpunkt, während der Wiedergabe um fünf Sekunden. **I** und **O** setzen Schnittgrenzen. Die beiden Griffe im Filmstreifen lassen sich ziehen. IN–OUT kann einmal oder als Schleife wiedergegeben werden.
- Im Filmstreifen oder in der Wellenform klicken, um zu suchen. Ziehen in der Wellenform markiert einen stummen Exportbereich, Rechtsklick in den Bereich entfernt ihn. **PNG** exportiert ein Einzelbild und **MP4** den Schnitt. Gezoomte Ausschnitte füllen die ursprüngliche Bildauflösung. Exporte verwenden die Farbaufbereitung des Originals und werden ausschließlich unter einem neuen Dateinamen gespeichert.
- Die waagerechte Trennleiste verschiebt Platz zwischen Video und Analyse. Die große Videoansicht blendet die Analyse aus. Das externe Videofenster übernimmt das Bild und lässt die Hauptsteuerung verfügbar. **F11** öffnet die Vollbildansicht. Mit Kenwood-Daten erscheinen GPS-Geschwindigkeit, Karte und Messkurven. Die Offline-Spur zeichnet die Route lokal. Bei der OSM-Ansicht lädt Qt Kartenmaterial über das Netzwerk.

## Kartenimport auf der Kommandozeile

Die Befehle `scan` und `import` bleiben verfügbar. Der reine CLI-Build benötigt weder Qt noch die Desktop-Bibliotheken.

```sh
cargo run --manifest-path rust/Cargo.toml --locked --no-default-features -- scan "/Pfad/zur/Karte"
cargo run --manifest-path rust/Cargo.toml --locked --no-default-features -- import "/Pfad/zur/Karte" 1 "/Pfad/zum/neuen-Ziel"
```

## Prüfung und Entwicklungsstand

```sh
cargo test --manifest-path rust/Cargo.toml --locked
```

Die Rust-Tests prüfen Kenwood-Prüfsummen und Sensorzeitpunkte, Projektsperre und Import, persistierte Schnitt- und Toneinstellungen, Vorschaubilder, bildgenaues Springen sowie PNG- und MP4-Zoomexport einschließlich Überschreibschutz und Originalhash. Ein Audiotest prüft den Pegel innerhalb und außerhalb eines exportierten Stummbereichs. Verwendet werden synthetische Demovideos im Repository.

Der Linux-Release wurde mit einem von der Python-Version erstellten Demoprojekt im Qt-Offscreen-Modus gestartet. Die Rust-Oberfläche hat einen eigenen Funktionsstand. Insbesondere direkte Chromecast-Steuerung, Audioausgabegerätewahl und die vollständigen Anpassungen der Telemetrieansichten aus der Python-Version sind offen. Windows-Build, physischer Zweitmonitor, Tonausgabe und die visuelle Beurteilung der Shader auf einer realen GPU stehen zur Prüfung aus.
