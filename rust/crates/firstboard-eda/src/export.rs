use crate::geometry::find_safe_signature_spot;
use crate::model::*;
use crate::parser::{decode_data_str, find_first_epcb};
use anyhow::{bail, Context, Result};
use regex::Regex;
use serde_json::{json, Value};
use std::collections::hash_map::DefaultHasher;
use std::collections::BTreeSet;
use std::fs;
use std::hash::{Hash, Hasher};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

pub const BOM_HEADERS: [&str; 8] = [
    "Comment",
    "Designator",
    "Footprint",
    "LCSC Part #",
    "Quantity",
    "Manufacturer",
    "Manufacturer Part",
    "FirstBoard Soldering Advice",
];

pub(crate) fn bom_csv_string(board: &Board) -> Result<String> {
    let mut writer = csv::WriterBuilder::new()
        .terminator(csv::Terminator::CRLF)
        .from_writer(Vec::new());
    writer.write_record(BOM_HEADERS)?;
    for item in &board.bom {
        writer.write_record([
            item.comment.as_str(),
            item.designator.as_str(),
            item.footprint.as_str(),
            item.lcsc_part.as_str(),
            &item.quantity.to_string(),
            item.manufacturer.as_str(),
            item.manufacturer_part.as_str(),
            item.solder_tip.as_str(),
        ])?;
    }
    let bytes = writer.into_inner()?;
    Ok(String::from_utf8(bytes)?)
}

/// Write the LCSC-compatible CSV using UTF-8 with BOM (UTF-8-SIG) and CRLF rows.
pub fn export_bom_csv<P: AsRef<Path>>(board: &Board, csv_path: P) -> Result<PathBuf> {
    let path = csv_path.as_ref();
    ensure_parent(path)?;
    let mut bytes = vec![0xEF, 0xBB, 0xBF];
    bytes.extend_from_slice(bom_csv_string(board)?.as_bytes());
    fs::write(path, bytes).with_context(|| format!("写入 BOM CSV: {}", path.display()))?;
    Ok(path.to_path_buf())
}

/// Append a real signature shape/record. Geometric DRC failures are deliberately
/// non-blocking and remain available in `board.signature` and the workbench.
pub fn export_signed_project<P: AsRef<Path>>(board: &Board, output_path: P) -> Result<PathBuf> {
    let requested = output_path.as_ref();
    let output = if requested.extension().is_none() {
        match board.source_format.as_str() {
            "oshwhub_json" | "easyeda_std_json" => requested.with_extension("json"),
            "epro2" => requested.with_extension("epro2"),
            "epcb2" => requested.with_extension("epcb2"),
            _ => requested.to_path_buf(),
        }
    } else {
        requested.to_path_buf()
    };
    let default_board;
    let board = if board.signature.is_some() {
        board
    } else {
        let mut clone = board.clone();
        find_safe_signature_spot(&mut clone, &SignaturePreferences::default());
        default_board = clone;
        &default_board
    };
    let signature = board
        .signature
        .as_ref()
        .expect("signature was just generated");
    match board.source_format.as_str() {
        "oshwhub_json" | "easyeda_std_json" => export_signed_json(board, signature, &output)?,
        "epro2" => export_signed_epro2(board, signature, &output)?,
        "eprj3" => export_signed_eprj3(board, signature, &output)?,
        "epcb2" => {
            ensure_parent(&output)?;
            let source = Path::new(&board.source_path);
            let text =
                fs::read_to_string(source).with_context(|| format!("读取 {}", source.display()))?;
            fs::write(&output, append_pro_signature(&text, board, signature)?)
                .with_context(|| format!("写入 {}", output.display()))?;
        }
        other => bail!("不支持的签名工程导出格式: {other}"),
    }
    Ok(output)
}

