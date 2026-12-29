//! Turns one section file into `section.json` plus media files with names of our own.
//! The conversion to Markdown happens in the Python service.

use onenote_parser::Parser;
use onenote_parser::contents::{
    Content, EmbeddedFile, Image, NoteTag, OutlineElement, OutlineItem, RichText, Table,
};
use onenote_parser::page::{Page, PageContent};
use onenote_parser::section::Section;
use serde_json::{Value, json};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::Path;
use typed_path::{PathType, TypedPath};

const MAX_MEDIA_FILE: u64 = 50 * 1024 * 1024;
const MAX_MEDIA_TOTAL: u64 = 1024 * 1024 * 1024;
const MAX_MEDIA_COUNT: usize = 5_000;
/// Deeper outlines are flattened; the reader of the JSON works recursively.
const MAX_DEPTH: usize = 40;

/// Completion time of a tag in seconds since 1970. The parser does not export the type of this time.
type Completed<'a> = &'a dyn Fn(&NoteTag) -> Option<i64>;

struct Media<'a> {
    folder: &'a Path,
    count: usize,
    bytes: u64,
    error: Option<String>,
}

impl Media<'_> {
    /// Returns the file name, or None if the data is missing or too large.
    fn save(&mut self, data: Box<dyn Read>) -> Option<String> {
        if self.count >= MAX_MEDIA_COUNT || self.bytes >= MAX_MEDIA_TOTAL {
            return None;
        }
        let name = format!("m{:05}.bin", self.count + 1);
        let path = self.folder.join(&name);
        let copied = File::create_new(&path)
            .and_then(|mut file| io::copy(&mut data.take(MAX_MEDIA_FILE + 1), &mut file));
        match copied {
            Ok(size) if size > 0 && size <= MAX_MEDIA_FILE => {
                self.count += 1;
                self.bytes += size;
                Some(name)
            }
            Ok(_) => {
                let _ = fs::remove_file(&path);
                None
            }
            Err(error) => {
                let _ = fs::remove_file(&path);
                self.error = Some(error.to_string());
                None
            }
        }
    }
}

pub fn read(source: &Path, output: &Path) -> Result<(), String> {
    let text = source.to_str().ok_or("path is not valid text")?;
    let kind = if cfg!(windows) {
        PathType::Windows
    } else {
        PathType::Unix
    };
    let section = Parser::new()
        .parse_section(TypedPath::new(text.as_bytes(), kind))
        .map_err(|error| format!("cannot read section: {error}"))?;
    fs::create_dir_all(output).map_err(|error| format!("cannot create folder: {error}"))?;
    let result = convert(&section, output)?;
    let file = File::create(output.join("section.json"))
        .map_err(|error| format!("cannot write result: {error}"))?;
    serde_json::to_writer(io::BufWriter::new(file), &result)
        .map_err(|error| format!("cannot write result: {error}"))
}

fn convert(section: &Section, output: &Path) -> Result<Value, String> {
    let mut media = Media {
        folder: output,
        count: 0,
        bytes: 0,
        error: None,
    };
    let pages: Vec<Value> = section
        .page_series()
        .iter()
        .flat_map(|series| series.pages())
        .map(|page| convert_page(page, &mut media))
        .collect();
    if let Some(error) = media.error {
        return Err(format!("cannot write media: {error}"));
    }
    // Only the number: the messages of the parser are not meant for users.
    Ok(json!({ "pages": pages, "unreadable": section.report().warnings().len() }))
}

fn convert_page(page: &Page, media: &mut Media) -> Value {
    let created = page.created_time();
    // The closure names the time type of the parser, which the crate does not export: it converts
    // to the same type as the page times.
    let completed = |tag: &NoteTag| {
        tag.completed_at()
            .map(|time| same_type(created, time.into()).unix_timestamp())
    };
    let objects: Vec<Value> = page
        .contents()
        .iter()
        .map(|content| match content {
            PageContent::Outline(outline) => {
                let elements = items(outline.items(), &completed, media, 0);
                json!({
                    "x": outline.offset_horizontal(),
                    "y": outline.offset_vertical(),
                    "elements": elements,
                })
            }
            PageContent::Image(image) => {
                let tags = image
                    .note_tags()
                    .iter()
                    .map(|tag| tag_value(tag, &completed))
                    .collect();
                object(
                    image.offset_horizontal(),
                    image.offset_vertical(),
                    tags,
                    image_value(image, media),
                )
            }
            PageContent::EmbeddedFile(file) => {
                let tags = file
                    .note_tags()
                    .iter()
                    .map(|tag| tag_value(tag, &completed))
                    .collect();
                object(
                    file.offset_horizontal(),
                    file.offset_vertical(),
                    tags,
                    file_value(file, media),
                )
            }
            PageContent::Ink(_) => object(None, None, Vec::new(), json!({ "type": "ink" })),
            _ => object(None, None, Vec::new(), json!({ "type": "unknown" })),
        })
        .collect();
    json!({
        "id": page.link_target_id().to_uppercase(),
        "title": page.title_text().unwrap_or_default(),
        "level": page.level(),
        "created": created.unix_timestamp(),
        "updated": page.updated_time().unix_timestamp(),
        "objects": objects,
    })
}

