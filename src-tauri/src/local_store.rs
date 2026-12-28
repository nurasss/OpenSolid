//! NOT USED BY THE APPLICATION (SLD-DESK-JOURNAL): the interface keeps unsent edits in the storage of the webview
//! and the server writes SQLite transactions. Kept with its tests until it is connected or removed.
//!
//! Atomic local persistence & SYNC-11 outbox transaction journal for OpenSolid Desktop.
//!
//! Guarantees all-or-nothing durability for `(document, outbox)` commits (LOC-01..04):
//! 1. Pre-validates and prepares the `.cache` journal directory BEFORE touching `documents/`.
//! 2. Writes and fsyncs a single intent journal (`.cache/tx.journal`) containing checksums,
//!    new document bytes, previous document bytes (if any), and the complete new outbox content.
//! 3. Writes & fsyncs temp files for both outbox and document with read-back length verification.
//! 4. Commits atomically with rollback of the document if the outbox commit fails.
//! 5. Removes `.cache/tx.journal` once both files are durable; on restart,
//!    `recover_incomplete_transactions()` repairs any interrupted commit.

use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

const JOURNAL_MAGIC: &[u8] = b"OSJ1";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OutboxEntry {
    pub operation_key: String,
    pub base_rev: u32,
    pub semantic_fingerprint: String,
    pub payload_json: String,
}

fn fnv1a_64(bytes: &[u8]) -> u64 {
    let mut hash: u64 = 0xcbf29ce484222325;
    for &b in bytes {
        hash ^= b as u64;
        hash = hash.wrapping_mul(0x100000001b3);
    }
    hash
}

fn sync_dir_best_effort(path: &Path) {
    if let Some(parent) = path.parent() {
        if let Ok(dir) = File::open(parent) {
            let _ = dir.sync_all();
        }
    }
}

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c => out.push(c),
        }
    }
    out
}

fn write_and_verify_tmp(tmp_path: &Path, bytes: &[u8]) -> io::Result<()> {
    {
        let mut f = File::create(tmp_path)?;
        f.write_all(bytes)?;
        f.flush()?;
        f.sync_all()?;
    }
    let meta = fs::metadata(tmp_path)?;
    if meta.len() != bytes.len() as u64 {
        let _ = fs::remove_file(tmp_path);
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "temp file size verification failed",
        ));
    }
    let mut verify_buf = Vec::with_capacity(bytes.len());
    File::open(tmp_path)?.read_to_end(&mut verify_buf)?;
    if fnv1a_64(&verify_buf) != fnv1a_64(bytes) {
        let _ = fs::remove_file(tmp_path);
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "temp file checksum verification failed",
        ));
    }
    Ok(())
}

pub fn atomic_write_verified(target: &Path, bytes: &[u8]) -> io::Result<()> {
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp_path: PathBuf = target.with_extension("tmp_writing");
    write_and_verify_tmp(&tmp_path, bytes)?;
    fs::rename(&tmp_path, target)?;
    sync_dir_best_effort(target);
    Ok(())
}

fn ensure_directory(dir: &Path) -> io::Result<()> {
    if dir.exists() {
        if !dir.is_dir() {
            return Err(io::Error::new(
                io::ErrorKind::NotADirectory,
                format!("Expected directory at {}", dir.display()),
            ));
        }
        return Ok(());
    }
    fs::create_dir_all(dir)
}

fn encode_journal(doc_id: &str, new_doc: &[u8], new_outbox: &[u8], old_doc: Option<&[u8]>) -> Vec<u8> {
    let mut buf = Vec::new();
    buf.extend_from_slice(JOURNAL_MAGIC);
    let doc_id_b = doc_id.as_bytes();
    buf.extend_from_slice(&(doc_id_b.len() as u32).to_le_bytes());
    buf.extend_from_slice(doc_id_b);
    buf.extend_from_slice(&(new_doc.len() as u64).to_le_bytes());
    buf.extend_from_slice(new_doc);
    buf.extend_from_slice(&(new_outbox.len() as u64).to_le_bytes());
    buf.extend_from_slice(new_outbox);
    match old_doc {
        Some(prev) => {
            buf.push(1);
            buf.extend_from_slice(&(prev.len() as u64).to_le_bytes());
            buf.extend_from_slice(prev);
        }
        None => buf.push(0),
    }
    let checksum = fnv1a_64(&buf);
    buf.extend_from_slice(&checksum.to_le_bytes());
    buf
}

fn read_u32(slice: &[u8], pos: &mut usize) -> Option<u32> {
    let end = pos.checked_add(4)?;
    let arr: [u8; 4] = slice.get(*pos..end)?.try_into().ok()?;
    *pos = end;
    Some(u32::from_le_bytes(arr))
}

