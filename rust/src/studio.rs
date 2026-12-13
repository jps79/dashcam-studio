//! Schema-1 projects and non-destructive media processing for the desktop UI.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    error::Error,
    fs::{self, File, OpenOptions},
    io,
    path::{Path, PathBuf},
    process::Command,
};
use tempfile::{Builder, NamedTempFile, TempDir};
use url::Url;

pub type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

fn local(v: &Value) -> Result<PathBuf> {
    Url::parse(v.as_str().ok_or("Datei fehlt")?)?
        .to_file_path()
        .map_err(|_| "Lokale Datei erforderlich".into())
}

fn file_url(path: &Path) -> Result<String> {
    Ok(Url::from_file_path(path)
        .map_err(|_| "Ungültiger Dateipfad")?
        .into())
}

fn output(cmd: &mut Command) -> Result<Vec<u8>> {
    let result = cmd.output()?;
    if !result.status.success() {
        return Err(String::from_utf8_lossy(&result.stderr)
            .trim()
            .to_owned()
            .into());
    }
    Ok(result.stdout)
}

fn probe(path: &Path) -> Result<Value> {
    let bytes = output(
        Command::new("ffprobe")
            .args([
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
            ])
            .arg(path),
    )?;
    Ok(serde_json::from_slice(&bytes)?)
}

fn digest(path: &Path) -> Result<String> {
    let mut hash = Sha256::new();
    io::copy(&mut File::open(path)?, &mut hash)?;
    Ok(format!("{:x}", hash.finalize()))
}

fn media_path(root: &Path, item: &Value) -> Result<PathBuf> {
    let path = Path::new(item["path"].as_str().ok_or("Medienpfad fehlt")?);
    if item["managed"] == true {
        let path = root.join(path).canonicalize()?;
        if !path.starts_with(root.join("media")) {
            return Err("Ungültiger Projektpfad".into());
        }
        Ok(path)
    } else {
        if !path.is_absolute() {
            return Err("Externer Medienpfad muss absolut sein".into());
        }
        Ok(path.to_owned())
    }
}

fn save_json(path: &Path, data: &Value) -> Result<()> {
    let mut file = NamedTempFile::new_in(path.parent().ok_or("Projektordner fehlt")?)?;
    serde_json::to_writer_pretty(&mut file, data)?;
    file.as_file().sync_all()?;
    file.persist(path)?;
    Ok(())
}

struct Project {
    root: PathBuf,
    data: Value,
    _lock: File,
}

impl Project {
    fn open(root: PathBuf, new: bool) -> Result<Self> {
        let root = root.canonicalize()?;
        if new && fs::read_dir(&root)?.next().is_some() {
            return Err("Leeren Ordner auswählen".into());
        }
        if !new && !root.join("project.json").is_file() {
            return Err("project.json fehlt".into());
        }
        let lock = OpenOptions::new()
            .create(true)
            .append(true)
            .open(root.join(".studio.lock"))?;
        lock.try_lock()
            .map_err(|_| "Projekt ist bereits geöffnet")?;
        let path = root.join("project.json");
        let data = if new {
            for dir in ["media", "metadata", "cache", "exports", "telemetry"] {
                fs::create_dir(root.join(dir))?;
            }
            let data = json!({"schema":1,"id":unique_id()?,"media":[]});
            save_json(&path, &data)?;
            data
        } else {
            serde_json::from_reader(File::open(path)?)?
        };
        if data["schema"] != 1 || !data["media"].is_array() {
            return Err("Unbekanntes Projektformat".into());
        }
        Ok(Self {
            root,
            data,
            _lock: lock,
        })
    }

