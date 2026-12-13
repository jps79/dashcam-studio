use crate::studio::{Result, Studio};
use qmetaobject::{prelude::*, QPointer};
use serde_json::Value;
use std::{cell::RefCell, io::Write, sync::mpsc};
use url::Url;

#[derive(QObject, Default)]
struct Backend {
    base: qt_base_class!(trait QObject),
    completed: qt_signal!(operation: QString, data: QString, error: QString),
    sender: Option<mpsc::Sender<(String, String)>>,
    request: qt_method!(
        fn request(&mut self, operation: String, data: String) {
            if self.sender.is_none() {
                let (send, receive) = mpsc::channel::<(String, String)>();
                self.sender = Some(send);
                let pointer = QPointer::from(&*self);
                let report = qmetaobject::queued_callback(
                    move |(op, data, error): (String, String, String)| {
                        if let Some(obj) = pointer.as_pinned() {
                            obj.borrow().completed(op.into(), data.into(), error.into());
                        }
                    },
                );
                std::thread::spawn(move || {
                    let mut studio = Studio::default();
                    for (op, data) in receive {
                        let result = (|| -> Result<Value> {
                            studio.request(&op, &serde_json::from_str(&data)?)
                        })();
                        match result {
                            Ok(data) => report((op, data.to_string(), String::new())),
                            Err(e) => report((op, String::new(), e.to_string())),
                        }
                    }
                });
            }
            let _ = self.sender.as_ref().unwrap().send((operation, data));
        }
    ),
}

qmetaobject::qrc!(resources, "ui" as "studio" { "Studio.qml", "Analysis.qml" });

pub fn launch(project: Option<&std::path::Path>) -> Result<()> {
    resources();
    let mut shader = tempfile::Builder::new().suffix(".qsb").tempfile()?;
    shader.write_all(include_bytes!(concat!(
        env!("OUT_DIR"),
        "/analysis.frag.qsb"
    )))?;
    shader.flush()?;
    let backend = RefCell::new(Backend::default());
    let mut engine = QmlEngine::new();
    engine.set_object_property("backend".into(), unsafe {
        qmetaobject::QObjectPinned::new(&backend)
    });
    let url = Url::from_file_path(shader.path()).map_err(|_| "Shaderpfad ungültig")?;
    engine.set_property("analysisShader".into(), QString::from(url.as_str()).into());
    engine.load_url(qmetaobject::QUrl::from(QString::from(
        "qrc:/studio/Studio.qml",
    )));
    let folder = match project {
        Some(path) => Url::from_directory_path(path.canonicalize()?)
            .map_err(|_| "Projektordner ungültig")?
            .to_string(),
        None => String::new(),
    };
    if !engine
        .invoke_method("startStudio".into(), &[QString::from(folder).into()])
        .to_bool()
    {
        return Err("Rust-Oberfläche konnte nicht geladen werden".into());
    }
    engine.exec();
    Ok(())
}