fn read_u64(slice: &[u8], pos: &mut usize) -> Option<u64> {
    let end = pos.checked_add(8)?;
    let arr: [u8; 8] = slice.get(*pos..end)?.try_into().ok()?;
    *pos = end;
    Some(u64::from_le_bytes(arr))
}

/// Recover any interrupted commit recorded in `.cache/tx.journal`.
/// Returns Ok(true) if a transaction was recovered, Ok(false) if workspace was clean.
pub fn recover_incomplete_transactions(workspace_dir: &Path) -> io::Result<bool> {
    let journal_path = workspace_dir.join(".cache").join("tx.journal");
    if !journal_path.exists() {
        return Ok(false);
    }
    let raw = fs::read(&journal_path)?;
    if raw.len() < JOURNAL_MAGIC.len() + 8 {
        // Corrupt truncated journal before commit completed: safely discard journal.
        let _ = fs::remove_file(&journal_path);
        return Ok(false);
    }
    let body = &raw[..raw.len() - 8];
    let mut cpos = raw.len() - 8;
    let expected_sum = match read_u64(&raw, &mut cpos) {
        Some(v) => v,
        None => {
            let _ = fs::remove_file(&journal_path);
            return Ok(false);
        }
    };
    if fnv1a_64(body) != expected_sum || !body.starts_with(JOURNAL_MAGIC) {
        let _ = fs::remove_file(&journal_path);
        return Ok(false);
    }
    let mut pos = JOURNAL_MAGIC.len();
    let id_len = match read_u32(body, &mut pos) {
        Some(v) => v as usize,
        None => return Ok(false),
    };
    let doc_id = std::str::from_utf8(body.get(pos..pos + id_len).unwrap_or(b""))
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid doc_id in journal"))?;
    pos += id_len;
    let doc_len = match read_u64(body, &mut pos) {
        Some(v) => v as usize,
        None => return Ok(false),
    };
    let new_doc = body
        .get(pos..pos + doc_len)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "truncated doc in journal"))?;
    pos += doc_len;
    let obx_len = match read_u64(body, &mut pos) {
        Some(v) => v as usize,
        None => return Ok(false),
    };
    let new_obx = body
        .get(pos..pos + obx_len)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "truncated outbox in journal"))?;

    // Roll forward atomically so BOTH document and outbox reflect the committed pair.
    let doc_path = workspace_dir.join("documents").join(format!("{doc_id}.json"));
    let outbox_path = workspace_dir.join(".cache").join("outbox.jsonl");
    atomic_write_verified(&outbox_path, new_obx)?;
    atomic_write_verified(&doc_path, new_doc)?;
    let _ = fs::remove_file(&journal_path);
    sync_dir_best_effort(&journal_path);
    Ok(true)
}

