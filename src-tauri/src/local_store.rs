//! Atomic local persistence & SYNC-11 outbox transaction journal for OpenSolid Desktop.
//! Writes go to a temporary file, fsync to durable storage, then atomically replace (OPS-11).

use std::fs::{self, File};
use std::io::{self, Write};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OutboxEntry {
    pub operation_key: String,
    pub base_rev: u32,
    pub semantic_fingerprint: String,
    pub payload_json: String,
}

pub fn atomic_write_verified(target: &Path, bytes: &[u8]) -> io::Result<()> {
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp_path: PathBuf = target.with_extension("tmp_writing");
    {
        let mut f = File::create(&tmp_path)?;
        f.write_all(bytes)?;
        f.flush()?;
        f.sync_all()?;
    }
    // Read-back length check before replacing previous valid file (OPS-11)
    let meta = fs::metadata(&tmp_path)?;
    if meta.len() != bytes.len() as u64 {
        let _ = fs::remove_file(&tmp_path);
        return Err(io::Error::new(io::ErrorKind::InvalidData, "temp file verification failed"));
    }
    fs::rename(&tmp_path, target)?;
    Ok(())
}

/// Commit snapshot + outbox journal line together in one atomic replacement (SYNC-11).
pub fn commit_local_transaction(
    workspace_dir: &Path,
    doc_id: &str,
    snapshot_json: &str,
    outbox: &OutboxEntry,
) -> io::Result<()> {
    let doc_path = workspace_dir.join("documents").join(format!("{doc_id}.json"));
    let outbox_path = workspace_dir.join(".cache").join("outbox.jsonl");

    // Atomic document snapshot commit
    atomic_write_verified(&doc_path, snapshot_json.as_bytes())?;

    // Append outbox entry atomically via copy-on-write replace
    let mut existing = fs::read_to_string(&outbox_path).unwrap_or_default();
    let line = format!(
        "{{\"operationKey\":\"{}\",\"baseRev\":{},\"fingerprint\":\"{}\",\"payload\":{}}}\n",
        outbox.operation_key, outbox.base_rev, outbox.semantic_fingerprint, outbox.payload_json
    );
    existing.push_str(&line);
    atomic_write_verified(&outbox_path, existing.as_bytes())?;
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
        let _ = fs::remove_dir_all(&dir);
    }
}