fn same_type<T>(_: T, value: T) -> T {
    value
}

/// A picture or file placed directly on the page, in the shape of a paragraph.
fn object(x: Option<f32>, y: Option<f32>, tags: Vec<Value>, content: Value) -> Value {
    let element =
        json!({ "style": "", "list": null, "tags": tags, "contents": [content], "children": [] });
    json!({ "x": x, "y": y, "elements": [element] })
}

fn items(
    list: &[OutlineItem],
    completed: Completed,
    media: &mut Media,
    depth: usize,
) -> Vec<Value> {
    let mut result = Vec::new();
    for item in list {
        match item {
            OutlineItem::Element(element) => {
                push_element(element, completed, media, depth, &mut result)
            }
            // An indentation without a paragraph of its own: the content simply follows.
            OutlineItem::Group(group) => {
                result.extend(items(group.outlines(), completed, media, depth))
            }
        }
    }
    result
}

fn push_element(
    element: &OutlineElement,
    completed: Completed,
    media: &mut Media,
    depth: usize,
    result: &mut Vec<Value>,
) {
    let mut tags = Vec::new();
    let mut contents = Vec::new();
    let mut style = String::new();
    for content in element.contents() {
        match content {
            Content::RichText(text) => {
                tags.extend(text.note_tags().iter().map(|tag| tag_value(tag, completed)));
                if let Some(id) = text.paragraph_style().style_id() {
                    style = id.to_lowercase();
                }
                contents.push(text_value(text));
                for _ in text.embedded_objects() {
                    contents.push(json!({ "type": "ink" }));
                }
            }
            Content::Image(image) => {
                tags.extend(
                    image
                        .note_tags()
                        .iter()
                        .map(|tag| tag_value(tag, completed)),
                );
                contents.push(image_value(image, media));
            }
            Content::EmbeddedFile(file) => {
                tags.extend(file.note_tags().iter().map(|tag| tag_value(tag, completed)));
                contents.push(file_value(file, media));
            }
            Content::Table(table) => {
                tags.extend(
                    table
                        .note_tags()
                        .iter()
                        .map(|tag| tag_value(tag, completed)),
                );
                contents.push(table_value(table, completed, media, depth));
            }
            Content::Ink(_) => contents.push(json!({ "type": "ink" })),
            _ => contents.push(json!({ "type": "unknown" })),
        }
    }
    let list = element.list_contents().first().map(|list| {
        // U+FFFD followed by the number style marks a numbered list.
        let numbered = list.list_format().contains(&'\u{fffd}');
        json!({ "numbered": numbered, "start": list.list_restart() })
    });
    let mut children = items(element.children(), completed, media, depth + 1);
    let deeper = if depth >= MAX_DEPTH {
        std::mem::take(&mut children)
    } else {
        Vec::new()
    };
    result.push(json!({ "style": style, "list": list, "tags": tags, "contents": contents, "children": children }));
    result.extend(deeper);
}

fn tag_value(tag: &NoteTag, completed: Completed) -> Value {
    let status = tag.item_status();
    let definition = tag.definition();
    json!({
        "label": definition.map(|definition| definition.label()).unwrap_or_default(),
        "checkbox": status.task_tag() || definition.is_some_and(|definition| format!("{:?}", definition.shape()).contains("CheckBox")),
        "done": status.completed(),
        "completed": completed(tag),
    })
}

fn text_value(text: &RichText) -> Value {
    let units: Vec<u16> = text.text().encode_utf16().collect();
    let links: Vec<(usize, usize, String)> = text
        .hyperlinks()
        .iter()
        .map(|link| {
            (
                link.start() as usize,
                link.end() as usize,
                link.target().to_string(),
            )
        })
        .collect();
    let formats: Vec<Format> = text
        .text_run_formatting()
        .iter()
        .map(|style| Format {
            bold: style.bold(),
            italic: style.italic(),
            strike: style.strikethrough(),
            hidden: style.hidden(),
            font: style.font().unwrap_or_default().to_string(),
        })
        .collect();
    let ends: Vec<usize> = text
        .text_run_indices()
        .iter()
        .map(|&end| end as usize)
        .collect();
    json!({ "type": "text", "runs": runs(&units, &ends, &formats, &links) })
}

