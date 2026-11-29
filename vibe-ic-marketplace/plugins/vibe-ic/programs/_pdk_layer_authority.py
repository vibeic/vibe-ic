#!/usr/bin/env python3
"""_pdk_layer_authority — what a TECHNOLOGY says, read from the PDK volume.

Two questions the tape-out precheck used to answer from a DECLARATION, and one
place that answers both from the process itself (vibe-ic#2058, FP-10 and the
orchestrator's ForbiddenLayers ruling of 2026-09-06):

    layer_table(volume, include_technology=True)
                            the union of installed KLayout layer properties,
                            layer maps and explicit Magic calma declarations.
    library_text_layers(v)  additional TEXT purposes in installed reference GDS;
                            these never authorize drawing on the same pair.
    seal_ring_facility(v)   whether the volume ships a recognized seal-ring
                            provider. Caller support and actual generation
                            are separate obligations; a Magic provider is
                            available even before its geometry is declared.

WHY A DECLARATION CANNOT ANSWER EITHER
======================================
`seal_ring_required: false` and `forbidden_layers: []` are both a design saying
"do not check this". MEASURED on spm x gf180mcuD (lane czspmfp, image label
0.3.46): `General.SealRing` reported NOT_DETERMINED for a declared `false`
while `die_finishing_gen` treated the SAME false as a decided not-applicable
and wrote its SKIPPED marker — two consumers of one declaration disagreeing
about what it means, and neither able to reach a PASS. `General.ForbiddenLayers`
reported NOT_DETERMINED over 32 layer/datatype pairs because nobody had written
a list down.

A NOT_APPLICABLE is legitimate ONLY when it is a fact about the PROCESS: this
technology has no seal-ring facility, so there is nothing to check and nothing
to declare away. That is derivable, and it is derived here. A DECLARED false is
refused, and says so.

WHAT COUNTS AS THE LAYER TABLE
==============================
The KLayout layer-properties documents (`*.lyp`) the technology ships beside its
`.lyt`, together with its layer maps and Magic technology declarations. A `.lyp`
is XML with one
`<source>layer/datatype@cv</source>` per entry, optionally prefixed by a name
(`LVS_RF 100/5@1`), and it is the same shape in every PDK the pinned image
carries. MEASURED over that image (label 0.3.46), parsing only `<source>`:

    gf180mcuD   118 pairs   libs.tech/klayout/tech/gf180mcu.lyp
    sky130A     429 pairs   libs.tech/klayout/tech/sky130A.lyp
    ihp-sg13g2  378 pairs   libs.tech/klayout/tech/sg13g2.lyp
    asap7         -         no libs.tech/klayout at all
    nangate45     -         no libs.tech/klayout at all

All readable declarations are combined; one viewer file is not necessarily a
complete inventory of label purposes. Installed reference-library TEXT is a
separate text-only authority, queried only for purposes absent from that union.
The candidate design's GDS is never a source of technology permission.

A volume with no readable table returns None. NOT_DETERMINED is the answer
then, naming the authority that was missing — never an empty ALLOWED set, which
would make every layer in every GDS forbidden at once.

RESOLVING THE VOLUME FROM A PDK NAME
====================================
The name a run resolves is not always the volume's directory name: MEASURED on
spm, `tapeout_precheck` published `pdk="gf180mcu"` (read from the run's own tool
logs) while the volume is `gf180mcuD`. Resolution therefore tries, in order,
recording every attempt so an absence names specific paths:

    1. `pdk_registry.json` entry whose `name` matches exactly
    2. ... whose `basename(container_path)` matches exactly
    3. ... whose `name` starts with the asked-for name, UNIQUELY. Two
       candidates is an ambiguity and returns nothing: a confident answer about
       which of two processes was meant is exactly the kind of guess this
       module exists to remove.
    4. `$PDK_ROOT/<name>` — the environment, consulted last and only when the
       registry said nothing, because the environment is a fact about the
       machine and not about the design.

chip-AGNOSTIC: no foundry, vendor, node or SKU literal. Every name here comes
from `pdk_registry.json`, from the caller, or from the environment; the two
relative paths are PDK STRUCTURE (the layout every KLayout-integrated PDK
uses), and the seal-ring one is imported from `die_finishing_gen` rather than
re-spelled so the two cannot drift.
"""
from __future__ import annotations

import vibeic_temp as _vtmp

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