    fn import(
        &mut self,
        source: PathBuf,
        managed: bool,
        camera: Option<&crate::Clip>,
    ) -> Result<()> {
        let source = source.canonicalize()?;
        let info = probe(&source)?;
        let duration = info["format"]["duration"]
            .as_str()
            .ok_or("Keine Dauer")?
            .parse::<f64>()?;
        video_stream(&info)?;
        let id = unique_id()?;
        let checksum = digest(&source)?;
        let mut staging = None;
        let mut path = source.clone();
        if managed {
            path = PathBuf::from("media")
                .join(&id)
                .with_extension(source.extension().unwrap_or_default());
            let mut file = NamedTempFile::new_in(self.root.join("media"))?;
            io::copy(&mut File::open(&source)?, &mut file)?;
            file.as_file().sync_all()?;
            if digest(file.path())? != checksum {
                return Err("Quelle beim Kopieren geändert".into());
            }
            staging = Some(file);
        }
        let duration = (duration * 1000.).round() as i64;
        if duration <= 0 {
            return Err("Ungültige Videodauer".into());
        }
        let mut item = json!({"id":id,"original":source,"name":source.file_name().unwrap().to_string_lossy(),
            "managed":managed,"path":path,"sha256":checksum,"duration_ms":duration,"in_ms":0,"out_ms":duration,"telemetry":null});
        let mut telemetry = None;
        if let Some(clip) = camera {
            item["camera"] = json!(crate::telemetry::ADAPTER);
            item["category"] = json!(clip.category);
            if let Some(log) = &clip.telemetry {
                let raw = fs::read(log)?;
                let tracks = crate::telemetry::parse(&raw, duration);
                telemetry = Some((raw, tracks));
                item["telemetry"] =
                    json!({"adapter":crate::telemetry::ADAPTER,"video_sha256":checksum});
            }
        }
        let mut next = self.data.clone();
        next["media"].as_array_mut().unwrap().push(item);
        let metadata = self.root.join("metadata").join(format!("{id}.json"));
        let target = self.root.join(path);
        if let Some(file) = staging {
            file.persist_noclobber(&target)?;
        }
        let raw_path = self.root.join("telemetry").join(format!("{id}.nmea"));
        let track_path = raw_path.with_extension("json");
        let result = (|| -> Result<()> {
            if let Some((raw, tracks)) = telemetry {
                fs::write(&raw_path, raw)?;
                save_json(&track_path, &tracks)?;
            }
            save_json(&metadata, &info)?;
            save_json(&self.root.join("project.json"), &next)
        })();
        if let Err(e) = result {
            if managed {
                let _ = fs::remove_file(target);
            }
            let _ = fs::remove_file(metadata);
            let _ = fs::remove_file(raw_path);
            let _ = fs::remove_file(track_path);
            return Err(e);
        }
        self.data = next;
        Ok(())
    }
}

fn unique_id() -> Result<String> {
    let token = NamedTempFile::new()?;
    let mut hash = Sha256::new();
    hash.update(token.path().to_string_lossy().as_bytes());
    hash.update(format!("{:?}", std::time::SystemTime::now()));
    Ok(format!("{:x}", hash.finalize())[..32].to_owned())
}

fn video_stream(info: &Value) -> Result<&Value> {
    info["streams"]
        .as_array()
        .and_then(|s| s.iter().find(|x| x["codec_type"] == "video"))
        .ok_or_else(|| "Keine Videospur".into())
}

#[derive(Default)]
pub struct Studio {
    project: Option<Project>,
    previews: Option<TempDir>,
    card: Vec<crate::Clip>,
    frame_index: Option<(PathBuf, Vec<i64>)>,
}

