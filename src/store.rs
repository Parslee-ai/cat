//! Results on disk, one folder per repository.

use crate::fingerprint::{digest, Parts};
use crate::record::{Event, Record, Validity, SCHEMA};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{self, BufRead, BufReader, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

/// Passes kept for each check. Older ones are deleted when a new one is saved.
/// Outputs can be large. A bare pass is small, and many branches need theirs.
const KEEP: usize = 5;
const KEEP_BARE: usize = 50;

const LOG: &str = "events.jsonl";
/// Shared by those who add a line, and held alone to replace the file.
const LOG_LOCK: &str = "locks/log";
/// Reading the log is part of every run, so old reuses are added up beyond this.
const LONG_LOG: u64 = 4 << 20;
const KEEP_EVENTS: usize = 2000;

/// A place in the log, and how the log began when it was taken.
#[derive(Clone, Copy)]
pub struct Position {
    length: u64,
    start: u64,
}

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
        self.prune(key, record)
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
    fn prune(&self, current: &str, record: &Record) -> io::Result<()> {
        let keep = if record.outputs.is_empty() {
            KEEP_BARE
        } else {
            KEEP
        };
        let mut saved = self.saved(&record.check);
        // An earlier run can already name this key. Count the refreshed pass
        // once, as the newest, even before its new event reaches the log.
        saved.retain(|key| key != current);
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
        let writing = self.append(LOG_LOCK)?;
        writing.lock_shared()?;
        let mut log = self.append(LOG)?;
        log.write_all(&line)?;
        let length = log.metadata()?.len();
        drop((log, writing));
        if length > LONG_LOG {
            // Only keeps it short. The event is safe whatever comes of this.
            let _ = self.shorten(length);
        }
        Ok(())
    }

    /// Adds up old reuses, one line for each check. Every real run stays, since
    /// what is reused later rests on those, and so do the latest events, which
    /// `why` explains. Waits for nobody: the next event tries again.
    fn shorten(&self, length: u64) -> io::Result<()> {
        let noted = self.root.join("log-shortened");
        let last = fs::read_to_string(&noted).ok().and_then(|n| n.parse().ok());
        // Real runs cannot be removed, so wait until there is as much again.
        if length < last.unwrap_or(0) * 2 {
            return Ok(());
        }
        let writing = self.append(LOG_LOCK)?;
        if writing.try_lock().is_err() {
            return Ok(());
        }
        let text = fs::read_to_string(self.root.join(LOG))?;
        let old = text.lines().count().saturating_sub(KEEP_EVENTS);
        let mut sums: BTreeMap<String, Event> = BTreeMap::new();
        let mut kept = String::new();
        for (at, line) in text.lines().enumerate() {
            let reuse = (at < old && is_reuse(line))
                .then(|| serde_json::from_str::<Event>(line).ok())
                .flatten();
            let Some(event) = reuse else {
                kept += line;
                kept.push('\n');
                continue;
            };
            if let Some(sum) = sums.get_mut(&event.check) {
                sum.times += event.times;
                sum.avoided_ms += event.avoided_ms;
                sum.waited_ms += event.waited_ms;
                sum.at_ms = event.at_ms;
            } else {
                sums.insert(event.check.clone(), event);
            }
        }
        let mut short = String::new();
        for sum in sums.values_mut() {
            sum.key.clear();
            sum.worktree.clear();
            sum.reason = format!("the last of {} earlier reuses", sum.times);
            short += &serde_json::to_string(sum)?;
            short.push('\n');
        }
        short += &kept;
        if !sums.is_empty() {
            let new = self.root.join("events.new");
            fs::write(&new, &short)?;
            File::open(&new)?.sync_all()?;
            fs::rename(new, self.root.join(LOG))?;
        }
        fs::write(noted, short.len().to_string())
    }

    /// Capture this before reading the batch history. Re-reading a few events
    /// is harmless. Missing a concurrent contradiction could reuse a bad pass.
    pub fn log_position(&self) -> io::Result<Position> {
        let log = self.append(LOG)?;
        Ok(Position {
            length: log.metadata()?.len(),
            start: first_line(&self.root.join(LOG))?,
        })
    }

    /// A fresh run of this check may have changed the decision, even on
    /// another key. Let the regular path evaluate the updated history.
    pub fn ran_since(&self, check: &str, position: Position) -> io::Result<bool> {
        let mut log = File::open(self.root.join(LOG))?;
        let length = log.metadata()?.len();
        let mut start = String::new();
        BufReader::new(&log).read_line(&mut start)?;
        // A shortened log begins with another line, and its places have moved.
        if length < position.length || (position.length > 0 && hash(&start) != position.start) {
            return Ok(true);
        }
        log.seek(SeekFrom::Start(position.length))?;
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
        self.events_if(|line| !is_reuse(line))
    }

    fn events_if(&self, wanted: impl Fn(&str) -> bool) -> Vec<Event> {
        let text = fs::read_to_string(self.root.join(LOG)).unwrap_or_default();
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

/// A quote inside a name is escaped, so no name can look like this.
fn is_reuse(line: &str) -> bool {
    line.contains("\"decision\":\"reused\"")
}

fn first_line(path: &Path) -> io::Result<u64> {
    let mut start = String::new();
    BufReader::new(File::open(path)?).read_line(&mut start)?;
    Ok(hash(&start))
}

fn hash(text: &str) -> u64 {
    let mut hasher = DefaultHasher::new();
    text.hash(&mut hasher);
    hasher.finish()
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
