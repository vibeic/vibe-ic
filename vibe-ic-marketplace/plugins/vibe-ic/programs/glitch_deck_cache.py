"""Tier-2 deck reuse between the intermediate rounds of the glitch repair loop (step-70 plan D3).

A repair round (``glitch_repair_loop.py``) changes the drivers of a few victims and re-measures the
whole check; most tier-2 transistor decks it writes are, byte for byte, decks an earlier round of
the same run already simulated. This module is a runner wrapper around ngspice for those decks:

* The key is content only (``deck_key``): the deck text as written, with every ``.include`` /
  ``.lib <file> <section>`` replaced by the sha256 of what it reads (recursively) and the
  ``wrdata`` path neutralised; the ngspice version text, the sha256 of its executable, its ``spinit``
  and the environment variables it reads; the startup file ngspice picks (``startup_file``) and the device
  libraries it loads; and ``FORMAT``. A component that cannot be read leaves the deck uncacheable (it runs,
  nothing stored).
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
* Self-audit (WP4.2): the first hit of every kind of deck in a round and a seeded 2 % of the rest re-run
  ngspice and compare bytes; any difference disables the cache for the rest of the run (``DISABLED.json``).

The cell decks of the Step 70 preparation (``CELL_DECKS``: receiver capacitance, DC transfer curves,
holding currents) do not depend on the route and use the same key, storage gate, damage checks and
self-audit. In the repair loop they share the loop's cache and its rules. A round prepared outside the
loop reuses them from the folder VIBEIC_GLITCH_CELL_DECKS names (``named``) and stores there what it
measures; without the variable every cell is measured. The plugin's current code reads the stored ngspice
output exactly as a fresh one, so no margin, resistance or capacitance is stored. A self-audit difference
in a named folder makes the preparation measure every cell again (``flow_ic_checks.GlitchNoise``).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import uuid
import zlib
from pathlib import Path
from types import SimpleNamespace

#: Deck generator + waveform parser contract this cache stores for (bump when either changes).
FORMAT = "glitch-deck-cache/3; native output+wrdata/2"
CACHE_REL = "work/flow/glitch_deck_cache"
REQUEST_REL = "work/flow/glitch_repair_request.json"
LEDGER_REL = "reports/glitch_repair/ledger.json"
#: The decks simulate_case writes for a first attempt; retries and linear decks are never cached.
CACHED_DECKS = ("probe.sp", "aligned.sp")
#: The decks glitch_noise.receiver_capacitance, characterize and hold_resistance write.
CELL_DECKS = ("cap.sp", "dc.sp", "hold.sp")
CELL_DECKS_ENV = "VIBEIC_GLITCH_CELL_DECKS"
AUDIT_FRACTION = 0.02
AUDIT_SEED = "vibeic-glitch-deck-cache"
NGSPICE_ENV = ("SPICE_LIB_DIR", "SPICE_SCRIPTS", "SPICE_EXEC_DIR", "NGSPICE_INPUT_DIR", "OMP_NUM_THREADS")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_INCLUDE_SHA = {}


def _include_sha(path, depth, folders):
    """Memoize leaf parsing by content. A model edit can preserve both size and mtime."""
    data = path.read_bytes()
    state = _sha(data)
    if state not in _INCLUDE_SHA:
        text = expanded(path, depth, folders=folders, data=data)
        digest = _sha(text.encode())
        if re.search(r"(?im)^\s*\.(?:inc|include|lib)\b", text):
            return digest
        _INCLUDE_SHA[state] = digest
    return _INCLUDE_SHA[state]


def expanded(path, depth=0, *, folders=(), data=None):
    """Deck text with every include replaced by the sha256 of its own expansion, and the wrdata
    output path neutralised. Raises OSError/ValueError when an include cannot be read."""
    out = []
    path = Path(path)
    folders = (*folders, path.parent)
    text = path.read_text() if data is None else data.decode()
    for line in text.splitlines():
        words = line.split()
        head = words[0].lower() if words else ""
        if head in (".include", ".inc") or head == ".lib" and len(words) == 3:
            if len(words) != (2 if head != ".lib" else 3):
                raise ValueError(f"unparsed include line in {path}: {line!r}")
            if depth > 16:
                raise ValueError(f"include nesting too deep in {path}")
            target = Path(words[1].strip("\"'"))
            if not target.is_absolute():
                # ngspice can find a namesake in cwd or an outer include directory.
                # Reuse only when its search order cannot change the file read.
                expected = path.parent / target
                for folder in folders[:-1]:
                    candidate = folder / target
                    if candidate != expected:
                        try:
                            candidate.stat()
                        except FileNotFoundError:
                            continue
                        raise ValueError(f"ambiguous include in {path}: {target}")
                target = expected
            inner = _include_sha(target, depth + 1, folders)
            out.append(f"{head} sha256:{inner}" + (f" {words[2]}" if head == ".lib" else ""))
        elif head == ".lib" and len(words) > 3:  # a comment, or a file name with a space
            raise ValueError(f"unparsed library line in {path}: {line!r}")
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
    library = os.environ.get("SPICE_LIB_DIR") or exe.parent.parent / "share" / "ngspice"
    spinit = Path(os.environ.get("SPICE_SCRIPTS") or Path(library) / "scripts") / "spinit"
    parts = {"version": (version.stdout + version.stderr).strip(), "exe_sha256": _sha(exe.read_bytes()),
             "spinit_sha256": _sha(spinit.read_bytes()) if spinit.is_file() else "absent",
             "env": {name: os.environ.get(name) for name in NGSPICE_ENV}}
    if version.returncode or not parts["version"]:
        raise OSError(f"ngspice --version failed: {version.returncode}")
    return json.dumps(parts, sort_keys=True)


def _startup(cwd):
    """The startup texts analog_native_sim records with a kept waveform; deck_key uses startup_file."""
    texts = []
    for folder in (Path(cwd), Path(os.path.expanduser("~"))):
        path = folder / ".spiceinit"
        texts.append(path.read_text() if path.is_file() else "absent")
    return "\n\0\n".join(texts)


def startup_file(deck_folder, cwd):
    """The one user startup file ngspice reads (its main.c): `.spiceinit`, else `spice.rc`, in the first of the
    deck's folder, SPICE_USERINIT_DIR, the working folder, HOME and USERPROFILE that has one; None without one."""
    for folder in (deck_folder, os.environ.get("SPICE_USERINIT_DIR"), "", os.environ.get("HOME"),
                   os.environ.get("USERPROFILE")):
        if folder is not None:
            for name in (".spiceinit", "spice.rc"):
                path = Path(cwd) / folder / name
                if os.access(path, os.R_OK):
                    return path
    return None


