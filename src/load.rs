//! What every repository on this machine is using right now. Each project can
//! only see its own work, so this is the view none of them has.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::io;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

/// Below this share of one core, a process is left out.
const NOTICEABLE: f64 = 0.02;

struct Process {
    parent: u32,
    cpu_seconds: f64,
    program: String,
}

type Snapshot = HashMap<u32, Process>;

#[derive(Default, serde::Serialize)]
pub struct Use {
    pub cores: f64,
    pub worktrees: BTreeSet<String>,
    pub programs: BTreeMap<String, f64>,
}

#[derive(serde::Serialize)]
pub struct Load {
    pub cores: usize,
    pub sampled_seconds: f64,
    /// By the system's own count. What the rows below don't add up to was used
    /// by processes too short to be seen.
    pub in_use: Option<f64>,
    pub repositories: BTreeMap<String, Use>,
    /// Compiler servers, apps and anything else not started inside a repository.
    pub elsewhere: Use,
}

/// How often processes are listed. Agents start many short commands, and one that
/// starts and ends between two listings is never seen.
const INTERVAL: Duration = Duration::from_millis(250);

/// Leaves out this process and what it starts to take the measurement.
pub fn measure(period: Duration) -> io::Result<Load> {
    let whole = std::thread::spawn(move || cores_in_use(period));
    let start = Instant::now();
    let mut last = snapshot()?;
    let mut seen = Snapshot::new();
    let mut used = HashMap::new();
    while start.elapsed() < period {
        std::thread::sleep(INTERVAL.min(period.saturating_sub(start.elapsed())));
        let next = snapshot()?;
        add_use(&last, &next, &mut used);
        seen.extend(std::mem::replace(&mut last, next));
    }
    let seconds = start.elapsed().as_secs_f64();
    seen.extend(last);
    let busy: Vec<(u32, f64)> = used
        .into_iter()
        .map(|(pid, used)| (pid, used / seconds))
        .filter(|(_, cores)| *cores >= NOTICEABLE)
        .filter(|(pid, _)| !lineage(&seen, *pid).contains(&std::process::id()))
        .collect();
    let wanted: BTreeSet<u32> = busy
        .iter()
        .flat_map(|(pid, _)| lineage(&seen, *pid))
        .collect();
    let folders = folders(&wanted)?;
    let mut known = HashMap::new();
    let mut load = Load {
        cores: std::thread::available_parallelism().map_or(1, usize::from),
        sampled_seconds: seconds,
        in_use: whole.join().ok().flatten(),
        repositories: BTreeMap::new(),
        elsewhere: Use::default(),
    };
    for (pid, cores) in busy {
        let place = lineage(&seen, pid).into_iter().find_map(|pid| {
            let folder = folders.get(&pid)?;
            known
                .entry(folder.clone())
                .or_insert_with(|| repository(folder))
                .clone()
        });
        let used = match place {
            Some((repository, worktree)) => {
                let used = load.repositories.entry(repository).or_default();
                used.worktrees.insert(worktree);
                used
            }
            None => &mut load.elsewhere,
        };
        used.cores += cores;
        *used.programs.entry(seen[&pid].program.clone()).or_default() += cores;
    }
    Ok(load)
}

/// Adds the processor seconds each process used between two listings. One that
/// is new, or that took over an old number, counts from its start.
fn add_use(before: &Snapshot, after: &Snapshot, used: &mut HashMap<u32, f64>) {
    for (pid, now) in after {
        let earlier = before
            .get(pid)
            .filter(|then| then.cpu_seconds <= now.cpu_seconds)
            .map_or(0.0, |then| then.cpu_seconds);
        *used.entry(*pid).or_default() += now.cpu_seconds - earlier;
    }
}

/// The system's own count of cores in use, which includes what the listings miss.
#[cfg(target_os = "linux")]
fn cores_in_use(period: Duration) -> Option<f64> {
    let read = || -> Option<(f64, f64)> {
        let text = std::fs::read_to_string("/proc/stat").ok()?;
        let ticks: Vec<f64> = text
            .lines()
            .next()?
            .split_whitespace()
            .skip(1)
            .take(8)
            .filter_map(|field| field.parse().ok())
            .collect();
        Some((ticks.iter().sum(), ticks.get(3)? + ticks.get(4)?))
    };
    let before = read()?;
    std::thread::sleep(period);
    let after = read()?;
    let cores = std::thread::available_parallelism().ok()?.get() as f64;
    Some(cores * (1.0 - (after.1 - before.1) / (after.0 - before.0)))
}

#[cfg(not(target_os = "linux"))]
fn cores_in_use(period: Duration) -> Option<f64> {
    let seconds = period.as_secs().max(1).to_string();
    let output = Command::new("top")
        .args(["-l", "2", "-n", "0", "-s", &seconds])
        .env("LC_ALL", "C")
        .output()
        .ok()?;
    let text = String::from_utf8(output.stdout).ok()?;
    let cores = std::thread::available_parallelism().ok()?.get() as f64;
    Some(cores * (1.0 - idle_share(&text)?))
}

/// From the last `CPU usage: 41.72% user, 16.51% sys, 41.76% idle`.
#[cfg(any(test, not(target_os = "linux")))]
fn idle_share(top: &str) -> Option<f64> {
    let line = top.lines().rfind(|line| line.starts_with("CPU usage"))?;
    let idle = line
        .split(", ")
        .find_map(|part| part.trim().strip_suffix("% idle"))?;
    Some(idle.parse::<f64>().ok()? / 100.0)
}

/// A process and the processes that started it, nearest first.
fn lineage(processes: &Snapshot, pid: u32) -> Vec<u32> {
    let mut found = Vec::new();
    let mut next = pid;
    while let Some(process) = processes.get(&next) {
        if next <= 1 || found.contains(&next) {
            break;
        }
        found.push(next);
        next = process.parent;
    }
    found
}

