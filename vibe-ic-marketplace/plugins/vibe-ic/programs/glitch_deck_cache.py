"""Tier-2 deck reuse between the intermediate rounds of the glitch repair loop (step-70 plan D3).

A repair round (``glitch_repair_loop.py``) changes the drivers of a few victims and re-measures the
whole check; most tier-2 transistor decks it writes are, byte for byte, decks an earlier round of
the same run already simulated. This module is a runner wrapper around ngspice for those decks:

* The key is content only (``deck_key``): the deck text as written, with every ``.include`` /
  ``.lib <file> <section>`` replaced by the sha256 of what it reads (recursively) and the
  ``wrdata`` path neutralised; the ngspice version text, the sha256 of its executable, its ``spinit``
  and the environment variables it reads; the ``.spiceinit`` of the working folder and of HOME; and
  ``FORMAT``. A component that cannot be read leaves the deck uncacheable (it runs, nothing stored).
* Only a deck whose ngspice exited 0 with ngspice's own completion and a waveform passing the same
  structural checks ``simulate_case`` applies is stored, read-only, by a temporary folder renamed
  into place. Retry decks (``*_retry.sp``), stopped, failed or incomplete decks are never stored.
* A hit returns the stored ngspice output and the byte-identical waveform at the path the deck
  names; ``simulate_case`` then parses, validates and judges it under the current gate exactly as a
  fresh run. No verdict is stored. A missing or altered entry (size, sha256, key, format) is a miss.
* Reading happens ONLY in a repair round whose request names victims or edits and is not ``final`` (this
  includes the first round of a run resumed with a saved request). The official path (no loop) has
  no cache; the ``final`` round neither reads nor writes. A round with hits is judged by the repair
  loop like any other, but the loop never ends on one: whenever the round about to be published, or
  the adopted design's measurement, used a cached deck, it checks the adopted design once more with
  every deck simulated (``glitch_repair_loop.after_check``). Signoff waveforms therefore always come
  from that round's own ngspice (plan F13).
* Self-audit (WP4.2): the first hit of every round and a seeded 2 % of the rest re-run ngspice and
  compare bytes; any difference disables the cache for the rest of the run (``DISABLED.json``).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

#: Deck generator + waveform parser contract this cache stores for (bump when either changes).
FORMAT = "glitch-deck-cache/1; simulate_case deck+wrdata/1"
CACHE_REL = "work/flow/glitch_deck_cache"
REQUEST_REL = "work/flow/glitch_repair_request.json"
LEDGER_REL = "reports/glitch_repair/ledger.json"
#: The decks simulate_case writes for a first attempt; retries and linear decks are never cached.
CACHED_DECKS = ("probe.sp", "aligned.sp")
AUDIT_FRACTION = 0.02
AUDIT_SEED = "vibeic-glitch-deck-cache"
NGSPICE_ENV = ("SPICE_LIB_DIR", "SPICE_SCRIPTS", "SPICE_EXEC_DIR", "NGSPICE_INPUT_DIR", "OMP_NUM_THREADS")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def expanded(path, depth=0):
    """Deck text with every include replaced by the sha256 of its own expansion, and the wrdata
    output path neutralised. Raises OSError/ValueError when an include cannot be read."""
    out = []
    path = Path(path)
    for line in path.read_text(errors="strict").splitlines():
        words = line.split()
        head = words[0].lower() if words else ""
        if head in (".include", ".inc") or head == ".lib" and len(words) == 3:
            if len(words) != (2 if head != ".lib" else 3):
                raise ValueError(f"unparsed include line in {path}: {line!r}")
            if depth > 16:
                raise ValueError(f"include nesting too deep in {path}")
            target = Path(words[1].strip("\"'"))
            target = target if target.is_absolute() else path.parent / target
            inner = _sha(expanded(target, depth + 1).encode())
            out.append(f"{head} sha256:{inner}" + (f" {words[2]}" if head == ".lib" else ""))
        elif head == "wrdata" and len(words) > 2:
            out.append("wrdata <wave> " + " ".join(words[2:]))
        else:
            out.append(line)
    return "\n".join(out)


def simulator_id(executable=None):
    """`ngspice --version`, the sha256 of the executable and of its spinit, ngspice's environment."""
    exe = executable or shutil.which("ngspice")
    if not exe:
        raise OSError("ngspice is not on PATH")
    exe = Path(exe).resolve()
    version = subprocess.run([str(exe), "--version"], capture_output=True, text=True)
    spinit = exe.parent.parent / "share" / "ngspice" / "scripts" / "spinit"
    parts = {"version": (version.stdout + version.stderr).strip(), "exe_sha256": _sha(exe.read_bytes()),
             "spinit_sha256": _sha(spinit.read_bytes()) if spinit.is_file() else "absent",
             "env": {name: os.environ.get(name) for name in NGSPICE_ENV}}
    if version.returncode or not parts["version"]:
        raise OSError(f"ngspice --version failed: {version.returncode}")
    return json.dumps(parts, sort_keys=True)