/// Commit snapshot + outbox journal line together with full rollback & crash recovery (SYNC-11, LOC-01).
pub fn commit_local_transaction(
    workspace_dir: &Path,
    doc_id: &str,
    snapshot_json: &str,
    outbox: &OutboxEntry,
) -> io::Result<()> {
    let docs_dir = workspace_dir.join("documents");
    let cache_dir = workspace_dir.join(".cache");

    // 1. Pre-flight check BOTH directories BEFORE modifying either file!
    ensure_directory(&cache_dir)?;
    ensure_directory(&docs_dir)?;

    let doc_path = docs_dir.join(format!("{doc_id}.json"));
    let outbox_path = cache_dir.join("outbox.jsonl");
    let journal_path = cache_dir.join("tx.journal");
    let doc_tmp = docs_dir.join(format!("{doc_id}.json.tmp_writing"));
    let outbox_tmp = cache_dir.join("outbox.jsonl.tmp_writing");

    // 2. Read existing outbox strictly (do NOT treat I/O permission/read error as empty!)
    let mut existing = if outbox_path.exists() {
        fs::read_to_string(&outbox_path)?
    } else {
        String::new()
    };
    let old_doc = if doc_path.exists() {
        Some(fs::read(&doc_path)?)
    } else {
        None
    };

    let line = format!(
        "{{\"operationKey\":\"{}\",\"baseRev\":{},\"fingerprint\":\"{}\",\"payload\":{}}}\n",
        json_escape(&outbox.operation_key),
        outbox.base_rev,
        json_escape(&outbox.semantic_fingerprint),
        outbox.payload_json
    );
    existing.push_str(&line);

    let new_doc_bytes = snapshot_json.as_bytes();
    let new_obx_bytes = existing.as_bytes();

    // 3. Persist fsync'd write-ahead journal containing BOTH targets + rollback image.
    let journal_bytes = encode_journal(doc_id, new_doc_bytes, new_obx_bytes, old_doc.as_deref());
    atomic_write_verified(&journal_path, &journal_bytes)?;

    // 4. Stage and verify BOTH temp files before either final rename.
    if let Err(err) = write_and_verify_tmp(&outbox_tmp, new_obx_bytes) {
        let _ = fs::remove_file(&journal_path);
        return Err(err);
    }
    if let Err(err) = write_and_verify_tmp(&doc_tmp, new_doc_bytes) {
        let _ = fs::remove_file(&outbox_tmp);
        let _ = fs::remove_file(&journal_path);
        return Err(err);
    }

    // 5. Commit outbox first, then document; roll back outbox if document rename fails.
    if let Err(err) = fs::rename(&outbox_tmp, &outbox_path) {
        let _ = fs::remove_file(&outbox_tmp);
        let _ = fs::remove_file(&doc_tmp);
        let _ = fs::remove_file(&journal_path);
        return Err(err);
    }
    sync_dir_best_effort(&outbox_path);

    if let Err(err) = fs::rename(&doc_tmp, &doc_path) {
        let _ = fs::remove_file(&doc_tmp);
        // Roll back outbox to exact previous state so pair stays consistent!
        let rollback_obx = &existing[..existing.len() - line.len()];
        let _ = atomic_write_verified(&outbox_path, rollback_obx.as_bytes());
        let _ = fs::remove_file(&journal_path);
        return Err(err);
    }
    sync_dir_best_effort(&doc_path);

    // 6. Both files durable — clear journal.
    let _ = fs::remove_file(&journal_path);
    sync_dir_best_effort(&journal_path);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_ws(label: &str) -> PathBuf {
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        std::env::temp_dir().join(format!("opensolid_rs_{label}_{nanos}"))
    }

    #[test]
    fn atomic_write_preserves_and_replaces() {
        let dir = temp_ws("atomic");
        let target = dir.join("doc.json");
        atomic_write_verified(&target, br#"{"rev":1}"#).unwrap();
        assert_eq!(fs::read_to_string(&target).unwrap(), r#"{"rev":1}"#);
        atomic_write_verified(&target, br#"{"rev":2}"#).unwrap();
        assert_eq!(fs::read_to_string(&target).unwrap(), r#"{"rev":2}"#);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn commit_transaction_persists_snapshot_and_outbox() {
        let dir = temp_ws("tx");
        let entry = OutboxEntry {
            operation_key: "op-key-1".to_string(),
            base_rev: 1,
            semantic_fingerprint: "sha256abc".to_string(),
            payload_json: r#"{"distance":12}"#.to_string(),
        };
        commit_local_transaction(&dir, "part_plate_01", r#"{"rev":2}"#, &entry).unwrap();
        let doc = fs::read_to_string(dir.join("documents/part_plate_01.json")).unwrap();
        let obx = fs::read_to_string(dir.join(".cache/outbox.jsonl")).unwrap();
        assert_eq!(doc, r#"{"rev":2}"#);
        assert!(obx.contains("op-key-1"));
        assert!(obx.contains("sha256abc"));
        assert!(!dir.join(".cache/tx.journal").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn failed_queue_dir_preserves_previous_doc() {
        let dir = temp_ws("fail_q");
        fs::create_dir_all(dir.join("documents")).unwrap();
        let doc = dir.join("documents/part.json");
        fs::write(&doc, r#"{"rev":1}"#).unwrap();
        fs::write(dir.join(".cache"), "blocked").unwrap();
        let entry = OutboxEntry {
            operation_key: "update".into(),
            base_rev: 1,
            semantic_fingerprint: "change".into(),
            payload_json: "{}".into(),
        };
        assert!(commit_local_transaction(&dir, "part", r#"{"rev":2}"#, &entry).is_err());
        assert_eq!(fs::read_to_string(&doc).unwrap(), r#"{"rev":1}"#);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn journal_recovery_rolls_forward_interrupted_commit() {
        let dir = temp_ws("recover");
        fs::create_dir_all(dir.join("documents")).unwrap();
        fs::create_dir_all(dir.join(".cache")).unwrap();
        fs::write(dir.join("documents/part.json"), r#"{"rev":1}"#).unwrap();
        let jbytes = encode_journal(
            "part",
            br#"{"rev":2}"#,
            b"{\"operationKey\":\"k1\"}\n",
            Some(br#"{"rev":1}"#),
        );
        fs::write(dir.join(".cache/tx.journal"), jbytes).unwrap();
        assert!(recover_incomplete_transactions(&dir).unwrap());
        assert_eq!(fs::read_to_string(dir.join("documents/part.json")).unwrap(), r#"{"rev":2}"#);
        assert!(fs::read_to_string(dir.join(".cache/outbox.jsonl")).unwrap().contains("k1"));
        assert!(!dir.join(".cache/tx.journal").exists());
        let _ = fs::remove_dir_all(&dir);
    }
}