impl Studio {
    pub fn request(&mut self, op: &str, a: &Value) -> Result<Value> {
        if op == "open" || op == "new" {
            let root = local(&a["url"])?;
            if self
                .project
                .as_ref()
                .is_none_or(|p| root.canonicalize().ok().as_ref() != Some(&p.root))
                || op == "new"
            {
                self.project = Some(Project::open(root, op == "new")?);
            }
        }
        let p = self
            .project
            .as_mut()
            .ok_or("Zuerst ein Projekt öffnen oder anlegen")?;
        if op == "files" {
            let mut list = Vec::new();
            for dir in ["exports", "photos"] {
                let folder = p.root.join(dir);
                if !folder.is_dir() {
                    continue;
                }
                for entry in fs::read_dir(folder)? {
                    let entry = entry?;
                    let path = entry.path();
                    if !entry.file_type()?.is_file() {
                        continue;
                    }
                    let ext = path
                        .extension()
                        .unwrap_or_default()
                        .to_string_lossy()
                        .to_lowercase();
                    if matches!(ext.as_str(), "mp4" | "png" | "jpg" | "jpeg") {
                        list.push(json!({"name":entry.file_name().to_string_lossy(),"url":file_url(&path)?,"video":ext=="mp4"}));
                    }
                }
            }
            list.sort_by(|a, b| a["name"].as_str().cmp(&b["name"].as_str()));
            return Ok(json!(list));
        }
        if op == "card" {
            self.card = crate::scan(&local(&a["url"])?)?;
            return Ok(json!(self
                .card
                .iter()
                .map(|c| format!(
                    "{} · {}",
                    c.category,
                    c.media.file_name().unwrap().to_string_lossy()
                ))
                .collect::<Vec<_>>()));
        }
        if op == "cardImport" {
            let i = a["entry"].as_u64().ok_or("Aufnahme fehlt")? as usize;
            let clip = self.card.get(i).ok_or("Aufnahme nicht gefunden")?;
            if clip.category == "PICTURE" {
                let folder = p.root.join("photos");
                fs::create_dir_all(&folder)?;
                crate::copy_new(&clip.media, &folder.join(clip.media.file_name().unwrap()))?;
            } else {
                p.import(clip.media.clone(), true, Some(clip))?;
            }
        }
        if op == "import" {
            p.import(local(&a["url"])?, a["managed"] == true, None)?;
        }
        if op == "remove" {
            let i = a["index"].as_u64().ok_or("Medium fehlt")? as usize;
            let mut next = p.data.clone();
            let items = next["media"].as_array_mut().ok_or("Medienliste fehlt")?;
            if i >= items.len() {
                return Err("Unbekanntes Medium".into());
            }
            items.remove(i);
            save_json(&p.root.join("project.json"), &next)?;
            p.data = next;
        }
        if matches!(op, "new" | "open" | "import" | "cardImport" | "remove") {
            return Ok(
                json!({"media":p.data["media"],"exports":file_url(&p.root.join("exports"))?}),
            );
        }
        let index = a["index"].as_u64().ok_or("Clip fehlt")? as usize;
        let item = p.data["media"].get(index).ok_or("Unbekannter Clip")?;
        let duration = item["duration_ms"].as_i64().ok_or("Dauer fehlt")?;
        if op == "relink" {
            let source = local(&a["url"])?.canonicalize()?;
            if digest(&source)? != item["sha256"].as_str().ok_or("Hash fehlt")? {
                return Err("Relink erfordert das identische Original".into());
            }
            let mut next = p.data.clone();
            if item["managed"] == true {
                let name = Path::new(item["path"].as_str().ok_or("Pfad fehlt")?)
                    .file_name()
                    .ok_or("Dateiname fehlt")?;
                let target = p.root.join("media").join(name);
                crate::copy_new(&source, &target)?;
                next["media"][index]["path"] = json!(Path::new("media").join(name));
            } else {
                next["media"][index]["path"] = json!(source);
            }
            save_json(&p.root.join("project.json"), &next)?;
            p.data = next;
            return Ok(Value::Null);
        }
        if op == "audio" {
            let mut next = p.data.clone();
            let entry = &mut next["media"][index];
            entry["export_audio"] = json!(a["audio"] == true);
            if a["add"] == true {
                let (lo, hi) = interval(a, duration)?;
                if entry["muted_audio"].is_null() {
                    entry["muted_audio"] = json!([]);
                }
                entry["muted_audio"]
                    .as_array_mut()
                    .ok_or("Ungültige Stummbereiche")?
                    .push(json!([lo, hi]));
            }
            if let Some(i) = a["remove"].as_u64() {
                let ranges = entry["muted_audio"]
                    .as_array_mut()
                    .ok_or("Keine Stummbereiche")?;
                if i as usize >= ranges.len() {
                    return Err("Unbekannter Stummbereich".into());
                }
                ranges.remove(i as usize);
            }
            save_json(&p.root.join("project.json"), &next)?;
            p.data = next;
            return Ok(p.data["media"].clone());
        }
        if op == "marks" {
            let (start, end) = interval(a, duration)?;
            let mut next = p.data.clone();
            next["media"][index]["in_ms"] = json!(start);
            next["media"][index]["out_ms"] = json!(end);
            save_json(&p.root.join("project.json"), &next)?;
            p.data = next;
            return Ok(p.data["media"].clone());
        }
        let path = media_path(&p.root, item)?;
        if !path.is_file() {
            return Err("Medium offline".into());
        }
        if op == "step" {
            if self
                .frame_index
                .as_ref()
                .is_none_or(|(source, _)| source != &path)
            {
                let bytes = output(
                    Command::new("ffprobe")
                        .args([
                            "-v",
                            "error",
                            "-select_streams",
                            "v:0",
                            "-show_frames",
                            "-show_entries",
                            "frame=best_effort_timestamp_time:format=start_time",
                            "-of",
                            "json",
                        ])
                        .arg(&path),
                )?;
                let data: Value = serde_json::from_slice(&bytes)?;
                let start = data["format"]["start_time"]
                    .as_str()
                    .and_then(|v| v.parse::<f64>().ok())
                    .unwrap_or(0.);
                let mut times: Vec<i64> = data["frames"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|f| {
                        let t = f["best_effort_timestamp_time"]
                            .as_str()?
                            .parse::<f64>()
                            .ok()?;
                        Some(((t - start) * 1000.).round().max(0.) as i64)
                    })
                    .collect();
                times.sort_unstable();
                times.dedup();
                if times.is_empty() {
                    return Err("Keine Bildzeitpunkte".into());
                }
                self.frame_index = Some((path.clone(), times));
            }
            let times = &self.frame_index.as_ref().unwrap().1;
            let position = a["position"].as_i64().ok_or("Position fehlt")?;
            let direction = a["direction"].as_i64().ok_or("Richtung fehlt")?;
            let current = times.partition_point(|t| *t <= position).saturating_sub(1);
            let next = current
                .saturating_add_signed(direction.clamp(-5, 5) as isize)
                .min(times.len() - 1);
            return Ok(json!(times[next]));
        }
        if op == "proxy" {
            let hash = digest(&path)?;
            if item["sha256"] != hash {
                return Err("Das Original wurde geändert".into());
            }
            let dir = p.root.join("cache").join(format!("rust-proxy-{hash}"));
            fs::create_dir_all(&dir)?;
            let target = dir.join("proxy.mp4");
            if !target.exists() {
                let tmp = Builder::new().suffix(".mp4").tempfile_in(&dir)?;
                output(
                    Command::new("ffmpeg")
                        .args(["-nostdin", "-v", "error", "-y", "-i"])
                        .arg(&path)
                        .args([
                            "-map",
                            "0:v:0",
                            "-map",
                            "0:a:0?",
                            "-vf",
                            "scale='min(1280,iw)':-2",
                            "-c:v",
                            "libx264",
                            "-preset",
                            "veryfast",
                            "-crf",
                            "28",
                            "-c:a",
                            "aac",
                        ])
                        .arg(tmp.path()),
                )?;
                tmp.persist_noclobber(&target)?;
            }
            return Ok(json!(file_url(&target)?));
        }
        if op == "select" {
            let dir = tempfile::tempdir()?;
            let mut frames = Vec::new();
            for i in 0..12 {
                let target = dir.path().join(format!("{i}.jpg"));
                output(
                    Command::new("ffmpeg")
                        .args([
                            "-nostdin",
                            "-v",
                            "error",
                            "-ss",
                            &format!("{:.6}", i as f64 * duration as f64 / 12000.),
                            "-i",
                        ])
                        .arg(&path)
                        .args(["-map", "0:v:0", "-frames:v", "1", "-vf", "scale=192:-2"])
                        .arg(&target),
                )?;
                if target.is_file() {
                    frames.push(file_url(&target)?);
                }
            }
            self.previews = Some(dir);
            let mut tracks = json!({});
            if let Some(id) = item["id"]
                .as_str()
                .filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric()))
            {
                if item["telemetry"].is_object() {
                    let file = p.root.join("telemetry").join(format!("{id}.json"));
                    if file.is_file() {
                        tracks = serde_json::from_reader(File::open(file)?)?;
                    }
                }
            }
            let peaks = waveform(&path, duration)?;
            return Ok(
                json!({"source":file_url(&path)?,"frames":frames,"tracks":tracks,"item":item,"peaks":peaks}),
            );
        }
        if !matches!(op, "frame" | "clip") {
            return Err("Unbekannte Aktion".into());
        }
        if item["sha256"].as_str() != Some(&digest(&path)?) {
            return Err("Das Original wurde geändert".into());
        }
        render(&path, item, op, a)?;
        Ok(Value::Null)
    }
}

