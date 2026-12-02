#!/usr/bin/env python3
"""Digest of T3 chats: every message the user typed, plus the end of the agent reply it answered.

Reads the local T3 database (read-only) and optionally remote T3 databases over SSH (--remote).
Takes the top-level threads of the given projects that have messages from the user, and prints:
  ## <title> — t3-thread://v1/<id> (<project>[ on <host>], started <time>)
  [time] AGENT (before): <start and end of the last agent reply>
  [time] USER: <the message>

Messages written by scheduled tasks, watchers and subagents are skipped; times are Moscow time.

Examples:
  digest.py --project <T3 project id> --since 2026-10-24T01:00 --out /tmp/digest.md
  digest.py --project <id> --remote <ssh_host>:<project_id> --since-file <state file> --chunk-chars 200000 --out /tmp/digest.md
    # splits into digest.01.md, ...; since comes from the file, the start time of this run
    # goes to <file>.next; after a successful pass, `mv <file>.next <file>`
"""
import argparse
import base64
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

DEFAULT_DB = os.path.expanduser("~/.t3/userdata/statev2.sqlite")
MSK = timezone(timedelta(hours=3))


def clip(text, limit):
    text = text.strip()
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return text[:head].rstrip() + " … " + text[-(limit - head):].lstrip()


def msk(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(MSK).strftime("%d.%m %H:%M")


def collect_from_db(db_path, project_ids, since, until, user_chars, ctx_chars, skip_titles, host_label=None):
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    marks = ",".join("?" * len(project_ids))
    projects = dict(
        db.execute(f"select project_id, title from projection_projects where project_id in ({marks})", project_ids)
    )
    if missing := set(project_ids) - set(projects):
        loc = f" on {host_label}" if host_label else ""
        raise ValueError(f"no such T3 projects{loc}: {', '.join(sorted(missing))}")

    threads = {}
    skip_lower = [s.lower() for s in skip_titles]
    for tid, pid, title, created, payload in db.execute(
        f"select thread_id, project_id, title, created_at, payload_json from orchestration_v2_projection_threads "
        f"where project_id in ({marks}) and deleted_at is null",
        project_ids,
    ):
        lineage = json.loads(payload).get("lineage") or {}
        if lineage.get("parentThreadId"):
            continue  # subagent threads: the user does not write there
        if any(s in title.lower() for s in skip_lower):
            continue
        threads[tid] = {"project": projects[pid], "title": title, "created": created, "msgs": []}

    for tid, role, created, payload in db.execute(
        "select thread_id, role, created_at, payload_json from orchestration_v2_projection_messages order by created_at"
    ):
        if tid not in threads:
            continue
        p = json.loads(payload)
        text = p.get("text") or ""
        if not text.strip():
            continue
        threads[tid]["msgs"].append((role, p.get("createdBy"), created, text))

    blocks = []
    for tid, t in threads.items():
        lines, last_agent, has_user = [], None, False
        for role, by, created, text in t["msgs"]:
            if role == "assistant":
                last_agent = (created, text)
                continue
            if by != "user":
                last_agent = None  # an automatic prompt (watcher, webhook, subagent), not the user
                continue
            if created < since or (until and created > until):
                last_agent = None
                continue
            if last_agent:
                lines.append(f"[{msk(last_agent[0])}] AGENT (before): {clip(last_agent[1], ctx_chars)}")
            lines.append(f"[{msk(created)}] USER: {clip(text, user_chars)}")
            last_agent, has_user = None, True
        if has_user:
            first = min(m[2] for m in t["msgs"])
            where = f"{t['project']} on {host_label}" if host_label else t["project"]
            head = f"## {t['title']} — t3-thread://v1/{tid} ({where}, started {msk(first)})"
            blocks.append((first, head + "\n" + "\n".join(lines) + "\n"))
    return blocks


REMOTE_HELPER = r"""
import json, os, sqlite3, sys
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
cfg = json.loads(sys.stdin.read())
db_path = os.path.expanduser(cfg.get("db") or "~/.t3/userdata/statev2.sqlite")
if not os.path.exists(db_path):
    sys.stderr.write(f"missing db {db_path}\n")
    sys.exit(2)

def clip(text, limit):
    text = text.strip()
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return text[:head].rstrip() + " … " + text[-(limit - head):].lstrip()

def msk(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(MSK).strftime("%d.%m %H:%M")

db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
pids = cfg["projects"]
marks = ",".join("?" * len(pids))
projects = dict(db.execute(f"select project_id, title from projection_projects where project_id in ({marks})", pids))
if not projects:
    print("[]")
    sys.exit(0)
found_pids = list(projects.keys())
marks = ",".join("?" * len(found_pids))
skip_lower = [s.lower() for s in cfg["skip_titles"]]
threads = {}
for tid, pid, title, created, payload in db.execute(
    f"select thread_id, project_id, title, created_at, payload_json from orchestration_v2_projection_threads "
    f"where project_id in ({marks}) and deleted_at is null",
    found_pids,
):
    lineage = json.loads(payload).get("lineage") or {}
    if lineage.get("parentThreadId"):
        continue
    if any(s in title.lower() for s in skip_lower):
        continue
    threads[tid] = {"project": projects[pid], "title": title, "created": created, "msgs": []}

for tid, role, created, payload in db.execute(
    "select thread_id, role, created_at, payload_json from orchestration_v2_projection_messages order by created_at"
):
    if tid not in threads:
        continue
    p = json.loads(payload)
    text = p.get("text") or ""
    if not text.strip():
        continue
    threads[tid]["msgs"].append((role, p.get("createdBy"), created, text))

blocks = []
since, until = cfg["since"], cfg["until"]
for tid, t in threads.items():
    lines, last_agent, has_user = [], None, False
    for role, by, created, text in t["msgs"]:
        if role == "assistant":
            last_agent = (created, text)
            continue
        if by != "user":
            last_agent = None
            continue
        if created < since or (until and created > until):
            last_agent = None
            continue
        if last_agent:
            lines.append(f"[{msk(last_agent[0])}] AGENT (before): {clip(last_agent[1], cfg['ctx_chars'])}")
        lines.append(f"[{msk(created)}] USER: {clip(text, cfg['user_chars'])}")
        last_agent, has_user = None, True
    if has_user:
        first = min(m[2] for m in t["msgs"])
        head = f"## {t['title']} — t3-thread://v1/{tid} ({t['project']} on {cfg['host']}, started {msk(first)})"
        blocks.append([first, head + "\n" + "\n".join(lines) + "\n"])
print(json.dumps(blocks, ensure_ascii=False))
"""


def collect_remote(spec, since, until, user_chars, ctx_chars, skip_titles):
    if ":" not in spec:
        raise ValueError(f"invalid --remote '{spec}', expected HOST:PROJECT_ID[,PROJECT_ID...]")
    host, pids_str = spec.split(":", 1)
    pids = [p.strip() for p in pids_str.split(",") if p.strip()]
    if not pids:
        raise ValueError(f"no project ids in --remote '{spec}'")
    payload = json.dumps(
        {
            "host": host,
            "projects": pids,
            "since": since,
            "until": until,
            "user_chars": user_chars,
            "ctx_chars": ctx_chars,
            "skip_titles": skip_titles,
        }
    )
    b64 = base64.b64encode(REMOTE_HELPER.encode()).decode()
    remote_cmd = f"python3 -c \"import base64;exec(base64.b64decode('{b64}'))\""
    try:
        proc = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", host, remote_cmd],
            input=payload,
            text=True,
            capture_output=True,
            timeout=60,
        )
    except Exception as exc:
        print(f"warning: skipped remote {host}: {exc}", file=sys.stderr)
        return []
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip().splitlines()[:2]
        print(f"warning: skipped remote {host}: {' | '.join(err)}", file=sys.stderr)
        return []
    try:
        raw = json.loads(proc.stdout)
    except Exception as exc:
        print(f"warning: invalid output from remote {host}: {exc}", file=sys.stderr)
        return []
    return [(first, block) for first, block in raw]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB, help="path to local T3 statev2.sqlite")
    ap.add_argument("--project", action="append", default=[], help="local T3 project id; repeatable")
    ap.add_argument(
        "--remote",
        action="append",
        default=[],
        help="remote T3 source as SSH_HOST:PROJECT_ID[,PROJECT_ID...]; repeatable (unreachable hosts warn and skip)",
    )
    ap.add_argument("--since", help="ISO time (UTC): user messages from this time on")
    ap.add_argument("--since-file", help="file with the ISO since time; the start of this run goes to <file>.next")
    ap.add_argument("--until", default=None, help="ISO time (UTC): up to this time")
    ap.add_argument("--user-chars", type=int, default=4000, help="clip user messages to this many chars")
    ap.add_argument("--ctx-chars", type=int, default=900, help="clip the agent reply before to this many chars")
    ap.add_argument("--skip-title", action="append", default=[], help="skip threads whose title contains this text")
    ap.add_argument("--chunk-chars", type=int, default=0, help="split the output into files of about this size")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    if not args.project and not args.remote:
        ap.error("at least one --project or --remote is required")
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    if args.since_file and not args.since:
        with open(args.since_file) as f:
            args.since = f.read().strip()
    if not args.since:
        ap.error("--since or --since-file is required")

    blocks = []
    if args.project:
        try:
            blocks.extend(
                collect_from_db(
                    args.db, args.project, args.since, args.until, args.user_chars, args.ctx_chars, args.skip_title
                )
            )
        except ValueError as exc:
            ap.error(str(exc))

    for spec in args.remote:
        blocks.extend(
            collect_remote(spec, args.since, args.until, args.user_chars, args.ctx_chars, args.skip_title)
        )

    blocks.sort(key=lambda item: item[0])
    if args.since_file:
        with open(args.since_file + ".next", "w") as f:
            f.write(started + "\n")

    if not args.chunk_chars:
        with open(args.out, "w") as f:
            f.write("\n".join(b for _, b in blocks))
        print(f"{len(blocks)} threads → {args.out}")
        return

    chunks, cur = [], ""
    for _, b in blocks:
        if cur and len(cur) + len(b) > args.chunk_chars:
            chunks.append(cur)
            cur = ""
        cur += b + "\n"
    if cur:
        chunks.append(cur)
    stem = args.out[:-3] if args.out.endswith(".md") else args.out
    for i, ch in enumerate(chunks, 1):
        path = f"{stem}.{i:02d}.md"
        with open(path, "w") as f:
            f.write(ch)
        print(f"{path}: {len(ch)} chars")
    print(f"{len(blocks)} threads, {len(chunks)} files")


if __name__ == "__main__":
    main()
