"""Route assignment disagreements and audit receipt on one trusted host clock."""

import hashlib
import json
import re

from assign import inspect


def notices(task, roster, plan, base):
    """Use a fresh task ID for each dispatch, even when retrying an old plan."""
    report = inspect(plan, base)
    if (
        type(roster) is not list
        or len(roster) != len(plan) - 2
        or any(
            type(name) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", name)
            for name in [task, *roster]
        )
        or len(set(roster)) != len(roster)
    ):
        raise ValueError("expected one distinct local participant per assignment")
    if "overages" in report:
        # One notice per contributor per resource, never a pairwise accusation.
        messages = {}
        for group in report["overages"]:
            members = [actor for actor, _ in group["contributors"]]
            for actor, row in group["contributors"]:
                binding = [task, roster, report["plan"], group["resource"], actor]
                token = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
                messages[token] = dict(
                    recipient=actor, members=members, selections=[row]
                )
        return messages
    by_pair = {}
    for left, right in report["conflicts"]:
        for (actor, row), (peer, _) in [(left, right), (right, left)]:
            by_pair.setdefault((actor, peer), []).append(row)
    messages = {}
    for (actor, peer), rows in by_pair.items():
        rows.sort()
        binding = [task, roster, report["plan"], actor, peer, rows]
        token = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
        messages[token] = dict(recipient=actor, peer=peer, selections=rows)
    return messages


def audit(task, roster, plan, base, records):
    """Classify each directed notice against the earlier affected submission."""
    messages = notices(task, roster, plan, base)
    sent = {}
    received = {}
    submitted = {}
    previous = -1
    for row in records:
        if type(row) is not list or len(row) != 4:
            raise ValueError("expected [host_ns, event, actor, notice]")
        stamp, kind, actor, token = row
        if (
            type(stamp) is not int
            or stamp < previous
            or type(actor) is not int
            or not 0 <= actor < len(roster)
        ):
            raise ValueError("invalid clock or participant")
        previous = stamp
        if kind == "submit" and token is None:
            submitted.setdefault(actor, stamp)
            continue
        if type(token) is not str or messages.get(token, {}).get("recipient") != actor:
            raise ValueError("stale notice or wrong recipient")
        if kind == "send" and token not in sent:
            sent[token] = stamp
        elif kind == "ack" and token in sent:
            received.setdefault(token, stamp)
        else:
            raise ValueError("invalid delivery sequence")

    outcomes = {}
    for token, message in messages.items():
        members = message.get("members") or [message["recipient"], message["peer"]]
        if any(member not in submitted for member in members):
            outcomes[token] = "incomplete"
        elif token not in received:
            outcomes[token] = "unconfirmed"
        elif received[token] < min(submitted[member] for member in members):
            outcomes[token] = "early"
        else:
            outcomes[token] = "late"
    return outcomes


def dispatch(task, roster, path, repo):
    """Pin the host checkout and the actual plan file while preparing notices."""
    import subprocess

    def head():
        return subprocess.check_output(
            ["git", "-C", repo, "rev-parse", "--verify", "HEAD^{commit}"],
            stderr=subprocess.PIPE,
            text=True,
        ).strip()

    base = head()
    raw = path.read_bytes()
    plan = json.loads(raw)
    messages = notices(task, roster, plan, base)
    if head() != base or path.read_bytes() != raw:
        raise ValueError("dispatch changed")
    return [
        dict(to=roster[msg["recipient"]], token=token, **msg)
        for token, msg in messages.items()
    ]


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    import subprocess
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--participant", action="append", required=True)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        out = dispatch(args.task, args.participant, args.plan, args.repo)
    except (ValueError, OSError, subprocess.CalledProcessError, RecursionError):
        print(
            "inconclusive: check checkout, plan and participant order", file=sys.stderr
        )
        sys.exit(2)
    for notice in out:
        print(json.dumps(notice))
    sys.exit(1 if out else 0)