_HERE = Path(__file__).resolve().parent

#: KLayout technology directories, in the order a technology lays them out.
_LYP_GLOBS = (
    "libs.tech/klayout/tech/*.lyp",
    "libs.tech/klayout/*.lyp",
)
_MAP_GLOBS = ("libs.tech/klayout/tech/*.map", "libs.tech/klayout/*.map")
_MAGIC_GLOBS = ("libs.tech/magic/*.tech",)
#: `<source>` payloads are `[<name> ]<layer>/<datatype>[@<cellview>]`. Anchored
#: to the END of the payload's first `@`-free token group so a name carrying
#: digits (`met1`, `sg13g2`) cannot be read as a layer number.
_SOURCE_RE = re.compile(r"<source>([^<]*)</source>")
_PAIR_RE = re.compile(r"(?:^|\s)(\d+)\s*/\s*(\d+)\s*$")

LayerKey = Tuple[int, int]

_REMOTE_GLOB_SCRIPT = (
    "import fnmatch,json,os,sys\n"
    "from pathlib import Path\n"
    "parent=Path(sys.argv[1])/Path(sys.argv[2]).parent\n"
    "name=Path(sys.argv[2]).name\n"
    "try:\n"
    " with os.scandir(parent) as entries:\n"
    "  found=sorted(e.path for e in entries if fnmatch.fnmatchcase(e.name,name))\n"
    "except (FileNotFoundError,NotADirectoryError): found=[]\n"
    "print(json.dumps(found))\n"
)
_REALPATH_SCRIPT = (
    "from pathlib import Path; import sys; "
    "print(Path(sys.argv[1]).resolve(strict=True))"
)

# Keep binary library scans in the selected PDK's filesystem. Only the small
# purpose inventory and digest cross an image/container boundary, never GDS.
_GDS_TEXT_LAYERS_SCRIPT = '''import hashlib,json,struct,sys
from pathlib import Path
raw=Path(sys.argv[1]).read_bytes()
if raw[:4] != b'\\x00\\x06\\x00\\x02': raise ValueError('missing GDSII HEADER')
offset=0; text=False; layer=None; purpose=None; pairs=set(); complete=False
while offset < len(raw):
 if len(raw)-offset < 4: raise ValueError('truncated GDSII header')
 size,record,dtype=struct.unpack_from('>HBB',raw,offset)
 if size < 4 or size % 2 or offset+size > len(raw): raise ValueError('invalid GDSII record')
 if record == 0x0c: text=True; layer=None; purpose=None
 elif text and record in (0x0d,0x16):
  if size != 6 or dtype != 2: raise ValueError('invalid GDSII text purpose')
  value=struct.unpack_from('>H',raw,offset+4)[0]
  if record == 0x0d: layer=value
  else: purpose=value
 elif record == 0x11:
  if text:
   if layer is None or purpose is None: raise ValueError('incomplete GDSII TEXT')
   pairs.add((layer,purpose))
  text=False
 elif record == 0x04: complete=True; break
 offset+=size
if not complete or text: raise ValueError('missing GDSII ENDLIB')
print(json.dumps({'pairs':sorted(pairs),'sha256':hashlib.sha256(raw).hexdigest()}))
'''


def _text_layers_result(rc, out, path):
    if rc:
        raise OSError(f"PDK GDS text scan rc={rc}: {path}")
    try:
        return json.loads(out)
    except ValueError as exc:
        raise OSError(f"unreadable PDK GDS text inventory: {path}") from exc


def _remote_glob_argv(root: str, pattern: str) -> List[str]:
    return ["python3", "-c", _REMOTE_GLOB_SCRIPT, root, pattern]


def _local_glob(root: Path, pattern: str) -> List[str]:
    """List a single directory; missing is empty, unreadable is an error."""
    parent = root / Path(pattern).parent
    try:
        with os.scandir(parent) as entries:
            return sorted(e.path for e in entries
                          if fnmatch.fnmatchcase(e.name, Path(pattern).name))
    except (FileNotFoundError, NotADirectoryError):
        return []