def _startup_content(deck_folder, cwd):
    """The startup file's text and the sha256 of every device library it loads. ValueError when it runs another
    script or names a library by a path ngspice would search for: what is loaded is then not known here."""
    path = startup_file(deck_folder, cwd)
    if path is None:
        return "absent"
    text = path.read_text()
    parts = [text]
    for line in text.splitlines():
        words = line.replace(";", " ").split()
        if not words or words[0].startswith("*"):
            continue
        if "source" in map(str.lower, words):
            raise ValueError(f"{path} runs another script: {line!r}")
        if {"osdi", "pre_osdi", "codemodel"} & set(map(str.lower, words)):
            for word in words[1:]:
                library = Path(os.path.expandvars(word.strip("\"'")))
                if not library.is_absolute():
                    raise ValueError(f"{path} loads a library without a full path: {line!r}")
                parts.append(_sha(library.read_bytes()))
    return "\0".join(parts)


def deck_key(deck_path, simulator, cwd):
    """(key, components) of a deck run by `ngspice -b deck` in `cwd`."""
    parts = {"deck": _sha(expanded(deck_path, folders=(Path(cwd),)).encode()), "simulator": _sha(simulator.encode()),
             "spiceinit": _sha(_startup_content(Path(deck_path).parent, cwd).encode()), "format": FORMAT}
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


