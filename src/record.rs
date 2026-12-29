//! The versioned result format. Fields are only ever added within a schema.

use crate::fingerprint::Parts;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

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
    /// The inputs could not be identified, so nothing was looked up or saved.
    pub unknown: bool,
}