fn export_signed_json(board: &Board, signature: &SignaturePlacement, output: &Path) -> Result<()> {
    ensure_parent(output)?;
    let mut raw = if board.raw_source.is_object() {
        board.raw_source.clone()
    } else {
        let text = fs::read_to_string(&board.source_path)?;
        serde_json::from_str::<Value>(&text)?
    };
    let was_string;
    let mut ds = if raw.get("pcb_document").and_then(Value::as_object).is_some() {
        let target = raw
            .pointer_mut("/pcb_document/dataStr")
            .context("缺少 pcb_document.dataStr")?;
        was_string = target.is_string();
        decode_data_str(target)?
    } else if raw.get("result").and_then(|v| v.get("dataStr")).is_some() {
        let target = raw
            .pointer_mut("/result/dataStr")
            .context("缺少 result.dataStr")?;
        was_string = target.is_string();
        decode_data_str(target)?
    } else if raw.get("dataStr").is_some() {
        let target = raw.get_mut("dataStr").unwrap();
        was_string = target.is_string();
        decode_data_str(target)?
    } else {
        was_string = false;
        raw.clone()
    };
    let (raw_x, raw_y) = board.local_mm_to_raw(signature.x_mm, signature.y_mm);
    let layer = if signature.side == "bottom" { 4 } else { 3 };
    let id = format!("gge_fb_{:08x}", stable_hash(&signature.text) & 0xffff_ffff);
    let shape = format!(
        "TEXT~L~{}~{}~{}~{}~{}~{}~~{}~{}~~~{}~~",
        raw_x,
        raw_y,
        round_to(signature.stroke_width_mm * MM_TO_STD_UNIT, 3),
        signature.rotation_deg.round() as i32,
        if signature.mirror { 1 } else { 0 },
        layer,
        round_to(signature.font_size_mm * MM_TO_STD_UNIT, 3),
        signature.text,
        id,
    );
    let shapes = ds
        .get_mut("shape")
        .and_then(Value::as_array_mut)
        .context("dataStr.shape 不是数组")?;
    if !board.keep_decorative {
        let decorative_ids: BTreeSet<&str> = board
            .silkscreens
            .iter()
            .filter(|s| s.category == SILK_DECORATIVE && !s.id.is_empty())
            .map(|s| s.id.as_str())
            .collect();
        for value in shapes.iter_mut() {
            let Some(record) = value.as_str() else {
                continue;
            };
            if !record.starts_with("TEXT~") {
                continue;
            }
            let mut parts: Vec<&str> = record.split('~').collect();
            if parts.len() > 13 && decorative_ids.contains(parts[13]) {
                parts[12] = "none";
                *value = Value::String(parts.join("~"));
            }
        }
    }
    shapes.push(Value::String(shape));
    let encoded = if was_string {
        Value::String(serde_json::to_string(&ds)?)
    } else {
        ds
    };
    if raw.get("pcb_document").and_then(Value::as_object).is_some() {
        *raw.pointer_mut("/pcb_document/dataStr").unwrap() = encoded;
    } else if raw.get("result").and_then(|v| v.get("dataStr")).is_some() {
        *raw.pointer_mut("/result/dataStr").unwrap() = encoded;
    } else if raw.get("dataStr").is_some() {
        *raw.get_mut("dataStr").unwrap() = encoded;
    } else {
        raw = encoded;
    }
    fs::write(output, serde_json::to_string_pretty(&raw)?)
        .with_context(|| format!("写入 {}", output.display()))?;
    Ok(())
}

fn export_signed_epro2(board: &Board, signature: &SignaturePlacement, output: &Path) -> Result<()> {
    ensure_parent(output)?;
    let source_file = fs::File::open(&board.source_path)?;
    let mut source = zip::ZipArchive::new(source_file)?;
    let output_file =
        fs::File::create(output).with_context(|| format!("创建 {}", output.display()))?;
    let mut destination = zip::ZipWriter::new(output_file);
    let mut patched = false;
    for index in 0..source.len() {
        let mut entry = source.by_index(index)?;
        let name = entry.name().to_string();
        let options = zip::write::SimpleFileOptions::default()
            .compression_method(entry.compression())
            .unix_permissions(entry.unix_mode().unwrap_or(if entry.is_dir() {
                0o755
            } else {
                0o644
            }));
        if entry.is_dir() {
            destination.add_directory(name, options)?;
            continue;
        }
        destination.start_file(&name, options)?;
        let mut bytes = Vec::new();
        entry.read_to_end(&mut bytes)?;
        let lower = name.to_lowercase();
        if !patched && (lower.ends_with(".epcb2") || lower.ends_with(".epcb")) {
            let text = String::from_utf8(bytes).context("PCB ticket 日志不是 UTF-8")?;
            bytes = append_pro_signature(&text, board, signature)?.into_bytes();
            patched = true;
        }
        destination.write_all(&bytes)?;
    }
    destination.finish()?;
    if !patched {
        bail!("ZIP 中没有可追加签名的 .epcb2 / .epcb");
    }
    Ok(())
}