def _waves(text):
    """(path, column count, first and last scale value) of every wrdata file of a deck, each with the
    analysis before it. A DC sweep's stop value is half a step past its last point."""
    from glitch_noise import _spice_seconds
    waves, scale = [], None
    for line in text.splitlines():
        words = line.split()
        if words[:1] == ["tran"] and len(words) >= 3:
            scale = 0.0, _spice_seconds(words[2])
        elif words[:1] == ["dc"] and len(words) == 5:
            start, stop, step = map(float, words[2:])
            scale = start, stop - step
        elif words[:1] == ["wrdata"] and len(words) > 2:
            if scale is None:
                raise ValueError("wrdata before any analysis")
            waves.append((Path(words[1]), len(words) - 2 + 1, *scale))
    if not waves:
        raise ValueError("deck has no wrdata or analysis line")
    return waves


def complete(process, waves):
    """The storage gate: ngspice exit 0, no aborted transient, and waveforms the deck's own reader would
    accept (native row count, first to last scale value, the sample index column intact)."""
    if process is None or process.returncode != 0 or not all(wave[0].is_file() for wave in waves):
        return False
    log = (process.stdout or "") + "\n" + (process.stderr or "")
    if re.search(r"^\s*tran simulation\(s\) aborted\s*$", log, re.I | re.M):
        return False
    counts = re.findall(r"^\s*No\. of Data Rows\s*:\s*([0-9]+)\s*$", process.stdout or "", re.M)
    return len(counts) == len(waves) and all(
        _whole(*wave, int(count)) for wave, count in zip(waves, counts))


def _whole(wave, width, start, end, count):
    direction = 1 if end > start else -1
    first = last = None
    rows = 0
    try:
        with wave.open() as data:
            for sample, line in enumerate(data):
                numbers = [float(x) for x in line.split()]
                if len(numbers) != width or not all(map(math.isfinite, numbers)) or numbers[-1] != sample:
                    return False
                if last is not None and direction * (numbers[0] - last) < 0:
                    return False
                first = numbers[0] if first is None else first
                last, rows = numbers[0], rows + 1
    except (OSError, ValueError):
        return False
    return (rows == count and rows > 0 and math.isclose(first, start, rel_tol=1e-6)
            and direction * (end - last) <= abs(end - start) * 1e-6)


def _output_sha(stdout, stderr, lengths, data):
    return _sha(json.dumps([stdout, stderr, lengths]).encode() + b"\n" + data)