def _startup(cwd):
    texts = []
    for folder in (Path(cwd), Path(os.path.expanduser("~"))):
        path = folder / ".spiceinit"
        texts.append(path.read_text() if path.is_file() else "absent")
    return "\n\0\n".join(texts)


def deck_key(deck_path, simulator, cwd):
    """(key, components) of a deck run by `ngspice -b deck` in `cwd`."""
    parts = {"deck": _sha(expanded(deck_path).encode()), "simulator": _sha(simulator.encode()),
             "spiceinit": _sha(_startup(cwd).encode()), "format": FORMAT}
    digest = hashlib.sha256()
    for name in ("deck", "simulator", "spiceinit", "format"):
        digest.update(f"{name}={parts[name]}".encode() + b"\0")
    return digest.hexdigest(), parts


def _deck_argv(argv):
    """The deck of an `[timeout ...] ngspice -b <deck>` command, else None."""
    argv = [str(a) for a in argv]
    names = [Path(a).name for a in argv]
    if "ngspice" not in names:
        return None
    i = names.index("ngspice")
    if argv[i + 1:i + 2] != ["-b"] or len(argv) != i + 3:
        return None
    return Path(argv[i + 2])


def _wave_and_end(text):
    """The waveform path, column count and transient end of a simulate_case deck."""
    wave = end = None
    width = 0
    for line in text.splitlines():
        words = line.split()
        if words[:1] == ["wrdata"] and len(words) > 2:
            wave, width = Path(words[1]), len(words) - 2 + 1
        elif words[:1] == ["tran"] and len(words) >= 3:
            end = float(words[2])
    if wave is None or end is None:
        raise ValueError("deck has no wrdata or tran line")
    return wave, width, end


def complete(process, wave, width, end):
    """The storage gate: ngspice exit 0, no aborted transient, and a waveform simulate_case would
    accept (native row count, time zero to the transient end, the sample index column intact)."""
    if process is None or process.returncode != 0 or not wave.is_file():
        return False
    log = (process.stdout or "") + "\n" + (process.stderr or "")
    if re.search(r"^\s*tran simulation\(s\) aborted\s*$", log, re.I | re.M):
        return False
    counts = re.findall(r"^\s*No\. of Data Rows\s*:\s*([0-9]+)\s*$", process.stdout or "", re.M)
    if len(counts) != 1:
        return False
    first = last = None
    rows = 0
    try:
        with wave.open() as data:
            for sample, line in enumerate(data):
                numbers = [float(x) for x in line.split()]
                if len(numbers) != width or not all(map(math.isfinite, numbers)) or numbers[-1] != sample:
                    return False
                if last is not None and numbers[0] < last:
                    return False
                first = numbers[0] if first is None else first
                last, rows = numbers[0], rows + 1
    except (OSError, ValueError):
        return False
    return rows == int(counts[0]) and rows > 0 and first == 0.0 and last >= end * (1 - 1e-6)