def _environment_query(path: Path, operation: str, pattern: str = "",
           environ: Optional[Dict[str, str]] = None) -> Any:
    """Read the PDK where this run's tools run, never a different host copy.

    Phase 3 publishes EDA_CONTAINER to its descendant gates. A host-side
    precheck must ask that container about its technology, just as PnR does.
    Without a container route (including execution inside the image), use
    the local filesystem. An unreachable selected container is an unknown,
    not permission to borrow the host's PDK or declare a facility absent.
    """
    import _container_exec as cex
    env = os.environ if environ is None else environ
    container = env.get("EDA_CONTAINER") or env.get("VIBEIC_EDA_CONTAINER")
    if container and not cex.no_container_route():
        script = (
            "import fnmatch,json,os,sys; from pathlib import Path\n"
            "p=Path(sys.argv[1]); op=sys.argv[2]\n"
            "if op == 'is_dir': result=p.is_dir()\n"
            "elif op == 'is_file': result=p.is_file()\n"
            "elif op == 'glob':\n"
            " pattern=Path(sys.argv[3]); parent=p / pattern.parent\n"
            " try:\n"
            "  with os.scandir(parent) as entries:\n"
            "   result=sorted(e.path for e in entries if fnmatch.fnmatchcase(e.name, pattern.name))\n"
            " except (FileNotFoundError, NotADirectoryError): result=[]\n"
            "elif op == 'read': result=p.read_text(encoding='utf-8', errors='replace')\n"
            "elif op == 'realpath': result=str(p.resolve(strict=True))\n"
            "else: raise ValueError(op)\n"
            "print(json.dumps(result))\n"
        )
        argv = [str(path), operation, pattern]
        if operation == "text_layers":
            script, argv = _GDS_TEXT_LAYERS_SCRIPT, [str(path)]
        try:
            cp = subprocess.run(
                cex.docker_exec_argv(container, "python3", "-c", script,
                                     *argv),
                capture_output=True, text=True)
            if cp.returncode:
                raise OSError(f"rc={cp.returncode}: {cp.stderr.strip()}")
            return json.loads(cp.stdout)
        except (OSError, ValueError) as exc:
            raise OSError(f"PDK query in container {container!r}: {exc}") from exc
    if operation == "is_dir":
        return path.is_dir()
    if operation == "is_file":
        return path.is_file()
    if operation == "glob":
        return _local_glob(path, pattern)
    if operation == "read":
        return path.read_text(encoding="utf-8", errors="replace")
    if operation == "realpath":
        return str(path.resolve(strict=True))
    if operation == "text_layers":
        cp = subprocess.run([sys.executable, "-c", _GDS_TEXT_LAYERS_SCRIPT, str(path)],
                            capture_output=True, text=True)
        return _text_layers_result(cp.returncode, cp.stdout, path)
    raise ValueError(operation)


class LocalReader:
    """The process's own filesystem — the pre-seam behaviour, unchanged."""

    name = "local"

    def is_dir(self, path: str) -> bool:
        return _environment_query(Path(path), "is_dir")

    def is_file(self, path: str) -> bool:
        return _environment_query(Path(path), "is_file")

    def glob(self, root: str, pattern: str) -> List[str]:
        return _environment_query(Path(root), "glob", pattern)

    def realpath(self, path: str) -> str:
        return _environment_query(Path(path), "realpath")

    def read_text(self, path: str) -> Optional[str]:
        try:
            return _environment_query(Path(path), "read")
        except OSError:
            return None

    def text_layers(self, path: str):
        return _environment_query(Path(path), "text_layers")


def _remote_present(rc: int, reader_name: str, path: str) -> bool:
    """POSIX `test`: rc1 is absent; every other nonzero is an unreadable probe."""
    if rc == 0:
        return True
    if rc == 1:
        return False
    raise OSError(f"PDK probe in {reader_name}: rc={rc}: {path}")


def _remote_text(rc: int, out: str, reader_name: str,
                 path: str) -> Optional[str]:
    if rc == 0:
        return out
    if rc == 1:
        return None
    raise OSError(f"PDK read in {reader_name}: rc={rc}: {path}")