fn export_signed_eprj3(board: &Board, signature: &SignaturePlacement, output: &Path) -> Result<()> {
    let original = Path::new(&board.source_path);
    let source_dir = if original.is_dir() {
        original
    } else {
        original.parent().context("eprj3 没有父目录")?
    };
    let source_dir = fs::canonicalize(source_dir)
        .with_context(|| format!("规范化源工程目录 {}", source_dir.display()))?;
    let absolute_output = if output.is_absolute() {
        output.to_path_buf()
    } else {
        std::env::current_dir()?.join(output)
    };
    let output_parent = absolute_output
        .parent()
        .context("eprj3 输出路径没有父目录")?;
    fs::create_dir_all(output_parent)
        .with_context(|| format!("创建输出父目录 {}", output_parent.display()))?;
    let normalized_output = if absolute_output.exists() {
        fs::canonicalize(&absolute_output)
            .with_context(|| format!("规范化输出目录 {}", absolute_output.display()))?
    } else {
        let parent = fs::canonicalize(output_parent)
            .with_context(|| format!("规范化输出父目录 {}", output_parent.display()))?;
        let name = absolute_output
            .file_name()
            .context("eprj3 输出路径缺少目录名")?;
        parent.join(name)
    };
    // Never rely on the caller supplying an absolute path: copying a project
    // into itself would recursively discover the newly-created destination.
    if normalized_output == source_dir || normalized_output.starts_with(&source_dir) {
        bail!(
            "签名输出目录不能是源工程目录或其子目录: {}",
            normalized_output.display()
        );
    }
    if normalized_output.exists() && !normalized_output.is_dir() {
        bail!("输出路径已存在且不是目录: {}", normalized_output.display());
    }
    copy_directory_contents(&source_dir, &normalized_output)?;
    let pcb =
        find_first_epcb(&normalized_output).context("复制后的工程中未找到 PCB ticket 日志")?;
    let text = fs::read_to_string(&pcb)?;
    fs::write(&pcb, append_pro_signature(&text, board, signature)?)?;
    Ok(())
}

fn copy_directory_contents(source: &Path, destination: &Path) -> Result<()> {
    fs::create_dir_all(destination)?;
    for entry in fs::read_dir(source)? {
        let entry = entry?;
        let target = destination.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_directory_contents(&entry.path(), &target)?;
        } else if entry.file_type()?.is_file() {
            fs::copy(entry.path(), target)?;
        }
    }
    Ok(())
}

fn append_pro_signature(
    text: &str,
    board: &Board,
    signature: &SignaturePlacement,
) -> Result<String> {
    static TICKET_RE: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    let re = TICKET_RE.get_or_init(|| Regex::new(r#""ticket"\s*:\s*(\d+)"#).unwrap());
    let next_ticket = re
        .captures_iter(text)
        .filter_map(|c| c.get(1)?.as_str().parse::<i64>().ok())
        .max()
        .unwrap_or(100)
        + 1;
    let id = format!(
        "{:016x}",
        stable_hash(&format!("firstboard:{}:{next_ticket}", signature.text))
    );
    let (x, y) = board.local_mm_to_raw(signature.x_mm, signature.y_mm);
    let head = json!({"type": "STRING", "ticket": next_ticket, "id": id});
    let body = json!({
        "partitionId": "",
        "groupId": 0,
        "layerId": signature.layer_id_pro,
        "x": x,
        "y": y,
        "text": signature.text,
        "fontFamily": "default",
        "fontSize": signature.font_size_pro_mil,
        "strokeWidth": signature.stroke_width_pro_mil,
        "bold": 0,
        "italic": 0,
        "origin": "CENTER_MIDDLE",
        "angle": signature.rotation_deg,
        "reverse": false,
        "expansion": 0,
        "mirror": signature.mirror,
        "locked": false,
        "zIndex": -1,
    });
    let mut stripped = text.trim_end_matches(['\r', '\n']).to_string();
    if !stripped.ends_with('|') {
        stripped.push('|');
    }
    stripped.push('\n');
    stripped.push_str(&serde_json::to_string(&head)?);
    stripped.push_str("||");
    stripped.push_str(&serde_json::to_string(&body)?);
    stripped.push('|');
    Ok(stripped)
}

fn stable_hash<T: Hash>(value: &T) -> u64 {
    let mut hasher = DefaultHasher::new();
    value.hash(&mut hasher);
    hasher.finish()
}

pub(crate) fn ensure_parent(path: &Path) -> Result<()> {
    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(parent).with_context(|| format!("创建目录 {}", parent.display()))?;
    }
    Ok(())
}