fn snapshot() -> io::Result<Snapshot> {
    let output = Command::new("ps")
        .args(["-A", "-o", "pid=,ppid=,time=,comm="])
        .env("LC_ALL", "C")
        .output()?;
    if !output.status.success() {
        return Err(io::Error::other("ps failed"));
    }
    Ok(String::from_utf8_lossy(&output.stdout)
        .lines()
        .filter_map(process)
        .collect())
}

fn process(line: &str) -> Option<(u32, Process)> {
    let (pid, rest) = line.trim_start().split_once(' ')?;
    let (parent, rest) = rest.trim_start().split_once(' ')?;
    let (time, program) = rest.trim_start().split_once(' ')?;
    let program = program.trim();
    Some((
        pid.parse().ok()?,
        Process {
            parent: parent.parse().ok()?,
            cpu_seconds: cpu_seconds(time)?,
            program: program.rsplit('/').next().unwrap_or(program).to_string(),
        },
    ))
}

/// `[days-][hours:]minutes:seconds`, with a fraction on macOS.
fn cpu_seconds(text: &str) -> Option<f64> {
    let (days, clock) = match text.split_once('-') {
        Some((days, clock)) => (days.parse::<f64>().ok()?, clock),
        None => (0.0, text),
    };
    let clock = clock.split(':').try_fold(0.0, |total, part| {
        Some(total * 60.0 + part.parse::<f64>().ok()?)
    })?;
    Some(days * 86_400.0 + clock)
}

#[cfg(target_os = "linux")]
fn folders(pids: &BTreeSet<u32>) -> io::Result<HashMap<u32, PathBuf>> {
    Ok(pids
        .iter()
        .filter_map(|pid| Some((*pid, std::fs::read_link(format!("/proc/{pid}/cwd")).ok()?)))
        .collect())
}

/// `lsof` exits with an error when any one process is gone or not ours, so only
/// its output counts.
#[cfg(not(target_os = "linux"))]
fn folders(pids: &BTreeSet<u32>) -> io::Result<HashMap<u32, PathBuf>> {
    if pids.is_empty() {
        return Ok(HashMap::new());
    }
    let list: Vec<String> = pids.iter().map(u32::to_string).collect();
    let output = Command::new("lsof")
        .args(["-w", "-a", "-d", "cwd", "-Fpn", "-p", &list.join(",")])
        .output()?;
    let mut found = HashMap::new();
    let mut pid = None;
    for line in String::from_utf8_lossy(&output.stdout).lines() {
        match line.split_at_checked(1) {
            Some(("p", value)) => pid = value.parse().ok(),
            Some(("n", value)) => {
                if let Some(pid) = pid {
                    found.insert(pid, PathBuf::from(value));
                }
            }
            _ => {}
        }
    }
    Ok(found)
}

/// The repository a folder belongs to, shared by all its worktrees, and the
/// worktree itself.
fn repository(folder: &Path) -> Option<(String, String)> {
    let output = Command::new("git")
        .args(["rev-parse", "--path-format=absolute", "--git-common-dir"])
        .arg("--show-toplevel")
        .current_dir(folder)
        .output()
        .ok()?;
    let text = String::from_utf8(output.stdout).ok()?;
    let mut lines = text.lines();
    let (common, worktree) = (lines.next()?, lines.next()?);
    let common = common.strip_suffix("/.git").unwrap_or(common);
    output
        .status
        .success()
        .then(|| (common.to_string(), worktree.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn snapshot(lines: &[&str]) -> Snapshot {
        lines.iter().filter_map(|line| process(line)).collect()
    }

    #[test]
    fn processor_time_is_read_in_every_form_ps_prints() {
        assert_eq!(cpu_seconds("0:01.50"), Some(1.5));
        assert_eq!(cpu_seconds("139:36.00"), Some(8376.0));
        assert_eq!(cpu_seconds("01:00:02"), Some(3602.0));
        assert_eq!(cpu_seconds("2-00:00:01"), Some(172_801.0));
        assert_eq!(cpu_seconds("-"), None);
    }

    #[test]
    fn a_program_with_spaces_in_its_path_keeps_its_name() {
        let found = snapshot(&["  12     1   0:01.00 /Applications/My App.app/My App"]);
        assert_eq!(found[&12].program, "My App");
    }

    fn used(before: &Snapshot, after: &Snapshot) -> BTreeMap<u32, f64> {
        let mut used = HashMap::new();
        add_use(before, after, &mut used);
        used.into_iter().collect()
    }

    #[test]
    fn only_time_used_between_the_listings_counts() {
        let before = snapshot(&["7 1 1:00.00 old", "8 1 0:05.00 idle"]);
        let after = snapshot(&["7 1 1:04.00 old", "8 1 0:05.00 idle", "9 7 0:01.00 new"]);
        let used = used(&before, &after);
        assert_eq!(used, BTreeMap::from([(7, 4.0), (8, 0.0), (9, 1.0)]));
        assert_eq!(lineage(&after, 9), [9, 7]);
    }

    #[test]
    fn a_reused_process_number_counts_from_zero() {
        let before = snapshot(&["7 1 1:00.00 old"]);
        let after = snapshot(&["7 1 0:01.00 new"]);
        assert_eq!(used(&before, &after)[&7], 1.0);
    }

    #[test]
    fn the_idle_share_comes_from_the_last_sample() {
        let top = "CPU usage: 1.0% user, 1.0% sys, 98.0% idle \nCPU usage: 40.0% user, 10.0% sys, 50.0% idle \n";
        assert_eq!(idle_share(top), Some(0.5));
        assert_eq!(idle_share("no figure"), None);
    }
}