class ContainerReader:
    """A running container's filesystem, read with `docker exec`.

    Every answer is the container's own filesystem query; an unreadable probe
    raises OSError. The container name is the caller's --
    this module never discovers or starts one."""

    def __init__(self, container: str, runner=None) -> None:
        self.container = str(container)
        self.name = f"container:{self.container}"
        self._run = runner or self._docker

    @staticmethod
    def _docker(container: str, argv: List[str]) -> Tuple[int, str]:
        import subprocess
        probe = argv[0] == "test" or argv[:3] == ["python3", "-c", _REALPATH_SCRIPT]
        try:
            cp = subprocess.run(["docker", "exec", *_vtmp.container_env(), container] + argv,
                                capture_output=True, text=True, timeout=120 if probe else None)
        except (OSError, subprocess.SubprocessError):
            return 127, ""
        return cp.returncode, cp.stdout

    def is_dir(self, path: str) -> bool:
        rc, _ = self._run(self.container, ["test", "-d", path])
        return _remote_present(rc, self.name, path)

    def is_file(self, path: str) -> bool:
        rc, _ = self._run(self.container, ["test", "-f", path])
        return _remote_present(rc, self.name, path)

    def glob(self, root: str, pattern: str) -> List[str]:
        rc, out = self._run(self.container, _remote_glob_argv(root, pattern))
        if rc != 0:
            raise OSError(f"PDK glob in {self.name}: rc={rc}")
        try:
            found = json.loads(out)
            if not isinstance(found, list) or any(not isinstance(p, str)
                                                   for p in found):
                raise ValueError("expected a path list")
            return found
        except ValueError as exc:
            raise OSError(f"PDK glob in {self.name}: invalid response") from exc

    def realpath(self, path: str) -> str:
        rc, out = self._run(self.container,
                            ["python3", "-c", _REALPATH_SCRIPT, path])
        if rc != 0 or not out.strip():
            raise OSError(f"PDK realpath in {self.name}: rc={rc}")
        return out.strip()

    def read_text(self, path: str) -> Optional[str]:
        rc, out = self._run(self.container, ["cat", path])
        return _remote_text(rc, out, self.name, path)

    def text_layers(self, path: str):
        rc, out = self._run(self.container, ["python3", "-c", _GDS_TEXT_LAYERS_SCRIPT, path])
        return _text_layers_result(rc, out, path)


class ImageReader:
    """A named IMAGE's filesystem, read with a fresh `docker run --rm`.

    WHY AN IMAGE AND NOT A CONTAINER. `ContainerReader` needs the run's
    container to still be up, and after a run finishes it is not. A host-side
    gate re-run by the completion audit therefore has no container to ask --
    but the run wrote down WHICH IMAGE its tools read (`container_image.json`
    carries the digest and `image_match`), and an image digest is a durable
    identity in a way a container name is not. Reading that image answers "what
    does the PDK this run used contain" for exactly the bytes the run used.

    One `docker run` per distinct question, memoised, because a read-only image
    cannot change under us inside a single gate. Nothing is started in the
    background and nothing has to be torn down: `--rm` and no `-d` mean each
    answer's container is gone before the answer is returned.

    An unreachable image raises OSError -- the caller must be able to tell
    "the PDK does not ship this" from "nothing was read".
    """

    def __init__(self, image: str, runner=None) -> None:
        self.image = str(image)
        self.name = f"image:{self.image}"
        self._run = runner or self._docker
        self._seen: Dict[Tuple[str, str, str], Tuple[int, str]] = {}

    @staticmethod
    def _docker(image: str, argv: List[str]) -> Tuple[int, str]:
        import subprocess
        # The memory ceiling every container-creating argv in programs/ carries
        # (`test_container_memory_ceiling`).
        import _docker_memory as _dmem
        probe = argv[0] == "test" or argv[:3] == ["python3", "-c", _REALPATH_SCRIPT]
        try:
            cp = subprocess.run(
                ["docker", "run", *_vtmp.docker_mounts(), *_dmem.docker_memory_flags(),
                 "--rm", "--init", "--entrypoint", "/bin/sh",
                 image, "-c", " ".join(shlex.quote(a) for a in argv)],
                capture_output=True, text=True, timeout=180 if probe else None)
        except (OSError, subprocess.SubprocessError):
            return 127, ""
        return cp.returncode, cp.stdout

    def _ask(self, op: str, *argv: str) -> Tuple[int, str]:
        key = (op, argv[-1] if argv else "", " ".join(argv))
        if key not in self._seen:
            self._seen[key] = self._run(self.image, list(argv))
        return self._seen[key]

    def is_dir(self, path: str) -> bool:
        rc, _ = self._ask("is_dir", "test", "-d", path)
        return _remote_present(rc, self.name, path)

    def is_file(self, path: str) -> bool:
        rc, _ = self._ask("is_file", "test", "-f", path)
        return _remote_present(rc, self.name, path)

    def glob(self, root: str, pattern: str) -> List[str]:
        rc, out = self._ask("glob", *_remote_glob_argv(root, pattern))
        if rc != 0:
            raise OSError(f"PDK glob in {self.name}: rc={rc}")
        try:
            found = json.loads(out)
            if not isinstance(found, list) or any(not isinstance(p, str)
                                                   for p in found):
                raise ValueError("expected a path list")
            return found
        except ValueError as exc:
            raise OSError(f"PDK glob in {self.name}: invalid response") from exc

    def realpath(self, path: str) -> str:
        rc, out = self._ask("realpath", "python3", "-c", _REALPATH_SCRIPT, path)
        if rc != 0 or not out.strip():
            raise OSError(f"PDK realpath in {self.name}: rc={rc}")
        return out.strip()

    def read_text(self, path: str) -> Optional[str]:
        rc, out = self._ask("read", "cat", path)
        return _remote_text(rc, out, self.name, path)

    def text_layers(self, path: str):
        rc, out = self._ask("text_layers", "python3", "-c", _GDS_TEXT_LAYERS_SCRIPT, path)
        return _text_layers_result(rc, out, path)


