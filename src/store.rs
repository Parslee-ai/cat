//! Results on disk, one folder per repository.

use crate::fingerprint::{digest, Parts};
use crate::record::{Event, Record, Validity, SCHEMA};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

/// Passes kept for each check. Older ones are deleted when a new one is saved.
/// Outputs can be large. A bare pass is small, and many branches need theirs.
const KEEP: usize = 5;
const KEEP_BARE: usize = 50;

pub struct Store {
    root: PathBuf,
}

impl Store {
    /// Scoped to one repository: its worktrees share results, others see none.
    pub fn open(scope: &str) -> io::Result<Self> {
        let base = match std::env::var_os("CAT_STORE") {
            Some(path) => PathBuf::from(path),
            None => {
                let home = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE"));
                PathBuf::from(home.ok_or_else(|| io::Error::other("no home folder"))?)
                    .join(".cache/cat-tool")
            }
        };
        let root = base.join(&digest(&[scope.as_bytes()])[..16]);
        fs::create_dir_all(&base)?;
        create_private(&root)?;
        fs::create_dir_all(root.join("results"))?;
        fs::create_dir_all(root.join("locks"))?;
        crate::fingerprint::remember_programs_in(root.join("programs"));
        Ok(Self { root })
    }

    /// Held for the length of a run, so the same work is never done twice at
    /// once. The operating system releases it if the holder dies.
    pub fn lock(&self, key: &str) -> io::Result<File> {
        let lock = self.append(&format!("locks/{key}"))?;
        lock.lock()?;
        Ok(lock)
    }

    /// Only contention should postpone a check. Other errors take the
    /// usual run-without-reuse path.
    pub fn batch_lock(&self, key: &str, retry: bool) -> Result<File, std::fs::TryLockError> {
        if retry {
            return self.lock(key).map_err(std::fs::TryLockError::Error);
        }
        let lock = self
            .append(&format!("locks/{key}"))
            .map_err(std::fs::TryLockError::Error)?;
        lock.try_lock()?;
        Ok(lock)
    }

    fn append(&self, name: &str) -> io::Result<File> {
        File::options()
            .create(true)
            .append(true)
            .open(self.root.join(name))
    }

    fn dir(&self, key: &str) -> PathBuf {
        self.root.join("results").join(key)
    }

    pub fn has_record(&self, key: &str) -> bool {
        self.dir(key).join("record.json").is_file()
    }

    /// A record that cannot be read or has another schema is no record.
    pub fn get(&self, key: &str) -> Option<Record> {
        let bytes = fs::read(self.dir(key).join("record.json")).ok()?;
        let record: Record = serde_json::from_slice(&bytes).ok()?;
        (record.schema == SCHEMA).then_some(record)
    }

    /// The outputs go in first and the record last, so a record always has them.
    pub fn put(&self, key: &str, root: &Path, record: &Record) -> io::Result<()> {
        let dir = self.dir(key);
        if dir.exists() {
            fs::remove_dir_all(&dir)?;
        }
        for file in record.outputs.keys() {
            copy(&root.join(file), &dir.join("outputs").join(file))?;
        }
        self.write_record(key, record)?;
        self.prune(record)
    }

    /// Keys of a check's saved passes, oldest first. The log names them, so
    /// other checks' results need not be read.
    fn saved(&self, check: &str) -> Vec<String> {
        let mut keys: Vec<String> = Vec::new();
        for event in self.runs() {
            if event.check == check && event.status == "pass" {
                keys.retain(|key| *key != event.key);
                keys.push(event.key);
            }
        }
        keys.retain(|key| !key.is_empty() && self.dir(key).join("record.json").exists());
        keys
    }

    /// Safe beside a reader: a reuse that loses its files runs the command.
    /// The pass just saved is not in the log yet, so it is never removed.
    fn prune(&self, record: &Record) -> io::Result<()> {
        let keep = if record.outputs.is_empty() {
            KEEP_BARE
        } else {
            KEEP
        };
        let saved = self.saved(&record.check);
        let extra = (saved.len() + 1).saturating_sub(keep);
        for key in &saved[..extra.min(saved.len())] {
            // An invalid one says "never reuse", which outlives its age.
            if self
                .get(key)
                .is_some_and(|old| old.validity == Validity::Valid)
            {
                fs::remove_dir_all(self.dir(key))?;
            }
        }
        Ok(())
    }

    pub fn write_record(&self, key: &str, record: &Record) -> io::Result<()> {
        let dir = self.dir(key);
        fs::create_dir_all(&dir)?;
        let new = dir.join("record.new");
        fs::write(&new, serde_json::to_vec_pretty(record)?)?;
        fs::rename(new, dir.join("record.json"))
    }