fn waveform(path: &Path, duration: i64) -> Result<Vec<f32>> {
    use std::io::Read;
    use std::process::Stdio;
    let info = probe(path)?;
    if !info["streams"]
        .as_array()
        .into_iter()
        .flatten()
        .any(|s| s["codec_type"] == "audio")
    {
        return Ok(Vec::new());
    }
    let mut child = Command::new("ffmpeg")
        .args(["-nostdin", "-v", "error", "-i"])
        .arg(path)
        .args([
            "-map", "0:a:0", "-ac", "1", "-ar", "2000", "-f", "s16le", "pipe:1",
        ])
        .stdout(Stdio::piped())
        .spawn()?;
    let mut stream = io::BufReader::new(child.stdout.take().ok_or("Audioanalyse fehlgeschlagen")?);
    let mut peaks = vec![0.0f32; 600];
    let mut n = 0u64;
    let mut sample = [0u8; 2];
    loop {
        match stream.read_exact(&mut sample) {
            Ok(()) => {
                let i = (n * 600 / (duration.max(1) as u64 * 2)).min(599) as usize;
                peaks[i] = peaks[i].max(i16::from_le_bytes(sample).unsigned_abs() as f32 / 32768.);
                n += 1;
            }
            Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => break,
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(e.into());
            }
        }
    }
    if !child.wait()?.success() {
        return Err("Audioanalyse fehlgeschlagen".into());
    }
    Ok(peaks)
}