#[derive(Default)]
struct Format {
    bold: bool,
    italic: bool,
    strike: bool,
    hidden: bool,
    font: String,
}

/// Splits the text where the formatting or the link changes. All positions count UTF-16 units.
fn runs(
    units: &[u16],
    ends: &[usize],
    formats: &[Format],
    links: &[(usize, usize, String)],
) -> Vec<Value> {
    let mut cuts: Vec<usize> = ends
        .iter()
        .copied()
        .chain(links.iter().flat_map(|link| [link.0, link.1]))
        .collect();
    cuts.push(units.len());
    cuts.retain(|&cut| cut > 0 && cut <= units.len());
    cuts.sort_unstable();
    cuts.dedup();
    let plain = Format::default();
    let mut result = Vec::new();
    let mut start = 0;
    for cut in cuts {
        let index = ends.partition_point(|&end| end <= start);
        let format = formats.get(index).or(formats.last()).unwrap_or(&plain);
        if !format.hidden {
            // Vertical tab is the line break inside a paragraph.
            let part: String = String::from_utf16_lossy(&units[start..cut])
                .replace('\u{b}', "\n")
                .chars()
                .filter(|&c| !c.is_control() || c == '\n' || c == '\t')
                .collect();
            if !part.is_empty() {
                let link = links
                    .iter()
                    .find(|link| link.0 <= start && start < link.1)
                    .map(|link| link.2.as_str());
                result.push(json!({
                    "text": part,
                    "bold": format.bold,
                    "italic": format.italic,
                    "strike": format.strike,
                    "font": format.font,
                    "link": link,
                }));
            }
        }
        start = cut;
    }
    result
}

fn image_value(image: &Image, media: &mut Media) -> Value {
    json!({
        "type": "image",
        "file": image.read().and_then(|data| media.save(data)),
        "name": image.image_filename().unwrap_or_default(),
        "alt": image.alt_text().unwrap_or_default(),
    })
}

fn file_value(file: &EmbeddedFile, media: &mut Media) -> Value {
    let too_large = file.size() > MAX_MEDIA_FILE;
    json!({
        "type": "file",
        "file": if too_large { None } else { media.save(file.read()) },
        "name": file.filename(),
        "tooLarge": too_large,
    })
}

fn table_value(table: &Table, completed: Completed, media: &mut Media, depth: usize) -> Value {
    let rows: Vec<Vec<Vec<Value>>> = table
        .contents()
        .iter()
        .map(|row| {
            row.contents()
                .iter()
                .map(|cell| {
                    let mut elements = Vec::new();
                    if depth < MAX_DEPTH {
                        for element in cell.contents() {
                            push_element(element, completed, media, depth + 1, &mut elements);
                        }
                    }
                    elements
                })
                .collect()
        })
        .collect();
    json!({ "type": "table", "rows": rows })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn utf16(text: &str) -> Vec<u16> {
        text.encode_utf16().collect()
    }

    #[test]
    fn splits_runs_at_formatting_and_links_in_utf16_positions() {
        let text = utf16("😀 fett HYPERLINK Seite\u{b}neu");
        let formats = [
            Format::default(),
            Format {
                bold: true,
                ..Format::default()
            },
            Format {
                hidden: true,
                ..Format::default()
            },
            Format::default(),
        ];
        let links = [(18, 23, "https://example.org".to_string())];
        let result = runs(&text, &[3, 8, 18], &formats, &links);
        let texts: Vec<&str> = result
            .iter()
            .map(|run| run["text"].as_str().unwrap())
            .collect();
        assert_eq!(texts, ["😀 ", "fett ", "Seite", "\nneu"]);
        assert_eq!(result[1]["bold"], true);
        assert_eq!(result[2]["link"], "https://example.org");
        assert!(result[3]["link"].is_null());
    }

    #[test]
    fn empty_and_damaged_files_are_errors() {
        let root =
            std::env::temp_dir().join(format!("onenote-reader-section-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        for (name, content) in [("leer.one", vec![]), ("Müll Datei.one", vec![7; 4096])] {
            let path = root.join(name);
            fs::write(&path, content).unwrap();
            assert!(read(&path, &root.join("out")).is_err(), "{name}");
        }
        fs::remove_dir_all(root).unwrap();
    }
}