class DeckCache:
    def __init__(self, folder, *, read, source, seed=AUDIT_SEED, simulator=None, audit_first=True):
        self.folder = Path(folder)
        self.source = source
        self.seed = seed
        self.lock = threading.Lock()
        self.disabled, self.read, self.write = False, read, True
        self.switched_off()
        self._simulator = simulator
        self.audit_first = audit_first
        self.hits, self.misses, self.stored, self.uncacheable = [], {}, 0, {}
        self.audits, self.saved_seconds = [], 0.0
        self.audited_kinds = set()

    def switched_off(self):
        """Whether a self-audit difference, in this job or in another one using the folder, ended its use."""
        if not self.disabled and (self.folder / "DISABLED.json").is_file():
            self.disabled, self.read, self.write = True, False, False
        return self.disabled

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
        return self.folder / key[:2] / f"{key}.gz"

    def lookup(self, key):
        """(meta, waveform bytes) of the verified stored entry for `key`, or (None, reason)."""
        try:
            head, _, data = gzip.decompress(self._entry(key).read_bytes()).partition(b"\n")
            meta = json.loads(head)
            lengths = list(map(int, meta["wave_bytes"]))
            output = _output_sha(meta["stdout"], meta["stderr"], lengths, data)
            named, source = (meta["key"], meta["format"]), dict(meta["source"])
        except FileNotFoundError:
            return None, "absent"
        except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError, AttributeError):
            return None, "unreadable"
        if named != (key, FORMAT):
            return None, "key_or_format_mismatch"
        if sum(lengths) != len(data) or output != meta.get("output_sha256"):
            return None, "size_or_hash_mismatch"
        return ({**meta, "source": source}, data), None

    def store(self, key, parts, deck, waves, process, seconds):
        """One read-only gzip file per deck: a JSON line, then the bytes of its waveform files."""
        place = self._entry(key)
        temporary = place.with_name(f".tmp-{uuid.uuid4().hex}")
        try:
            if place.exists() and self.lookup(key)[0] is not None:
                return
            files = [wave[0].read_bytes() for wave in waves]
            data, out, err = b"".join(files), process.stdout or "", process.stderr or ""
            lengths = list(map(len, files))
            meta = {"key": key, "format": FORMAT, "components": parts, "wave_bytes": lengths,
                    "output_sha256": _output_sha(out, err, lengths, data), "stdout": out, "stderr": err,
                    "source": {**self.source, "deck": str(deck), "ngspice_seconds": seconds}}
            place.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(gzip.compress(json.dumps(meta, sort_keys=True).encode() + b"\n" + data, 6))
            os.chmod(temporary, 0o444)
            os.replace(temporary, place)
            with self.lock:
                self.stored += 1
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _audited(self, key, kind):
        """The first hit of each kind of deck in the round, then a seeded AUDIT_FRACTION of the rest."""
        with self.lock:
            first = kind not in self.audited_kinds
            self.audited_kinds.add(kind)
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

    def runner(self, run, decks=CACHED_DECKS):
        """`run` with the decks named in `decks` served from / stored into the cache."""
        def call(argv, cwd):
            deck = _deck_argv(argv)
            if deck is None or deck.name not in decks or self.switched_off():
                return run(argv, cwd)
            try:
                waves = _waves(deck.read_text())
                key, parts = deck_key(deck, self.simulator(), cwd)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                self._count(self.uncacheable, type(exc).__name__)
                return run(argv, cwd)
            if self.read:
                found, reason = self.lookup(key)
                if found is not None:
                    meta, data = found
                    if self._audited(key, deck.name):
                        process = run(argv, cwd)
                        fresh = b"".join(w[0].read_bytes() for w in waves) if complete(process, waves) else None
                        same = fresh == data
                        with self.lock:
                            self.audits.append({"deck": str(deck), "key": key, "identical": same})
                        if not same:
                            self.disable(f"self-audit: fresh ngspice differs from the stored waveform of {key}")
                        return process
                    at = 0
                    for (wave, *_), size in zip(waves, meta["wave_bytes"], strict=True):
                        wave.parent.mkdir(parents=True, exist_ok=True)
                        temporary = wave.with_name(wave.name + f".cache-{uuid.uuid4().hex}")
                        temporary.write_bytes(data[at:at + size])
                        os.replace(temporary, wave)
                        at += size
                    if b"".join(w[0].read_bytes() for w in waves) != data:
                        for wave, *_ in waves:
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
            if self.write and complete(process, waves):
                self.store(key, parts, deck, waves, process, seconds)
            return process
        return call

    def disk_bytes(self):
        """Bytes the cache folder holds now (stored waveforms and their metadata)."""
        try:
            return sum(p.stat().st_size for p in self.folder.rglob("*") if p.is_file())
        except OSError:
            return None

    def summary(self, root=None):
        """Counts for glitch_noise.json, with the runs the hits come from; the per-deck hit list (source
        run and key) goes to `root`/deck_cache.json when given."""
        sources = {}
        for hit in self.hits:
            run = json.dumps({k: v for k, v in hit["source"].items() if k not in ("deck", "ngspice_seconds")},
                             sort_keys=True)
            sources[run] = sources.get(run, 0) + 1
        out = {"mode": "read+write" if self.read else "write" if self.write else "disabled",
               "source": self.source, "format": FORMAT, "hits": len(self.hits),
               "hit_sources": [{**json.loads(run), "hits": n} for run, n in sorted(sources.items())],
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


def named(design_dir):
    """The cell decks in the folder VIBEIC_GLITCH_CELL_DECKS names, for a round without the loop's cache;
    None without the variable, or in the loop's final round (every deck simulated)."""
    folder = os.environ.get(CELL_DECKS_ENV)
    if not folder:
        return None
    try:
        final = json.loads((Path(str(design_dir)) / REQUEST_REL).read_text()).get("final")
    except (OSError, ValueError):
        final = False
    if final:
        return None
    return DeckCache(folder, read=True, source={
        "project": str(design_dir), "host": platform.node(),
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
