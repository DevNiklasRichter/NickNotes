//! Extracts the sections of a .onepkg (a CAB file) with checked paths and sizes.

use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};

const MAX_FILES: usize = 10_000;
const MAX_TOTAL_BYTES: u64 = 4 * 1024 * 1024 * 1024;

pub fn unpack(source: &Path, output: &Path) -> Result<(), String> {
    unpack_limited(source, output, MAX_FILES, MAX_TOTAL_BYTES)
}

fn unpack_limited(
    source: &Path,
    output: &Path,
    max_files: usize,
    max_bytes: u64,
) -> Result<(), String> {
    let open = || File::open(source).map_err(|error| format!("cannot open package: {error}"));
    let mut cabinet =
        cab::Cabinet::new(open()?).map_err(|error| format!("not a readable package: {error}"))?;
    let entries: Vec<(String, u64)> = cabinet
        .folder_entries()
        .flat_map(|folder| folder.file_entries())
        .map(|entry| {
            (
                entry.name().to_string(),
                u64::from(entry.uncompressed_size()),
            )
        })
        .collect();
    if entries.len() > max_files {
        return Err("package has too many files".into());
    }
    let mut remaining = max_bytes;
    for (name, size) in entries {
        let Some(relative) = safe_relative_path(&name) else {
            return Err("package contains an unsafe path".into());
        };
        if !wanted(&relative) {
            continue;
        }
        remaining = remaining.checked_sub(size).ok_or("package is too large")?;
        let target = output.join(&relative);
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|error| format!("cannot create folder: {error}"))?;
        }
        let reader = cabinet
            .read_file(&name)
            .map_err(|error| format!("damaged package: {error}"))?;
        let mut file =
            File::create_new(&target).map_err(|error| format!("cannot write file: {error}"))?;
        // The size in the header is not trusted: never write more than it says.
        let copied = io::copy(&mut reader.take(size), &mut file)
            .map_err(|error| format!("damaged package: {error}"))?;
        if copied != size {
            return Err("damaged package: a file is incomplete".into());
        }
    }
    Ok(())
}

/// Only what the import reads: sections, tables of contents and file data next to them.
fn wanted(path: &Path) -> bool {
    let extension = path
        .extension()
        .map(|value| value.to_string_lossy().to_lowercase());
    matches!(extension.as_deref(), Some("one" | "onetoc2"))
        || path.components().any(|part| {
            part.as_os_str()
                .to_string_lossy()
                .to_lowercase()
                .ends_with("onefiles")
        })
}

/// Turns an archive name into a relative path that is valid on Windows; None for anything that
/// would leave the output folder.
fn safe_relative_path(name: &str) -> Option<PathBuf> {
    let mut path = PathBuf::new();
    for part in name.split(['/', '\\']) {
        if part == "." || part.is_empty() {
            continue;
        }
        if part == ".." || part.contains(':') {
            return None;
        }
        let clean: String = part
            .chars()
            .map(|c| {
                if c.is_control() || "<>\"|?*".contains(c) {
                    '_'
                } else {
                    c
                }
            })
            .collect();
        let clean = clean.trim_end_matches(['.', ' ']);
        if clean.is_empty() {
            return None;
        }
        let stem = clean.split('.').next().unwrap_or("").to_ascii_uppercase();
        let reserved = matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL")
            || (stem.len() == 4
                && (stem.starts_with("COM") || stem.starts_with("LPT"))
                && stem.ends_with(|c: char| c.is_ascii_digit()));
        path.push(if reserved {
            format!("_{clean}")
        } else {
            clean.to_string()
        });
    }
    (!path.as_os_str().is_empty()).then_some(path)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn folder(name: &str) -> PathBuf {
        let path =
            std::env::temp_dir().join(format!("onenote-reader-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).unwrap();
        path
    }

    fn package(folder: &Path, files: &[(&str, &[u8])]) -> PathBuf {
        let mut builder = cab::CabinetBuilder::new();
        let cabinet_folder = builder.add_folder(cab::CompressionType::MsZip);
        for (name, _) in files {
            cabinet_folder.add_file(*name);
        }
        let path = folder.join("Büro Notizen.onepkg");
        let mut writer = builder.build(File::create(&path).unwrap()).unwrap();
        let mut index = 0;
        while let Some(mut file) = writer.next_file().unwrap() {
            file.write_all(files[index].1).unwrap();
            index += 1;
        }
        writer.finish().unwrap();
        path
    }

    #[test]
    fn extracts_sections_and_keeps_groups() {
        let root = folder("extract");
        let source = package(
            &root,
            &[
                ("Gruppe ä\\Abschnitt.one", b"inhalt"),
                ("Open.onetoc2", b"t"),
                ("fremd.exe", b"x"),
            ],
        );
        let output = root.join("aus gabe");
        unpack(&source, &output).unwrap();
        assert_eq!(
            fs::read(output.join("Gruppe ä").join("Abschnitt.one")).unwrap(),
            b"inhalt"
        );
        assert!(!output.join("fremd.exe").exists());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn rejects_paths_that_leave_the_folder() {
        for name in ["..\\a.one", "a/../../b.one", "C:\\a.one", "a\\b:c.one"] {
            assert_eq!(safe_relative_path(name), None, "{name}");
        }
        assert_eq!(
            safe_relative_path("\\a\\CON.one"),
            Some(PathBuf::from("a").join("_CON.one"))
        );
        let root = folder("escape");
        let source = package(&root, &[("..\\draussen.one", b"x")]);
        assert!(unpack(&source, &root.join("out")).is_err());
        assert!(!root.join("draussen.one").exists());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn enforces_limits_and_rejects_garbage() {
        let root = folder("limits");
        let source = package(&root, &[("a.one", &[0; 100]), ("b.one", &[0; 100])]);
        assert!(unpack_limited(&source, &root.join("a"), 1, 1000).is_err());
        assert!(unpack_limited(&source, &root.join("b"), 10, 150).is_err());
        let garbage = root.join("kaputt.onepkg");
        fs::write(&garbage, b"MSCF nonsense").unwrap();
        assert!(unpack(&garbage, &root.join("c")).is_err());
        fs::remove_dir_all(root).unwrap();
    }
}