#: The run's OWN receipt of where its tools ran: the container it used, the image
#: digest behind it, and whether that image matched the run's pin.
CONTAINER_IMAGE_REL = "reports/container_image.json"


def reader_the_run_recorded(project: Path, environ=None
                            ) -> Tuple[Any, str]:
    """The PDK reader for a gate invoked with NO PDK argument, and why.

    W5. `_environment_query` asks a
    container only when the ENVIRONMENT names one. The flow's own clause for
    this step is `pad_ring_check . --json reports/phase3/padring.json`, and
    when the completion audit re-runs it nothing names a container -- so the
    recorded IO inventory was judged against the HOST filesystem, where a
    PDK root that resolves inside the run's image does not exist. MEASURED on
    the spm run the W5 report cites: 15 recorded IO LEF views, all 15 absent
    from the host, all 15 present in the image the run itself recorded, and
    `PADRING_MASTERS_UNCORROBORATED` stood over a ring the run had built and
    routed. Absent from this host is not absent from the PDK.

    The run's container is GONE by audit time -- it is removed when the run
    ends -- so the durable identity is the image digest the run wrote down,
    with `image_match` true against its own pin. That is read here, and only
    that: a different image, or a default-named container someone else is
    running, is a different PDK and would be borrowing an answer.

    Returns (reader, why). `reader` is None for "keep the environment's own
    behaviour", which is every case where the environment named a container,
    docker cannot be reached at all, or the run recorded no usable receipt.
    """
    import _container_exec as cex
    env = os.environ if environ is None else environ
    if env.get("EDA_CONTAINER") or env.get("VIBEIC_EDA_CONTAINER"):
        return None, "the environment names a container; it is asked, as before"
    if cex.no_container_route():
        return None, "no docker client here, so there is nothing else to ask"
    rec = project / CONTAINER_IMAGE_REL
    if not rec.is_file():
        return None, f"{CONTAINER_IMAGE_REL} is absent"
    try:
        doc = json.loads(rec.read_text(errors="replace"))
    except (OSError, ValueError) as exc:
        return None, f"{CONTAINER_IMAGE_REL} is not readable JSON: {exc}"
    if not isinstance(doc, dict):
        return None, f"{CONTAINER_IMAGE_REL} is not a JSON object"
    if doc.get("image_match") is not True:
        return None, (f"{CONTAINER_IMAGE_REL} records image_match="
                      f"{doc.get('image_match')!r}, so it does not say the run "
                      f"read the image it pinned")
    image = doc.get("require_image") or doc.get("image_ref")
    # `_eda_pin` OWNS what an image digest looks like and exports the pattern.
    # Spelling the form here would be a second definition of image identity in
    # a gate that has no business holding one -- and the NDA literal sweep over
    # these programs refuses the spelling besides, correctly.
    import _eda_pin as pin
    ref, _, digest = str(image or "").rpartition("@")
    if not isinstance(image, str) or not ref or not pin.DIGEST_RE.match(digest):
        return None, (f"{CONTAINER_IMAGE_REL} names no image digest; a tag is "
                      f"not an identity")
    return (ImageReader(image),
            f"the image {CONTAINER_IMAGE_REL} records this run read: {image}")