    /// Checks every stored output before touching the checkout.
    pub fn restore(&self, key: &str, root: &Path, record: &Record) -> io::Result<()> {
        let stored = self.dir(key).join("outputs");
        for (file, expected) in &record.outputs {
            if file_digest(&stored.join(file))? != *expected {
                return Err(io::Error::other(format!("stored output {file} is damaged")));
            }
        }
        for (file, expected) in &record.outputs {
            let target = root.join(file);
            // An output already in place keeps its time, so nothing downstream rebuilds.
            if file_digest(&target).is_ok_and(|found| found == *expected) {
                continue;
            }
            copy(&stored.join(file), &target)?;
        }
        Ok(())
    }

    pub fn log(&self, event: &Event) -> io::Result<()> {
        let mut line = serde_json::to_vec(event)?;
        line.push(b'\n');
        self.append("events.jsonl")?.write_all(&line)
    }

    /// Capture this before reading the batch history. Re-reading a few events
    /// is harmless. Missing a concurrent contradiction could reuse a bad pass.
    pub fn log_position(&self) -> io::Result<u64> {
        Ok(self.append("events.jsonl")?.metadata()?.len())
    }

    /// A fresh run of this check may have changed the decision, even on
    /// another key. Let the regular path evaluate the updated history.
    pub fn ran_since(&self, check: &str, position: u64) -> io::Result<bool> {
        let mut log = File::open(self.root.join("events.jsonl"))?;
        if log.metadata()?.len() < position {
            return Ok(true);
        }
        log.seek(SeekFrom::Start(position))?;
        for line in BufReader::new(log).lines() {
            let event: Event = serde_json::from_str(&line?)?;
            if event.check == check && event.decision == "ran" {
                return Ok(true);
            }
        }
        Ok(false)
    }

    pub fn events(&self) -> Vec<Event> {
        self.events_if(|_| true)
    }

    /// What was really run, which is all a decision rests on. Most of a long log
    /// is reuses, and reading each of those costs more than many a check.
    pub fn runs(&self) -> Vec<Event> {
        // A quote inside a name is escaped, so no name can look like this.
        self.events_if(|line| !line.contains("\"decision\":\"reused\""))
    }

    fn events_if(&self, wanted: impl Fn(&str) -> bool) -> Vec<Event> {
        let text = fs::read_to_string(self.root.join("events.jsonl")).unwrap_or_default();
        text.lines()
            .filter(|line| wanted(line))
            .filter_map(|line| serde_json::from_str(line).ok())
            .collect()
    }

    /// The earlier pass with the fewest differences, and their names. The newest
    /// can be another branch's, which says little about this one. Of equals, the
    /// newest.
    pub fn closest(
        &self,
        check: &str,
        program: &Parts,
        inputs: &Parts,
    ) -> Option<(Record, Vec<String>)> {
        let mut best: Option<(Record, Vec<String>)> = None;
        for record in self.saved(check).iter().rev().filter_map(|k| self.get(k)) {
            let names = record.differences(program, inputs);
            let count = names.len();
            if best.as_ref().is_none_or(|(_, least)| count < least.len()) {
                best = Some((record, names));
            }
            // None can be closer, and the usual edit is one file.
            if count <= 1 {
                break;
            }
        }
        best
    }
}

/// Records name local paths and commands, and a planted one would be believed,
/// so other accounts are kept out. A folder that exists keeps its permissions.
fn create_private(folder: &Path) -> io::Result<()> {
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(folder)
}

pub fn file_digest(path: &Path) -> io::Result<String> {
    Ok(digest(&[&fs::read(path)?]))
}

/// Every file under the declared outputs. A declared output must exist.
pub fn outputs(root: &Path, declared: &[String]) -> io::Result<BTreeMap<String, String>> {
    fn walk(root: &Path, path: &str, found: &mut BTreeMap<String, String>) -> io::Result<()> {
        let full = root.join(path);
        let meta = fs::symlink_metadata(&full)
            .map_err(|e| io::Error::new(e.kind(), format!("output {path}: {e}")))?;
        if meta.is_dir() {
            for entry in fs::read_dir(&full)? {
                let name = entry?.file_name();
                let name = name
                    .to_str()
                    .ok_or_else(|| io::Error::other(format!("a name in {path} is not UTF-8")))?;
                walk(root, &format!("{path}/{name}"), found)?;
            }
        } else if meta.is_file() {
            found.insert(path.into(), file_digest(&full)?);
        } else {
            return Err(io::Error::other(format!("output {path} is a link")));
        }
        Ok(())
    }
    let mut found = BTreeMap::new();
    for path in declared {
        walk(root, path, &mut found)?;
    }
    Ok(found)
}

/// Replaces the file in one step. On macOS this shares the blocks on disk.
fn copy(from: &Path, to: &Path) -> io::Result<()> {
    let parent = to
        .parent()
        .ok_or_else(|| io::Error::other("no parent folder"))?;
    fs::create_dir_all(parent)?;
    let mut name = to.file_name().unwrap_or_default().to_os_string();
    name.push(format!(".cat-{}", std::process::id()));
    let new = parent.join(name);
    fs::copy(from, &new)?;
    fs::rename(new, to)
}
