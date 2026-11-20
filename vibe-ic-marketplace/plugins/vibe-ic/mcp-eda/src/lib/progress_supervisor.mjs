// progress_supervisor.mjs — run tool work with NO clock; stop it only on a stall.
//
// Owner rule (2026-11-20, vibe-ic#2051, leader ruling 4): the plugin cannot know
// the user's machine, so a clock we chose may never stop tool work. This is the
// JS mirror of `programs/_watchdog.py`: a child is supervised by FORWARD PROGRESS
// (its output growing, or the CPU time of its process tree advancing) and is
// stopped only when neither has moved for the stall grace. A time budget exists
// only when the CALLER declares one (`budgetMs`); when it fires the result says
// so (`outcome: "budget"`), and it is never a verdict about the design.
//
// Sub-second probes (`docker exec ... cat /proc`) keep their own short timeout:
// they read state, they do no tool work.
import { spawn, spawnSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";

export const DEFAULT_POLL_MS = 30_000;            // _watchdog.DEFAULT_POLL_S
export const DEFAULT_STALL_GRACE_MS = 1_800_000;  // _watchdog.DEFAULT_STALL_GRACE_S
export const RC_STALLED = 199;                    // _watchdog.RC_STALLED
export const RC_BUDGET = 124;                     // a DECLARED budget fired
const PROBE_TIMEOUT_MS = 10_000;

/** Sum utime+stime+cutime+cstime (ticks) over the tree rooted at `root`, given
 * `stat` lines from /proc. Pure. Returns null when the root is absent. */
export function treeTicks(statLines, root, { pidsOnly = false } = {}) {
  const parent = new Map(), ticks = new Map();
  for (const line of statLines) {
    const close = line.lastIndexOf(")");
    if (close < 0) continue;
    const pid = parseInt(line, 10);
    const f = line.slice(close + 2).split(" ");
    if (!Number.isFinite(pid) || f.length < 15) continue;
    parent.set(pid, parseInt(f[1], 10));
    ticks.set(pid, [11, 12, 13, 14].reduce((s, i) => s + (parseInt(f[i], 10) || 0), 0));
  }
  if (!parent.has(root)) return null;
  const tree = new Set([root]);
  for (let changed = true; changed;) {
    changed = false;
    for (const [pid, pp] of parent) {
      if (!tree.has(pid) && tree.has(pp)) { tree.add(pid); changed = true; }
    }
  }
  if (pidsOnly) return [...tree];
  let sum = 0;
  for (const pid of tree) sum += ticks.get(pid) || 0;
  return sum;
}

function hostStatLines() {
  const out = [];
  for (const name of readdirSync("/proc")) {
    if (!/^\d+$/.test(name)) continue;
    try { out.push(readFileSync(`/proc/${name}/stat`, "utf-8")); } catch { /* gone */ }
  }
  return out;
}

/** Progress probe + tree kill for a HOST child (its own /proc tree). */
export function hostTree(child) {
  return {
    probe: () => { try { return treeTicks(hostStatLines(), child.pid); } catch { return null; } },
    kill: () => {
      let pids = [];
      try { pids = (treeTicks(hostStatLines(), child.pid, { pidsOnly: true }) || []).reverse(); } catch { /* none */ }
      for (const sig of ["SIGTERM", "SIGKILL"]) {
        for (const pid of pids) { try { process.kill(pid, sig); } catch { /* gone */ } }
        if (sig === "SIGTERM") spawnSync("sleep", ["5"]);
      }
    },
  };
}

// The in-container half. The supervised command stamps its own pid ($$) and
// then `exec`s the tool, so the stamped pid IS the tool's root. The probe and
// the reap read the CONTAINER's /proc (a `docker exec` client cannot see the
// tool's CPU), by identity, never by a command-line pattern.
const TREE_SH = String.raw`
root=$(cat "$1" 2>/dev/null) || exit 3
cat /proc/[0-9]*/stat 2>/dev/null | awk -v root="$root" -v mode="$2" '
{ pid=$1; line=$0; sub(/^[0-9]+ \(.*\) /, "", line); split(line, f, " ");
  pp[pid]=f[2]; cpu[pid]=f[12]+f[13]+f[14]+f[15] }
END { if (!(root in pp)) exit 4; tree[root]=1; c=1
  while (c) { c=0; for (p in pp) if (!(p in tree) && (pp[p] in tree)) { tree[p]=1; c=1 } }
  if (mode=="pids") { for (p in tree) printf "%s ", p; print "" }
  else { s=0; for (p in tree) s+=cpu[p]; print s } }'`;
const STAMP_SH = 'echo $$ > "$1" && exec bash -c "$2"';

export function containerTree(container, pidfile, exec = spawnSync) {
  const read = (mode) => exec("docker", ["exec", container, "sh", "-c", TREE_SH, "tree", pidfile, mode],
    { timeout: PROBE_TIMEOUT_MS, encoding: "utf-8" });
  return {
    argv: (cmd) => ["exec", container, "bash", "-c", STAMP_SH, "vibeic-mcp", pidfile, cmd],
    probe: () => {
      const r = read("cpu");
      const v = r.status === 0 ? parseFloat((r.stdout || "").trim()) : NaN;
      return Number.isFinite(v) ? v : null;
    },
    kill: () => {
      const r = read("pids");
      const pids = (r.stdout || "").trim();
      if (r.status === 0 && /^[\d ]+$/.test(pids)) {
        exec("docker", ["exec", container, "sh", "-c",
          `kill -TERM ${pids} 2>/dev/null; sleep 5; kill -KILL ${pids} 2>/dev/null; true`],
          { timeout: PROBE_TIMEOUT_MS + 5_000, encoding: "utf-8" });
      }
    },
    cleanup: () => exec("docker", ["exec", container, "rm", "-f", pidfile],
      { timeout: PROBE_TIMEOUT_MS, encoding: "utf-8" }),
  };
}

/** Spawn `file argv` and supervise it by progress. Resolves to
 * {status, stdout, stderr, outcome: "natural"|"stalled"|"budget"|"launch_error",
 *  elapsedMs, error}. `tree(child)` -> {probe, kill} (default: host /proc tree). */
export function runSupervised(file, argv, {
  tree = hostTree, budgetMs = null, pollMs = DEFAULT_POLL_MS,
  stallGraceMs = DEFAULT_STALL_GRACE_MS, maxBuffer = 32 * 1024 * 1024, spawnFn = spawn,
} = {}) {
  return new Promise((resolve) => {
    const t0 = Date.now();
    const child = spawnFn(file, argv, { stdio: ["ignore", "pipe", "pipe"] });
    const watch = tree(child);
    const buf = { stdout: [], stderr: [] };
    let bytes = 0, kept = 0, outcome = "natural", lastProgress = t0, bestCpu = null, done = false;
    const take = (key) => (chunk) => {
      bytes += chunk.length;
      if (kept + chunk.length <= maxBuffer) { buf[key].push(chunk); kept += chunk.length; }
    };
    child.stdout.on("data", take("stdout"));
    child.stderr.on("data", take("stderr"));
    let seenBytes = 0;
    const stop = (why) => { if (outcome === "natural") { outcome = why; watch.kill(why); child.kill("SIGKILL"); } };
    const timer = setInterval(() => {
      if (done) return;
      const now = Date.now();
      const cpu = watch.probe();
      if (bytes > seenBytes || (cpu !== null && (bestCpu === null || cpu > bestCpu))) {
        lastProgress = now;
      }
      seenBytes = bytes;
      if (cpu !== null) bestCpu = bestCpu === null ? cpu : Math.max(bestCpu, cpu);
      if (budgetMs !== null && budgetMs !== undefined && now - t0 >= budgetMs) stop("budget");
      else if (now - lastProgress >= stallGraceMs) stop("stalled");
    }, pollMs);
    const finish = (status, error) => {
      if (done) return;
      done = true;
      clearInterval(timer);
      if (watch.cleanup) { try { watch.cleanup(); } catch { /* best effort */ } }
      resolve({
        status, outcome: error ? "launch_error" : outcome, error,
        stdout: Buffer.concat(buf.stdout).toString("utf-8"),
        stderr: Buffer.concat(buf.stderr).toString("utf-8"),
        elapsedMs: Date.now() - t0,
      });
    };
    child.on("error", (err) => finish(null, err));
    child.on("close", (code, signal) => finish(code ?? (signal ? 128 : null), null));
  });
}

/** The sentence a result carries when supervision, not the tool, ended it. */
export function stopNote(res, { budgetMs = null, stallGraceMs = DEFAULT_STALL_GRACE_MS } = {}) {
  if (res.outcome === "stalled") {
    return `[mcp-eda] STALLED: no forward progress (output and the tool's CPU both still) for `
      + `${Math.round(stallGraceMs / 1000)}s; the tool was stopped. NOT_MEASURED — this is a `
      + `finding about the run, not a verdict about the design.`;
  }
  if (res.outcome === "budget") {
    return `[mcp-eda] DECLARED BUDGET FIRED: the caller's ${Math.round(budgetMs / 1000)}s budget `
      + `ran out and the tool was stopped. NOT_MEASURED — not a verdict about the design.`;
  }
  return "";
}