def container_reader(container: Optional[str]):
    """`ContainerReader` for a named container, or the local one for None."""
    return ContainerReader(container) if container else LocalReader()


def _query(path: Path, operation: str, pattern: str = "", environ=None, reader=None):
    """Preserve explicit reader injection and environment-selected authority."""
    if reader is None:
        return _environment_query(path, operation, pattern, environ)
    if operation == "glob":
        return reader.glob(str(path), pattern)
    if operation == "read":
        value = reader.read_text(str(path))
        if value is None:
            raise OSError(f"unreadable PDK authority: {path}")
        return value
    return getattr(reader, operation)(str(path))


def _registry(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    import json
    p = path or (_HERE / "pdk_registry.json")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = doc.get("pdks")
    return entries if isinstance(entries, list) else []


def resolve_volume(pdk: Optional[str],
                   registry_path: Optional[Path] = None,
                   environ: Optional[Dict[str, str]] = None, reader=None
                   ) -> Tuple[Optional[Path], str, List[str]]:
    """(volume, how it was found, every candidate tried).

    `volume` is a directory that EXISTS. An unresolvable name is not an error
    and not a default — it is None, and `tried` says where we looked.
    """
    tried: List[str] = []
    if not pdk or not str(pdk).strip():
        return None, "no PDK was named", tried
    name = str(pdk).strip()
    entries = _registry(registry_path)

    def _use(cp: Any, how: str) -> Optional[Path]:
        if not isinstance(cp, str) or not cp:
            return None
        tried.append(cp)
        p = Path(cp)
        try:
            return p if _query(p, "is_dir", environ=environ, reader=reader) else None
        except OSError as exc:
            tried.append(str(exc))
            return None

    for e in entries:
        if e.get("name") == name:
            got = _use(e.get("container_path"), "registry name")
            if got is not None:
                return got, f"pdk_registry.json name={name!r}", tried
    for e in entries:
        cp = e.get("container_path")
        if isinstance(cp, str) and cp and os.path.basename(cp.rstrip("/")) == name:
            got = _use(cp, "registry basename")
            if got is not None:
                return got, f"pdk_registry.json basename={name!r}", tried
    prefixed = [e for e in entries
                if isinstance(e.get("name"), str)
                and e["name"].startswith(name) and e["name"] != name]
    if len(prefixed) == 1:
        got = _use(prefixed[0].get("container_path"), "registry prefix")
        if got is not None:
            return (got,
                    f"pdk_registry.json name={prefixed[0]['name']!r} is the "
                    f"only entry beginning {name!r}", tried)
    elif len(prefixed) > 1:
        names = ", ".join(sorted(str(e["name"]) for e in prefixed))
        return None, (f"{len(prefixed)} registry entries begin {name!r} "
                      f"({names}); which process was meant is not derivable"), tried
    env = environ if environ is not None else os.environ
    root = env.get("PDK_ROOT")
    if root:
        cand = Path(root) / name
        tried.append(str(cand))
        try:
            if _query(cand, "is_dir", environ=environ, reader=reader):
                return cand, "$PDK_ROOT/<name>", tried
        except OSError as exc:
            tried.append(str(exc))
    return None, f"no volume for {name!r} in the registry or under $PDK_ROOT", tried


def parse_layer_table(text: str) -> Set[LayerKey]:
    """Every (layer, datatype) a KLayout layer-properties document defines."""
    pairs: Set[LayerKey] = set()
    for src in _SOURCE_RE.findall(text):
        head = src.split("@")[0].strip()
        m = _PAIR_RE.search(head)
        if m:
            pairs.add((int(m.group(1)), int(m.group(2))))
    return pairs


def layer_table(volume: Optional[Path], reader=None, *, include_technology: bool = False
                ) -> Tuple[Optional[Set[LayerKey]], Optional[str], List[str]]:
    """Read layer properties, optionally unioning the technology's declarations.

    The default preserves a single layer-properties filename for consumers that
    open that file. Precheck requests the full technology-purpose inventory.

    None means NOT DETERMINED, never "the empty set": a technology whose table
    could not be read has not declared every layer forbidden.
    """
    tried: List[str] = []
    if volume is None:
        return None, None, tried
    allowed, sources = set(), []
    formats = [(pattern, 'lyp') for pattern in _LYP_GLOBS]
    if include_technology:
        formats += [(pattern, 'map') for pattern in _MAP_GLOBS]
        formats += [(pattern, 'magic') for pattern in _MAGIC_GLOBS]
    for glob, kind in formats:
        tried.append(str(volume / glob))
        try:
            candidates = _query(volume, "glob", glob, reader=reader)
        except OSError as exc:
            tried.append(str(exc))
            continue
        for name in candidates:
            cand = Path(name)
            tried.append(str(cand))
            try:
                text = _query(cand, "read", reader=reader)
            except OSError as exc:
                tried.append(str(exc))
                continue
            if kind == 'lyp':
                pairs = parse_layer_table(text)
            elif kind == 'magic':
                pairs = {(int(layer), int(purpose)) for layer, purpose in re.findall(
                    r'^\s*calma\s+(?:\S+\s+)?(\d+)\s+(\d+)\s*(?:#.*)?$', text, re.M)}
            else:
                pairs = {(int(layer), int(purpose)) for layer, purpose in re.findall(
                    r'^\s*\S+\s+\S+\s+(\d+)\s+(\d+)\s*(?:#.*)?$', text, re.M)}
            if pairs:
                if not include_technology:
                    return pairs, str(cand), tried
                allowed.update(pairs)
                sources.append(str(cand))
    return (allowed or None), ('; '.join(sources) or None), tried


def library_text_layers(volume: Optional[Path], wanted: Set[LayerKey], reader=None,
                        *, exclude_layout: Optional[Path] = None):
    """TEXT purposes in the selected installed PDK's reference-library GDS.

    A library's drawing pairs grant no label permission. Project GDS and
    design-supplied EXTRA_GDS files are not installation authority. Call only
    for unmapped text purposes and stop when their inventory is complete.
    """
    pairs, sources, problems = set(), [], []
    if volume is None or not wanted:
        return pairs, sources, ''
    try:
        libraries = _query(volume, 'glob', 'libs.ref/*', reader=reader)
    except OSError as exc:
        return pairs, sources, str(exc)
    for library in libraries:
        try:
            candidates = _query(Path(library), 'glob', 'gds/*.gds', reader=reader)
        except OSError as exc:
            problems.append(str(exc))
            continue
        for path in candidates:
            try:
                if exclude_layout is not None and Path(_query(
                        Path(path), 'realpath', reader=reader)) == exclude_layout.resolve():
                    continue
                inventory = _query(Path(path), 'text_layers', reader=reader)
                text_pairs = {tuple(pair) for pair in inventory['pairs']}
                matched = wanted & text_pairs
                if matched:
                    pairs.update(matched)
                    sources.append({'path': path, 'sha256': inventory['sha256'],
                                    'text_pairs': sorted(f'{l}/{d}' for l, d in text_pairs)})
            except (OSError, ValueError, TypeError, KeyError) as exc:
                problems.append(f'{path}: {exc}')
            if wanted <= pairs:
                return pairs, sources, '; '.join(problems)
    return pairs, sources, '; '.join(problems)


def seal_ring_facility(volume: Optional[Path], reader=None
                       ) -> Tuple[Optional[bool], Optional[str], List[str]]:
    """(does this technology ship a seal-ring generator, unique path, tried).

    None means the question could not be reached at all — no volume or an
    unreadable authority. False means neither known provider family was found.
    True means the technology has a provider; it does not prove that its
    invocation is supported. Multiple providers return True with no selected
    path: ambiguity must not become technology absence.
    """
    from die_finishing_gen import _PDK_SCRIPT_REL as REL
    tried: List[str] = []
    if volume is None:
        return None, None, tried
    cand = volume / REL
    tried.append(str(cand))
    try:
        if _query(cand, "is_file", reader=reader):
            return True, str(cand), tried
    except OSError as exc:
        tried.append(str(exc))
        return None, None, tried
    # Some PDK volumes ship a Magic generator with a positional CLI instead of
    # KLayout's sealring.py. Inspect all Python basenames so both sealring and
    # seal_ring are recognized; multiple matches cannot select an invocation.
    magic_pattern = "libs.tech/magic/seal_ring_generator/*.py"
    tried.append(str(volume / magic_pattern))
    try:
        candidates = []
        for name in _query(volume, "glob", magic_pattern, reader=reader):
            tried.append(str(name))
            if ("sealring" in Path(name).stem.lower().replace("_", "")
                    and _query(Path(name), "is_file", reader=reader)):
                candidates.append(str(name))
    except OSError as exc:
        tried.append(str(exc))
        return None, None, tried
    if candidates:
        candidates.sort()
        return True, candidates[0] if len(candidates) == 1 else None, tried
    return False, None, tried


def seal_ring_invocation_supported(volume: Optional[Path], provider: Optional[str],
                                   reader=None
                                   ) -> Optional[bool]:
    """Whether this flow recognizes the selected provider's actual interface.

    Provider presence, readable source, and supported invocation are separate
    questions. Use the producer's own classifier on the selected PDK reader;
    a Magic symlink under the conventional KLayout name must be classified by
    its resolved family and script bytes, not by its spelling.
    """
    if volume is None or provider is None:
        return None
    from die_finishing_gen import detect_form_source
    try:
        resolved = _query(Path(provider), "realpath", reader=reader)
        source = _query(Path(provider), "read", reader=reader)
    except OSError:
        return None
    form, _ = detect_form_source(str(resolved),
                                 "\n".join(source.splitlines()[:200]))
    return form in ("pya-cli", "klayout-rd", "magic-positional")


#: THE FLOW'S OWN MARKER LAYERS, derived from the writer, never typed here.
#:
#: `def_gds_port_power_restore` puts port-label text and power-rail markers into
#: the streamed GDS so `klayout_pdk_lvs` can name the power nets geometrically.
#: They are OURS: no PDK layer table defines them, and MEASURED on spm x
#: gf180mcuD they are exactly the three pairs that rung reported as unmapped —
#: 100/0, 901/0 and 902/0 out of 32 in use.
#:
#: THE DATATYPE IS DATA, THE LAYER IS THE CONTRACT. That module's own comment:
#: "text GDS layer TEXT_LAYER[0] (100), datatype = the pin's 1-based metal index
#: (MET1->dt1, MET2->dt2, …) … datatype 0 = catch-all for a pin with no resolved
#: metal layer". So the label datatype depends on how many metals THIS design
#: routed on, and only the LAYER number can be declared ahead of a run. Matching
#: layer 100 at any datatype is therefore the derivation, not a widening — and
#: it is why this returns a layer number beside the exact pairs instead of
#: pretending to enumerate a family it cannot know.
#:
#: IMPORTED, NEVER RE-SPELLED. A typed copy of `(901, 0)` here would be a second
#: declaration of the same fact, free to drift from the writer the day someone
#: moves it — which is the whole shape `_declared_die` exists to remove one
#: layer down.
def flow_marker_layers() -> Tuple[Set[LayerKey], Optional[int], str, List[str]]:
    """(exact pairs, the label LAYER number, provenance, what was tried).

    `(set(), None, why, tried)` when the writer cannot be imported — and that is
    NOT_DETERMINED for the caller, never "the flow declares nothing", which
    would report our own markers as unknown layers.
    """
    tried = ["def_gds_port_power_restore.RAIL_MARKER",
             "def_gds_port_power_restore.TEXT_LAYER"]
    try:
        import def_gds_port_power_restore as _w
    except Exception as exc:                                  # noqa: BLE001
        return set(), None, (f"the flow's marker writer could not be imported "
                             f"({exc})"), tried
    exact: Set[LayerKey] = set()
    rails = getattr(_w, "RAIL_MARKER", None)
    if isinstance(rails, dict):
        for v in rails.values():
            if (isinstance(v, (tuple, list)) and len(v) == 2
                    and all(isinstance(n, int) for n in v)):
                exact.add((int(v[0]), int(v[1])))
    base = None
    tl = getattr(_w, "TEXT_LAYER", None)
    if (isinstance(tl, (tuple, list)) and len(tl) == 2
            and isinstance(tl[0], int)):
        base = int(tl[0])
    if not exact and base is None:
        return set(), None, ("def_gds_port_power_restore declares neither "
                             "RAIL_MARKER nor TEXT_LAYER in a shape this can "
                             "read"), tried
    return exact, base, ("derived from def_gds_port_power_restore's own "
                         "RAIL_MARKER and TEXT_LAYER"), tried


def is_flow_marker(layer: int, datatype: int,
                   exact: Set[LayerKey], base: Optional[int]) -> bool:
    """True iff THIS flow declares it writes on that layer/datatype."""
    return (layer, datatype) in exact or (base is not None and layer == base)