fn interval(a: &Value, duration: i64) -> Result<(i64, i64)> {
    let start = a["start"].as_i64().ok_or("IN fehlt")?;
    let end = a["end"].as_i64().ok_or("OUT fehlt")?;
    if start < 0 || start >= end || end > duration {
        return Err("Ungültiger Schnittbereich".into());
    }
    Ok((start, end))
}

fn render(path: &Path, item: &Value, op: &str, a: &Value) -> Result<()> {
    let target = local(&a["url"])?;
    let ext = if op == "frame" { "png" } else { "mp4" };
    if target
        .extension()
        .and_then(|s| s.to_str())
        .is_none_or(|s| !s.eq_ignore_ascii_case(ext))
    {
        return Err(format!("Dateiendung .{ext} erforderlich").into());
    }
    if target.exists() {
        return Err("Zieldatei existiert bereits".into());
    }
    let tmp = Builder::new()
        .suffix(&format!(".{ext}"))
        .tempfile_in(target.parent().ok_or("Zielordner fehlt")?)?;
    let duration = item["duration_ms"].as_i64().ok_or("Dauer fehlt")?;
    let (start, end) = if op == "frame" {
        let t = a["position"].as_i64().ok_or("Bildposition fehlt")?;
        if !(0..duration).contains(&t) {
            return Err("Bildposition außerhalb des Videos".into());
        }
        (t, duration)
    } else {
        interval(a, duration)?
    };
    let mut cmd = Command::new("ffmpeg");
    cmd.args([
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-ss",
        &format!("{:.3}", start as f64 / 1000.),
        "-i",
    ])
    .arg(path)
    .args(["-map", "0:v:0"]);
    let info = probe(path)?;
    let v = video_stream(&info)?;
    let z = a["size"].as_f64().ok_or("Zoom fehlt")?;
    let x = a["x"].as_f64().ok_or("Ausschnitt fehlt")?;
    let y = a["y"].as_f64().ok_or("Ausschnitt fehlt")?;
    if z <= 0. || z > 1. || x < 0. || y < 0. || x + z > 1.000001 || y + z > 1.000001 {
        return Err("Ungültiger Ausschnitt".into());
    }
    if z < 1. {
        let (mut w, mut h) = (
            v["width"].as_u64().ok_or("Bildbreite fehlt")?,
            v["height"].as_u64().ok_or("Bildhöhe fehlt")?,
        );
        if v["side_data_list"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|s| s["rotation"].as_i64())
            .any(|r| r.rem_euclid(180) == 90)
        {
            std::mem::swap(&mut w, &mut h);
        }
        cmd.args(["-vf",&format!("crop=trunc(iw*{z}/2)*2:trunc(ih*{z}/2)*2:trunc(iw*{x}/2)*2:trunc(ih*{y}/2)*2,hqdn3d=0.6:1.5:0.01:0.01,eq=gamma=1.16:gamma_weight=0.8,unsharp=3:3:0.30:3:3:0,scale={w}:{h}:flags=lanczos")]);
    }
    if op == "frame" {
        cmd.args(["-frames:v", "1", "-c:v", "png"]);
    } else {
        cmd.args([
            "-t",
            &format!("{:.3}", (end - start) as f64 / 1000.),
            "-c:v",
            "libx264",
            "-crf",
            "16",
            "-movflags",
            "+faststart",
        ]);
        if a["audio"] == false {
            cmd.arg("-an");
        } else {
            cmd.args(["-map", "0:a:0?", "-c:a", "aac"]);
            let ranges = item["muted_audio"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|r| {
                    let lo = start.max(r.get(0)?.as_i64()?);
                    let hi = end.min(r.get(1)?.as_i64()?);
                    (lo < hi).then(|| {
                        format!(
                            "gte(t,{:.3})*lt(t,{:.3})",
                            (lo - start) as f64 / 1000.,
                            (hi - start) as f64 / 1000.
                        )
                    })
                })
                .collect::<Vec<_>>();
            if !ranges.is_empty() {
                cmd.args(["-af", &format!("volume=0:enable='{}'", ranges.join("+"))]);
            }
        }
    }
    output(cmd.arg(tmp.path()))?;
    if tmp.as_file().metadata()?.len() == 0 {
        return Err("Export enthält keine Daten".into());
    }
    tmp.persist_noclobber(target)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn audio_edit_and_step_on_demo() -> Result<()> {
        let root = tempfile::tempdir()?;
        let source = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../demo/testvideo-30s.mp4")
            .canonicalize()?;
        let mut studio = Studio::default();
        studio.request("new", &json!({"url":file_url(root.path())?}))?;
        studio.request("import", &json!({"url":file_url(&source)?,"managed":false}))?;
        let selected = studio.request("select", &json!({"index":0}))?;
        assert!(selected["peaks"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v.as_f64().unwrap_or(0.) > 0.01));
        let next = studio.request("step", &json!({"index":0,"position":0,"direction":1}))?;
        assert!(next.as_i64().unwrap() > 0);
        studio.request(
            "audio",
            &json!({"index":0,"audio":true,"add":true,"start":1200,"end":1750}),
        )?;
        let path = root.path().join("exports/test.mp4");
        studio.request(
            "clip",
            &json!({"index":0,"url":file_url(&path)?,"size":1.0,"x":0,"y":0,
            "start":1000,"end":2000,"audio":true}),
        )?;
        let samples = waveform(&path, 1000)?;
        assert!(samples[30..90].iter().any(|v| *v > 0.01));
        assert!(samples[240..340].iter().all(|v| *v < 0.005));
        let list = studio.request("files", &json!({}))?;
        assert_eq!(list[0]["name"], "test.mp4");
        Ok(())
    }

    #[test]
    fn project_and_zoomed_exports() -> Result<()> {
        let root = tempfile::tempdir()?;
        let source = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../demo/testvideo.mp4")
            .canonicalize()?;
        let original = digest(&source)?;
        let mut s = Studio::default();
        let folder = json!({"url":file_url(root.path())?});
        s.request("new", &folder)?;
        assert!(Studio::default().request("open", &folder).is_err());
        let list = s.request("import", &json!({"url":file_url(&source)?,"managed":true}))?;
        assert_eq!(list["media"][0]["sha256"], original);
        let selected = s.request("select", &json!({"index":0}))?;
        assert_eq!(selected["frames"].as_array().unwrap().len(), 12);
        s.request("marks", &json!({"index":0,"start":500,"end":1200}))?;
        s.request(
            "audio",
            &json!({"index":0,"audio":true,"add":true,"start":650,"end":800}),
        )?;
        for (op, name) in [("frame", "view.png"), ("clip", "cut.mp4")] {
            let path = root.path().join("exports").join(name);
            let args = json!({"index":0,"url":file_url(&path)?,"x":0.25,"y":0.25,"size":0.5,
                "position":600,"start":500,"end":1200,"audio":true});
            s.request(op, &args)?;
            let info = probe(&path)?;
            let v = video_stream(&info)?;
            let src = probe(&source)?;
            assert_eq!(v["width"], video_stream(&src)?["width"]);
            assert_eq!(v["height"], video_stream(&src)?["height"]);
            if op == "clip" {
                assert!(
                    (info["format"]["duration"]
                        .as_str()
                        .unwrap()
                        .parse::<f64>()?
                        - 0.700_f64)
                        .abs()
                        < 0.1
                );
            }
            assert!(s.request(op, &args).is_err());
        }
        drop(s);
        let p = Project::open(root.path().to_owned(), false)?;
        assert_eq!(p.data["media"][0]["in_ms"], 500);
        assert_eq!(p.data["media"][0]["muted_audio"], json!([[650, 800]]));
        assert_eq!(digest(&source)?, original);
        Ok(())
    }
}