class DeckCache:
    def __init__(self, folder, *, read, source, seed=AUDIT_SEED, simulator=None, audit_first=True):
        self.folder = Path(folder)
        self.source = source
        self.seed = seed
        self.lock = threading.Lock()
        self.disabled = (self.folder / "DISABLED.json").is_file()
        self.read = read and not self.disabled
        self.write = not self.disabled
        self._simulator = simulator
        self.audit_first = audit_first
        self.hits, self.misses, self.stored, self.uncacheable = [], {}, 0, {}
        self.audits, self.saved_seconds = [], 0.0

    def simulator(self):
        with self.lock:
            if self._simulator is None:
                try:
                    self._simulator = simulator_id()
                except (OSError, subprocess.SubprocessError) as exc:  # every deck runs uncached
                    self._simulator = exc
            if isinstance(self._simulator, Exception):
                raise OSError(f"simulator identity unavailable: {self._simulator!r}")
            return self._simulator

    def _count(self, table, reason):
        with self.lock:
            table[reason] = table.get(reason, 0) + 1

    def _entry(self, key):
        return self.folder / key[:2] / key

    def lookup(self, key):
        """The verified stored entry for `key`, or (None, reason)."""
        place = self._entry(key)
        try:
            meta = json.loads((place / "meta.json").read_text())
        except FileNotFoundError:
            return None, "absent"
        except (OSError, ValueError):
            return None, "meta_unreadable"
        if meta.get("key") != key or meta.get("format") != FORMAT:
            return None, "key_or_format_mismatch"
        try:
            data = (place / "wave.txt").read_bytes()
        except OSError:
            return None, "wave_missing"
        if len(data) != meta.get("wave_bytes") or _sha(data) != meta.get("wave_sha256"):
            return None, "wave_size_or_hash_mismatch"
        return (meta, data), None

    def store(self, key, parts, deck, wave, process, seconds):
        place = self._entry(key)
        if place.exists():
            return
        data = wave.read_bytes()
        tmp = place.parent / f".tmp-{uuid.uuid4().hex}"
        tmp.mkdir(parents=True)
        try:
            (tmp / "wave.txt").write_bytes(data)
            meta = {"key": key, "format": FORMAT, "components": parts, "wave_sha256": _sha(data),
                    "wave_bytes": len(data), "stdout": process.stdout or "", "stderr": process.stderr or "",
                    "source": {**self.source, "deck": str(deck), "ngspice_seconds": seconds}}
            (tmp / "meta.json").write_text(json.dumps(meta, sort_keys=True))
            for name in ("wave.txt", "meta.json"):
                os.chmod(tmp / name, 0o444)
            os.rename(tmp, place)
            with self.lock:
                self.stored += 1
        except OSError:
            pass
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)

    def _audited(self, key):
        """The first hit of the round, then a seeded AUDIT_FRACTION of the rest."""
        with self.lock:
            first = not self.hits and not self.audits
        draw = int(_sha(f"{self.seed}:{self.source.get('round')}:{key}".encode())[:8], 16) / 2 ** 32
        return (first and self.audit_first) or draw < AUDIT_FRACTION

    def disable(self, reason):
        with self.lock:
            self.disabled, self.read, self.write = True, False, False
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / "DISABLED.json").write_text(json.dumps({"reason": reason, "source": self.source}))
        except OSError:
            pass

    def runner(self, run):
        """`run` with tier-2 first-attempt decks served from / stored into the cache."""
        import time

        def call(argv, cwd):
            deck = _deck_argv(argv)
            if deck is None or deck.name not in CACHED_DECKS or not (self.read or self.write):
                return run(argv, cwd)
            try:
                text = deck.read_text()
                wave, width, end = _wave_and_end(text)
                key, parts = deck_key(deck, self.simulator(), cwd)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                self._count(self.uncacheable, type(exc).__name__)
                return run(argv, cwd)
            if self.read:
                found, reason = self.lookup(key)
                if found is not None:
                    meta, data = found
                    if self._audited(key):
                        process = run(argv, cwd)
                        fresh = wave.read_bytes() if complete(process, wave, width, end) else None
                        same = fresh == data
                        with self.lock:
                            self.audits.append({"deck": str(deck), "key": key, "identical": same})
                        if not same:
                            self.disable(f"self-audit: fresh ngspice differs from the stored waveform of {key}")
                        return process
                    wave.parent.mkdir(parents=True, exist_ok=True)
                    temporary = wave.with_name(wave.name + f".cache-{uuid.uuid4().hex}")
                    temporary.write_bytes(data)
                    os.replace(temporary, wave)
                    if _sha(wave.read_bytes()) != meta["wave_sha256"]:
                        wave.unlink(missing_ok=True)
                        self._count(self.misses, "restore_mismatch")
                    else:
                        with self.lock:
                            self.hits.append({"deck": str(deck), "key": key, "source": meta["source"]})
                            self.saved_seconds += meta["source"].get("ngspice_seconds") or 0.0
                        (deck.parent / f"{deck.stem}.cache_hit.json").write_text(
                            json.dumps({"key": key, "source": meta["source"]}, sort_keys=True) + "\n")
                        return SimpleNamespace(returncode=0, stdout=meta["stdout"], stderr=meta["stderr"])
                else:
                    self._count(self.misses, reason)
            began = time.monotonic()
            process = run(argv, cwd)
            seconds = time.monotonic() - began
            if self.write and complete(process, wave, width, end):
                self.store(key, parts, deck, wave, process, seconds)
            return process
        return call

    def disk_bytes(self):
        """Bytes the cache folder holds now (stored waveforms and their metadata)."""
        try:
            return sum(p.stat().st_size for p in self.folder.rglob("*") if p.is_file())
        except OSError:
            return None

    def summary(self, root=None):
        """Counts for glitch_noise.json; the per-deck hit list (source run and key) goes to
        `root`/deck_cache.json when given."""
        out = {"mode": "read+write" if self.read else "write" if self.write else "disabled",
               "source": self.source, "format": FORMAT, "hits": len(self.hits),
               "misses": sum(self.misses.values()), "miss_reasons": dict(sorted(self.misses.items())),
               "stored": self.stored, "uncacheable": dict(sorted(self.uncacheable.items())),
               "saved_ngspice_seconds": self.saved_seconds,
               "self_audit": {"seed": self.seed, "fraction": AUDIT_FRACTION, "audited": len(self.audits),
                              "identical": sum(a["identical"] for a in self.audits),
                              "different": [a for a in self.audits if not a["identical"]]},
               "disabled": self.disabled, "disk_bytes": self.disk_bytes()}
        if root is not None:
            path = Path(root) / "deck_cache.json"
            path.write_text(json.dumps({**out, "hit_list": self.hits, "audit_list": self.audits},
                                       indent=1, sort_keys=True) + "\n")
            out["hit_list_file"] = str(path)
        return out


def for_project(design_dir):
    """The cache of a glitch repair loop in progress, or None (no loop in this run, or the final
    round). Reads only in an intermediate repair round: a request naming victims or edits, not final."""
    if not design_dir:
        return None
    project = Path(str(design_dir))
    folder = project / CACHE_REL
    if not folder.is_dir():
        return None
    try:
        request = json.loads((project / REQUEST_REL).read_text())
    except (OSError, ValueError):
        request = {}
    if request.get("final"):
        return None
    try:
        number = len(json.loads((project / LEDGER_REL).read_text()).get("passes") or [])
    except (OSError, ValueError):
        number = 0
    return DeckCache(folder, read=bool(request.get("victims") or request.get("edits")), source={"round": number})
