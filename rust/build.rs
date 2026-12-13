use std::{env, path::PathBuf, process::Command};

fn main() {
    if env::var_os("CARGO_FEATURE_DESKTOP").is_none() {
        return;
    }
    println!("cargo:rerun-if-changed=ui/analysis.frag");
    println!("cargo:rerun-if-env-changed=QMAKE");
    let qmake = env::var_os("QMAKE").unwrap_or_else(|| "qmake6".into());
    let query = Command::new(qmake)
        .args(["-query", "QT_HOST_BINS"])
        .output()
        .expect("Qt 6 qmake erforderlich (QMAKE)");
    assert!(query.status.success(), "Qt-Werkzeugpfad fehlt");
    let tool = PathBuf::from(String::from_utf8_lossy(&query.stdout).trim()).join("qsb");
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("analysis.frag.qsb");
    assert!(
        Command::new(tool)
            .args(["--qt6", "-o"])
            .arg(output)
            .arg("ui/analysis.frag")
            .status()
            .expect("Qt Shader Tools (qsb) erforderlich")
            .success(),
        "Shader-Kompilierung fehlgeschlagen"
    );
}
