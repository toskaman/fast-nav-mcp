use std::fs;
use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::indexer::{detect_lang, extract_file_structure};

const SMALL_FILE_THRESHOLD: usize = 120;

#[derive(Debug, Clone, Deserialize)]
pub struct SliceTarget {
    pub path: String,
    #[serde(default)]
    pub start_line: Option<usize>,
    #[serde(default)]
    pub end_line: Option<usize>,
    #[serde(default)]
    pub symbol: Option<String>,
    #[serde(default)]
    pub context_lines: Option<usize>,
}

pub fn read_slices(root: Option<&Path>, targets: &[SliceTarget]) -> String {
    if targets.is_empty() {
        return "ERR\tno targets provided".into();
    }
    let mut out = String::new();
    for (idx, t) in targets.iter().enumerate() {
        if idx > 0 {
            out.push('\n');
        }
        out.push_str(&read_single_target(root, t));
    }
    out
}

fn resolve_target_path(root: Option<&Path>, raw: &str) -> PathBuf {
    let p = PathBuf::from(raw);
    if p.is_absolute() {
        p
    } else if let Some(r) = root {
        r.join(p)
    } else {
        p
    }
}

fn read_single_target(root: Option<&Path>, t: &SliceTarget) -> String {
    let full = resolve_target_path(root, &t.path);
    let content = match fs::read_to_string(&full) {
        Ok(c) => c,
        Err(e) => return format!("=== {} [ERR] ===\n{}\n", t.path, e),
    };
    let lines: Vec<&str> = content.lines().collect();
    let total = lines.len();
    if total == 0 {
        return format!("=== {} L0/0 [empty] ===\n", t.path);
    }

    // Case 1: Explicit line range requested
    if t.start_line.is_some() || t.end_line.is_some() {
        let ctx = t.context_lines.unwrap_or(0);
        let start = t.start_line.unwrap_or(1).saturating_sub(ctx).max(1);
        let end = t.end_line.unwrap_or(total).saturating_add(ctx).min(total);
        let (s, e) = if start <= end {
            (start, end)
        } else {
            (end, start)
        };
        return format_slice(&t.path, &lines, s, e, "range");
    }

    // Case 2: AST symbol requested
    if let Some(sym_query) = t.symbol.as_deref().filter(|s| !s.trim().is_empty()) {
        let lang = detect_lang(&full);
        let (syms, _) = extract_file_structure(lang, &content);
        let q_low = sym_query.trim().to_ascii_lowercase();

        let matched = syms
            .iter()
            .find(|s| s.name.to_ascii_lowercase() == q_low)
            .or_else(|| {
                syms.iter().find(|s| {
                    let qual = if s.parent.is_empty() {
                        s.name.to_ascii_lowercase()
                    } else {
                        format!("{}.{}", s.parent, s.name).to_ascii_lowercase()
                    };
                    qual == q_low || qual.ends_with(&format!(".{}", q_low))
                })
            })
            .or_else(|| {
                syms.iter()
                    .find(|s| s.name.to_ascii_lowercase().contains(&q_low))
            });

        if let Some(s) = matched {
            let ctx = t.context_lines.unwrap_or(2);
            let start = s.start_line.saturating_sub(ctx).max(1);
            let end = s.end_line.saturating_add(ctx).min(total);
            let note = format!("symbol={}", s.name);
            return format_slice(&t.path, &lines, start, end, &note);
        }

        // Fallback if symbol not found: full file if <= 120 lines, else compact symbol outline
        if total <= SMALL_FILE_THRESHOLD {
            return format_slice(&t.path, &lines, 1, total, "symbol_miss_full_small");
        }
        let mut out = format!(
            "=== {} L0/{} [symbol '{}' not found; outline] ===\n",
            t.path, total, sym_query
        );
        for s in syms.iter().take(40) {
            out.push_str(&format!(
                "  L{}-{} [{}] {}\n",
                s.start_line, s.end_line, s.kind, s.signature
            ));
        }
        return out;
    }

    // Case 3: No explicit range/symbol -> auto-fallback full file if <= 120 lines
    if total <= SMALL_FILE_THRESHOLD {
        format_slice(&t.path, &lines, 1, total, "full<=120L")
    } else {
        let mut out = format_slice(
            &t.path,
            &lines,
            1,
            SMALL_FILE_THRESHOLD,
            "head120_truncated",
        );
        let lang = detect_lang(&full);
        let (syms, _) = extract_file_structure(lang, &content);
        let rest: Vec<_> = syms
            .iter()
            .filter(|s| s.start_line > SMALL_FILE_THRESHOLD)
            .take(25)
            .collect();
        if !rest.is_empty() {
            out.push_str("# REMAINING_SYMBOLS (pass symbol or start_line/end_line)\n");
            for s in rest {
                out.push_str(&format!(
                    "  L{}-{} [{}] {}\n",
                    s.start_line, s.end_line, s.kind, s.signature
                ));
            }
        }
        out
    }
}

fn format_slice(path: &str, lines: &[&str], start: usize, end: usize, note: &str) -> String {
    let total = lines.len();
    let mut out = format!("=== {} L{}-{}/{} [{}] ===\n", path, start, end, total, note);
    for ln in start..=end {
        if let Some(line) = lines.get(ln - 1) {
            out.push_str(&format!("{}|{}\n", ln, line));
        }
    }
    out
}
