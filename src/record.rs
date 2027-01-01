//! The versioned result format. Fields are only ever added within a schema.

use crate::fingerprint::Parts;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap, HashSet};

pub const SCHEMA: u32 = 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Validity {
    Valid,
    /// The same inputs gave a different answer. Never reused again.
    Invalid,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Evidence {
    pub class: String,
    pub basis: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Identity {
    /// The command and the tools that run it.
    pub program: String,
    /// The declared files and environment.
    pub inputs: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Provenance {
    pub revision: String,
    pub worktree: String,
    pub recorded_at_ms: u64,
    pub duration_ms: u64,
    pub command: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Record {
    pub schema: u32,
    pub check: String,
    pub status: String,
    pub evidence: Evidence,
    pub validity: Validity,
    pub authority: String,
    pub identity: Identity,
    /// What the tools said they were.
    pub toolchain: String,
    pub provenance: Provenance,
    pub limits: Vec<String>,
    /// Digest of each dependency, so a later miss can name what changed.
    pub parts: Parts,
    /// Output file to digest, for the files a reuse puts back.
    pub outputs: BTreeMap<String, String>,
}

/// One use of the tool. The log of these is what savings are measured from.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Event {
    pub schema: u32,
    pub at_ms: u64,
    pub check: String,
    /// Names the exact inputs. Empty when they could not be identified.
    pub key: String,
    pub worktree: String,
    /// `ran` or `reused`.
    pub decision: String,
    pub status: String,
    pub reason: String,
    pub waited_ms: u64,
    pub ran_ms: u64,
    /// How long the reused run took when it ran.
    pub avoided_ms: u64,
    pub shadow: bool,
    /// Shadow only: whether the stored result agreed with this run.
    pub agreed: Option<bool>,
    /// No stable input identity could be established for this observation.
    pub unknown: bool,
    /// What differed from the closest earlier pass, the first few by name.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub changed: Vec<String>,
    /// How many differed in all.
    #[serde(default)]
    pub changed_count: usize,
    /// More than 1 for old reuses that were added up to keep the log short.
    #[serde(default = "once")]
    pub times: u64,
}

fn once() -> u64 {
    1
}

impl Record {
    /// Every dependency that was added, removed or is different now.
    pub fn differences(&self, program: &Parts, inputs: &Parts) -> Vec<String> {
        let current = |name: &str| program.get(name).or_else(|| inputs.get(name));
        let gone = self
            .parts
            .iter()
            .filter(|(name, value)| current(name) != Some(*value))
            .map(|(name, _)| name);
        let added = program
            .keys()
            .chain(inputs.keys())
            .filter(|name| !self.parts.contains_key(*name));
        gone.chain(added).cloned().collect()
    }
}

/// Passes after which a check that failed at random is trusted again: it may
/// have been repaired.
const TRUSTED_AFTER: usize = 20;

/// Checks that passed and failed on the same inputs. Their next pass says little
/// about the next run, whatever the inputs.
pub fn fails_at_random(events: &[Event]) -> HashSet<&str> {
    let mut results: HashMap<(&str, &str), HashSet<&str>> = HashMap::new();
    let mut passes_since: HashMap<&str, usize> = HashMap::new();
    let ran = events
        .iter()
        .filter(|event| event.decision == "ran" && !event.key.is_empty());
    for event in ran.filter(|event| ["pass", "fail"].contains(&event.status.as_str())) {
        let check = event.check.as_str();
        let seen = results.entry((check, event.key.as_str())).or_default();
        if seen.insert(&event.status) && seen.len() == 2 {
            passes_since.insert(check, 0);
        } else if event.status == "pass" {
            if let Some(passes) = passes_since.get_mut(check) {
                *passes += 1;
            }
        } else if let Some(passes) = passes_since.get_mut(check) {
            *passes = 0;
        }
    }
    passes_since.retain(|_, passes| *passes < TRUSTED_AFTER);
    passes_since.into_keys().collect()
}
