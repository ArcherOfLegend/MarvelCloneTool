from __future__ import annotations

import os
import re
import shutil
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import sound_bank
from .arc import Arc, read_arc, read_arc_paths, write_arc
from .rename import (
    Refusal, _field_end, _slack, component_pattern,
    rename_components, replace,
)

CHR_ARCHIVE = Path("nativePCx64/chr/archive")
SOUND_ARCHIVE_CANDIDATES = [
    Path("nativePCx64/sound/se/chr/archive"),
    Path("sound/se/chr/archive"),
]


SOUND_EVENT_CANDIDATES = [
    Path("nativePCx64/sound/event"),
    Path("sound/event"),
]


def sound_event_dir(game_dir: Path) -> Path:
    for candidate in SOUND_EVENT_CANDIDATES:
        if (Path(game_dir) / candidate).is_dir():
            return candidate
    return SOUND_EVENT_CANDIDATES[0]


def sound_archive_dir(game_dir: Path) -> Path:
    for candidate in SOUND_ARCHIVE_CANDIDATES:
        if (Path(game_dir) / candidate).is_dir():
            return candidate
    for hit in Path(game_dir).rglob("se/chr/archive"):
        if hit.is_dir():
            return hit.relative_to(game_dir)
    return SOUND_ARCHIVE_CANDIDATES[0]


PASSES = {
    "cmn": "\\{name}",
    "param": "\\{name}",
    "costume": "\\{name}",
    "sound": None,      # handled by SOUND_PASSES, see clone_sound
}

SOUND_PASSES = [
    ("\\{base}\\", "\\{new}\\"),                                # sound\se\chr\IronMan\...
    ("sound\\event\\{base_sid}\\", "sound\\event\\{new_sid}\\"),  # sound\event\iro\...
    ("{base_sid}_", "{new_sid}_"),                              # iro_vo_en, iro_001e, iro_en
]

ROSTER = [
    ("0001", "Ryu"),
    ("0002", "Chun-Li"),
    ("0003", "Gouki (Akuma)"),
    ("0004", "Chris"),
    ("0005", "Wesker"),
    ("0006", "Viewtiful Joe"),
    ("0007", "Dante"),
    ("0008", "Trish"),
    ("0009", "Frank West"),
    ("0010", "Spencer"),
    ("0011", "Sir Arthur"),
    ("0012", "Amaterasu"),
    ("0013", "Zero"),
    ("0014", "Tron Bonne"),
    ("0015", "Morrigan"),
    ("0016", "Lei-Lei (Hsien-Ko)"),
    ("0017", "Felicia"),
    ("0018", "Crimson Viper"),
    ("0019", "Haggar"),
    ("0020", "Jill"),
    ("0021", "Strider Hiryu"),
    ("0022", "Vergil"),
    ("0023", "Naruhodo (Phoenix Wright)"),
    ("0024", "Red Arremer (Firebrand)"),
    ("0025", "Nemesis"),
    ("0026", "Spider Man"),
    ("0027", "Captain America"),
    ("0028", "Wolverine"),
    ("0029", "Magneto"),
    ("0030", "Hulk"),
    ("0031", "She Hulk"),
    ("0032", "Taskmaster"),
    ("0033", "Iron Man"),
    ("0034", "Thor"),
    ("0035", "Doctor Doom"),
    ("0036", "Phoenix"),
    ("0037", "Shuma Gorath"),
    ("0038", "Modok"),
    ("0039", "Dormammu"),
    ("0040", "Deadpool"),
    ("0041", "Storm"),
    ("0042", "Super Skrull"),
    ("0043", "Sentinel"),
    ("0044", "X-23"),
    ("0045", "Nova"),
    ("0046", "Rocket Raccoon"),
    ("0047", "Ghost Rider"),
    ("0048", "Iron Fist"),
    ("0049", "Dr Strange"),
    ("0050", "Hawkeye"),
    ("0051", "Galactus"),
]

CHILDREN = [
    ("0052", "ZeroSh"),
    ("0053", "MorriganSh"),
    ("0054", "FeliciaF"),
    ("0055", "FeliciaC"),
    ("0056", "Zombie"),
    ("0057", "Mayoi"),
    ("0058", "RedArremerSh"),
    ("0059", "DrStrangeSh"),
]

CLONE_SLOT_BASE = 59

BGM_STREAM_BASE = 109

BGM_EVENT_BASE = 138


def bgm_stream_plan(hints) -> list[tuple[int, str]]:
    if isinstance(hints, (str, Path)):
        hints = [hints]
    playable = [c for c in character_list(find_characters_ini(*hints)) if c[3]]
    return [(BGM_STREAM_BASE + position, cid)
            for position, (_index, cid, _base, _sid) in enumerate(playable, start=1)]


def bgm_stream_owners(hints, stream_count: int) -> dict[int, str]:
    return {slot: cid for slot, cid in bgm_stream_plan(hints) if slot < stream_count}


def bgm_stream_index(hints, character: str) -> int:
    for slot, cid in bgm_stream_plan(hints):
        if cid == character:
            return slot
    return -1


def bgm_event_index(hints, character: str) -> int:
    for slot, cid in bgm_stream_plan(hints):
        if cid == character:
            return BGM_EVENT_BASE + (slot - BGM_STREAM_BASE)
    return -1


def assist_slot_names(hints, slot_count: int) -> dict[int, str]:
    if isinstance(hints, (str, Path)):
        hints = [hints]
    names = {int(cid): label for cid, label in ROSTER}
    names.update({int(cid): label for cid, label in CHILDREN})
    for index, cid, _base, _sid in character_list(find_characters_ini(*hints)):
        names[CLONE_SLOT_BASE + index] = cid
    return {k: v for k, v in names.items() if k < slot_count}


SOUND_ID_LENGTH = 3

SOUND_ID_PATTERN = re.compile(r"[\\/]([a-z0-9]{2,5})_vo_", re.IGNORECASE)

NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9]*\Z")
SOUND_ID_CHARS = re.compile(r"[A-Za-z0-9]+\Z")

INI_BLOCK_FILE = "characters.ini.append.txt"


@dataclass
class CloneSpec:
    game_dir: Path
    out_dir: Path
    char_id: str                  
    base_name: str                
    new_name: str                 
    costumes: list[str] = field(default_factory=list)
    sound_lang: str = "01"
    sound_id: str = ""
    base_sound_id: str = ""
    new_sound_id: str = ""
    num_colors: int = 0           
    include_sound: bool = True
    include_ui: bool = True
    fan_out_ui: bool = False        
    ui_255: bool = False            
    underscore_names: bool = True   
    base_character: str = ""        

    def __post_init__(self):
        self.game_dir = Path(self.game_dir)
        self.out_dir = Path(self.out_dir)
        if not self.num_colors:
            self.num_colors = len(self.costumes)


@dataclass
class ArcResult:
    label: str
    source: Path
    dest: Path
    entries: int
    content_hits: int
    path_renames: int
    refused: list[Refusal] = field(default_factory=list)
    pending: Path | None = None   # written beside dest, waiting for run() to commit it


@dataclass
class CloneReport:
    arcs: list[ArcResult] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    ini_block: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(a.refused for a in self.arcs)

    @property
    def total_refusals(self) -> int:
        return sum(len(a.refused) for a in self.arcs)


@dataclass
class NameBounds:
    minimum: int
    maximum: int
    reason: str     # what sets the maximum


def find_sources(game_dir: Path, char_id: str, sound_lang: str = "01") -> dict[str, Path]:
    game_dir = Path(game_dir)
    found: dict[str, Path] = {}

    chr_dir = game_dir / CHR_ARCHIVE
    if chr_dir.is_dir():
        for f in sorted(chr_dir.glob(f"{char_id}_*.arc")):
            found[f.stem.split("_", 1)[1]] = f

    sound_dir = game_dir / sound_archive_dir(game_dir)
    names = [f"{char_id}_{sound_lang}.arc"]
    if not char_id.isdigit():
        names.append(f"{char_id}.arc")
    for name in names:
        if (sound_dir / name).is_file():
            found["sound"] = sound_dir / name
            break

    return found


ENDING_DIR = Path("nativePCx64/ui/ending")


def find_ending_arc(game_dir: Path, char_id: str, base_name: str = "") -> Path | None:
    game_dir = Path(game_dir)
    names = []
    if char_id.isdigit():
        names.append(f"ending_{int(char_id):02d}.arc")
    if base_name:
        names.append(f"ending_{base_name}.arc")

    for name in names:
        if (game_dir / ENDING_DIR / name).is_file():
            return game_dir / ENDING_DIR / name
    native = game_dir / "nativePCx64"
    if native.is_dir():
        for name in names:
            for candidate in native.rglob(name):
                return candidate
    return None


def codename_from_paths(paths: list[str]) -> str | None:
    counts: dict[str, int] = {}
    for path in paths:
        parts = re.split(r"[\\/]", path)
        for i, p in enumerate(parts[:-1]):
            if p.lower() == "chr" and i + 1 < len(parts) - 1:
                counts[parts[i + 1]] = counts.get(parts[i + 1], 0) + 1
    if not counts:
        return None
    return max(counts, key=counts.get)


def detect_base_name(arc: Arc) -> str | None:
    return codename_from_paths([e.path for e in arc.entries])


def vanilla_codenames(game_dir: Path) -> set[str]:
    names = {label for _cid, label in CHILDREN}
    chr_dir = Path(game_dir) / CHR_ARCHIVE
    if not chr_dir.is_dir():
        return names
    for f in chr_dir.glob("[0-9][0-9][0-9][0-9]_cmn.arc"):
        try:
            name = codename_from_paths(read_arc_paths(f))
        except (ValueError, OSError, struct.error):
            continue
        if name:
            names.add(name)
    return names


def children_of(base_name: str) -> list[str]:
    return [label for _cid, label in CHILDREN
            if label != base_name and label.startswith(base_name)]


def kind_for_suffix(suffix: str) -> str:
    if suffix in ("cmn", "param", "sound"):
        return suffix
    if suffix == "ending":
        return "cmn"
    return "costume"


def rename_sound_payload(data: bytes, pairs: list[tuple[str, str]]):
    rebuilt = sound_bank.rename(data, pairs)
    if rebuilt is not None:
        return rebuilt[0], rebuilt[1], []

    rebuilt = sound_bank.srqr_rename(data, pairs)
    if rebuilt is not None:
        return rebuilt[0], rebuilt[1], []

    hits, refused = 0, []
    for old, new in pairs:
        if old == new:
            continue
        res = replace(data, old, new)
        data = res.data
        hits += res.count
        refused.extend(res.refused)
    return data, hits, refused


def is_sound_entry(entry) -> bool:
    return re.split(r"[\\/]", entry.path)[0].lower() == "sound"


def arc_dest(spec: CloneSpec, suffix: str) -> Path:
    if suffix == "ending":
        return spec.out_dir / ENDING_DIR / f"ending_{spec.new_name}.arc"
    if suffix == "sound":
        return spec.out_dir / sound_archive_dir(spec.game_dir) / f"{spec.new_name}.arc"
    return spec.out_dir / CHR_ARCHIVE / f"{spec.new_name}_{suffix}.arc"


def _write(arc: Arc, dest: Path, final: bool) -> Path | None:
    if final:
        write_arc(arc, dest)
        return None
    part = dest.with_name(dest.name + ".part")
    write_arc(arc, part)
    return part


def _log_refusals(src: Path, refused: list[Refusal], log) -> None:
    log(f"{src.name}: {len(refused)} references would not fit, not writing an output")
    for r in refused[:5]:
        log(f"   {r.reason}  {r.context}")
    if len(refused) > 5:
        log(f"   and {len(refused) - 5} more")


def clone_archive(spec: CloneSpec, suffix: str, src: Path, log=print,
                  write: bool = True) -> ArcResult:
    kind = kind_for_suffix(suffix)
    term = PASSES[kind]
    arc = read_arc(src)

    targets = list(arc.entries)

    content_hits = 0
    refused: list[Refusal] = []

    if term is not None:
        old_term = term.format(name=spec.base_name)
        new_term = term.format(name=spec.new_name)
        for e in targets:
            if is_sound_entry(e) and sound_bank.is_bank(e.data):
                # Rebuilt rather than patched, so the name may change length.
                e.data, hit, ref = rename_sound_payload(
                    e.data, [(f"\\{spec.base_name}\\", f"\\{spec.new_name}\\")])
                content_hits += hit
                for r in ref:
                    r.context = f"{e.filename}: {r.context}"
                refused.extend(ref)
                continue
            res = replace(e.data, old_term, new_term, whole_component=True,
                          underscores=spec.underscore_names)
            if res.count or res.refused:
                e.data = res.data
                content_hits += res.count
                for r in res.refused:
                    r.context = f"{e.filename}: {r.context}"
                refused.extend(res.refused)

    base_sid, new_sid = spec.base_sound_id, spec.new_sound_id
    if base_sid and new_sid and base_sid != new_sid:
        sid_passes = [(f"{base_sid}_se", f"{new_sid}_se")]
        for e in targets:
            if not is_sound_entry(e):
                continue
            e.data, hit, ref = rename_sound_payload(e.data, sid_passes)
            content_hits += hit
            for r in ref:
                r.context = f"{e.filename}: {r.context}"
            refused.extend(ref)

    path_renames = 0
    cap = arc.path_len - 1
    for e in targets:
        if is_sound_entry(e) and base_sid and new_sid and base_sid != new_sid:
            renamed = rename_components(e.path, spec.base_name, spec.new_name,
                                        underscores=spec.underscore_names)
            renamed = renamed.replace(f"{base_sid}_se", f"{new_sid}_se")
        elif re.split(r"[\\/]", e.path)[0].lower() == "ui":
            renamed = rename_components(e.path, spec.base_name, spec.new_name,
                                        underscores=spec.underscore_names)
            parts = re.split(r"([\\/])", renamed)
            parts[-1] = rename_ui_leaf(parts[-1], spec.base_name, spec.new_name)
            renamed = "".join(parts)
        else:
            renamed = rename_components(e.path, spec.base_name, spec.new_name,
                                        underscores=spec.underscore_names)
        if renamed == e.path:
            continue
        if len(renamed.encode("ascii", "replace")) > cap:
            refused.append(Refusal(
                -1, "path",
                f"internal path would be {len(renamed)} bytes, the header field holds {cap}",
                renamed,
            ))
            continue
        e.path = renamed
        path_renames += 1

    if refused:
        _log_refusals(src, refused, log)
        return ArcResult(
            label=suffix, source=src, dest=Path(), entries=len(arc.entries),
            content_hits=content_hits, path_renames=path_renames, refused=refused,
        )

    dest = arc_dest(spec, suffix)
    pending = _write(arc, dest, write)
    log(f"{src.name} -> {dest.name}  "
        f"{content_hits} in contents, {path_renames} paths")

    return ArcResult(
        label=suffix, source=src, dest=dest, entries=len(arc.entries),
        content_hits=content_hits, path_renames=path_renames, refused=refused,
        pending=pending,
    )


def detect_sound_id(arc: Arc) -> str | None:
    for e in arc.entries:
        m = SOUND_ID_PATTERN.search(e.path)
        if m:
            return m.group(1)
    return None


def clone_sound(spec: CloneSpec, src: Path, log=print, write: bool = True) -> ArcResult:
    arc = read_arc(src)
    base_sid = spec.base_sound_id or detect_sound_id(arc) or ""
    new_sid = spec.new_sound_id or base_sid

    if not base_sid and new_sid:
        raise ValueError(
            f"asked for sound ID {new_sid!r} but could not find the current one "
            f"in {src.name}")
    if not base_sid:
        base_sid = new_sid = ""

    terms = {
        "base": spec.base_name, "new": spec.new_name,
        "base_sid": base_sid, "new_sid": new_sid,
    }

    hits = 0
    refused: list[Refusal] = []
    pairs = [(o.format(**terms), n.format(**terms)) for o, n in SOUND_PASSES]
    pairs = [(o, n) for o, n in pairs if o != n]
    for e in arc.entries:
        e.data, hit, ref = rename_sound_payload(e.data, pairs)
        hits += hit
        for r in ref:
            r.context = f"{e.filename}: {r.context}"
        refused.extend(ref)

    path_renames = 0
    cap = arc.path_len - 1
    for e in arc.entries:
        renamed = e.path
        for old_t, new_t in SOUND_PASSES:
            renamed = renamed.replace(old_t.format(**terms), new_t.format(**terms))
        if renamed == e.path:
            continue
        if len(renamed.encode("ascii", "replace")) > cap:
            refused.append(Refusal(
                -1, "path",
                f"internal path would be {len(renamed)} bytes, the field holds {cap}",
                renamed))
            continue
        e.path = renamed
        path_renames += 1

    if refused:
        _log_refusals(src, refused, log)
        return ArcResult("sound", src, Path(), len(arc.entries), hits, path_renames, refused)

    dest = arc_dest(spec, "sound")
    pending = _write(arc, dest, write)
    log(f"{src.name} -> {dest.name}  sound ID {base_sid} to {new_sid}, "
        f"{hits} in contents, {path_renames} paths")
    return ArcResult("sound", src, dest, len(arc.entries), hits, path_renames,
                     pending=pending)


def wanted_suffixes(spec: CloneSpec) -> set[str]:
    wanted = set(spec.costumes) | {"cmn", "param"}
    if spec.include_sound:
        wanted.add("sound")
    return wanted


def bound_sources(spec: CloneSpec) -> dict[str, Path]:
    sources = find_sources(spec.game_dir, spec.char_id, spec.sound_lang)
    if spec.costumes:
        wanted = wanted_suffixes(spec)
        sources = {k: v for k, v in sources.items() if k in wanted}
    elif not spec.include_sound:
        sources.pop("sound", None)
    ending = find_ending_arc(spec.game_dir, spec.char_id, spec.base_name)
    if ending is not None:
        sources["ending"] = ending
    return sources


def name_bounds(spec: CloneSpec) -> NameBounds:
    base_len = len(spec.base_name)
    content_cap, path_cap = 10**6, 10**6
    pinned_in = ""
    pattern = component_pattern(spec.base_name, underscores=spec.underscore_names)

    for suffix, src in bound_sources(spec).items():
        arc = read_arc(src)
        cap = arc.path_len - 1
        for e in arc.entries:
            probe = spec.base_name + "\x01"
            if re.split(r"[\\/]", e.path)[0].lower() == "ui":
                renamed = rename_components(e.path, spec.base_name, probe,
                                            underscores=spec.underscore_names)
                parts = re.split(r"([\\/])", renamed)
                parts[-1] = rename_ui_leaf(parts[-1], spec.base_name, probe)
                renamed = "".join(parts)
            else:
                renamed = rename_components(e.path, spec.base_name, probe,
                                            underscores=spec.underscore_names)
            hits = renamed.count("\x01")
            if hits:
                fixed = len(e.path) - hits * base_len
                path_cap = min(path_cap, (cap - fixed) // hits)
            if (sound_bank.parse(e.data) is not None
                    or sound_bank.srqr_rename(e.data, []) is not None):
                # Rebuilt from scratch, so its strings impose no limit.
                continue

            per_string: dict[int, int] = {}
            for m in pattern.finditer(e.data):
                end = _field_end(e.data, m.end(), 1)
                per_string[end] = per_string.get(end, 0) + 1
            for end, count in per_string.items():
                room = _slack(e.data, end, 1)
                if room == 0:
                    content_cap = min(content_cap, base_len)
                    pinned_in = pinned_in or f"{src.name} {e.filename}"
                else:
                    content_cap = min(content_cap, base_len + room // count)

    maximum = min(content_cap, path_cap)
    if pinned_in:
        return NameBounds(base_len, base_len, f"a packed field in {pinned_in}")
    reason = "the archive path field" if path_cap <= content_cap else "string padding"
    return NameBounds(1, maximum, reason)


def max_name_length(spec: CloneSpec, log=print) -> tuple[int, str]:
    bounds = name_bounds(spec)
    log(f"longest workable name is {bounds.maximum} characters, bound by {bounds.reason}")
    return bounds.maximum, bounds.reason


def check_clone_name(spec: CloneSpec, ini_path: Path) -> None:
    name = spec.new_name
    if not NAME_PATTERN.match(name):
        raise ValueError(
            f"{name!r} can only use letters and digits, starting with a letter.")
    low = name.lower()
    if low == spec.base_name.lower():
        raise ValueError(f"{name!r} is the base character's own codename.")

    for cid, index in existing_character_ids(ini_path).items():
        if cid.lower() == low:
            raise ValueError(
                f"characters.ini already has CharacterID={cid} at "
                f"[Character{index}]. Pick a different name.")

    for codename in vanilla_codenames(spec.game_dir):
        if codename.lower() == low:
            raise ValueError(
                f"{name!r} is the codename of a base character ({codename}). "
                f"Its chr\\{codename}\\ paths would clash. Pick a different name.")

    chr_dir = spec.game_dir / CHR_ARCHIVE
    if chr_dir.is_dir():
        for f in chr_dir.glob("*.arc"):
            if f.name.lower().startswith(low + "_"):
                raise ValueError(
                    f"{f.name} is already in chr\\archive, so a {name} is installed "
                    f"without a characters.ini entry. Remove it or pick a different name.")


def check_sound_id(spec: CloneSpec, ini_path: Path) -> None:
    sid = spec.new_sound_id
    if not sid:
        return
    for _index, cid, _base, other in character_list(ini_path):
        if other.lower() == sid.lower():
            raise ValueError(
                f"SoundID {sid} already belongs to {cid}. Its event audio would "
                f"be overwritten. Pick a different one.")
    event_root = spec.game_dir / sound_event_dir(spec.game_dir)
    if event_root.is_dir():
        for folder in event_root.iterdir():
            if folder.is_dir() and folder.name.lower() == sid.lower():
                raise ValueError(
                    f"{folder} already exists, so SoundID {sid} is taken. "
                    f"Pick a different one.")


def resolve_base_character(spec: CloneSpec, ini_path: Path) -> str:
    if spec.base_character:
        return spec.base_character
    for _index, cid, base, _sid in character_list(ini_path):
        if cid.lower() == spec.char_id.lower() and base:
            return base
    return spec.base_name


def clone_sound_events(spec: CloneSpec, base_sid: str, new_sid: str, log=print
                       ) -> tuple[list[Path], list[str]]:
    written: list[Path] = []
    warnings: list[str] = []

    if base_sid == new_sid:
        return written, warnings

    event_root = sound_event_dir(spec.game_dir)
    src_dir = spec.game_dir / event_root / base_sid
    if not src_dir.is_dir():
        warnings.append(
            f"no event audio at {src_dir}."
        )
        return written, warnings

    for src in sorted(src_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(src_dir)
        leaf = src.name.replace(f"{base_sid}_", f"{new_sid}_")
        dest = spec.out_dir / event_root / new_sid / rel.parent / leaf
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        written.append(dest)

    log(f"event audio -> {len(written)} files copied from {base_sid} to {new_sid}")
    return written, warnings


UI_NAME_RE_TEMPLATE = r"(?:(?<=^)|(?<=_)){name}(?=_|\d|$)"


def rename_ui_leaf(leaf: str, base: str, new: str) -> str:
    return re.sub(UI_NAME_RE_TEMPLATE.format(name=re.escape(base)), new, leaf)

UI_OUTPUTS = [
    # (destination folder, leaf template, what {slot} takes)
    ("nativePCx64/ui/chs/chs_b1p/chs_as_n",
     "n_{name}{slot}_BM_HQ_NOMIP_typeB_other", "none"),
    ("nativePCx64/ui/chs/chs_b1p/chs_body",
     "b_{name}{slot}_BM_HQ_NOMIP", "select"),
    ("nativePCx64/ui/res/res_stgm/stgm_p",
     "p_{name}{slot}_BM_HQ_NOMIP_typeB", "costume"),
    ("nativePCx64/ui/res/res_stgm/stgm_p",
     "p_{name}{slot}_BM_HQ_NOMIP_typeB_other", "costume"),
]


def ui_sources(game_dir: Path) -> dict[str, tuple[Path | None, bytes]]:
    game_dir = Path(game_dir)
    found: dict[str, tuple[Path | None, bytes]] = {}

    ui_root = game_dir / "nativePCx64" / "ui"
    if ui_root.is_dir():
        for f in sorted(ui_root.rglob("*.tex")):
            found.setdefault(f.stem, (f, b""))

    arcs = sorted(ui_root.rglob("*.arc")) if ui_root.is_dir() else []
    if not arcs:
        # Only when the usual folder has nothing, and still not the whole
        # install, so a backup copy of a menu archive is never picked up.
        native = game_dir / "nativePCx64"
        search = native if native.is_dir() else game_dir
        for pattern in ("mnchs*.arc", "mngame*.arc", "mnmain*.arc"):
            arcs += [p for p in search.rglob(pattern) if p not in arcs]
    for arc_file in sorted(set(arcs)):
        try:
            arc = read_arc(arc_file)
        except (ValueError, OSError, struct.error):
            continue
        for e in arc.entries:
            leaf = re.split(r"[\\/]", e.path)[-1]
            found.setdefault(leaf, (None, e.data))
    return found


def copy_ui_elements(spec: CloneSpec, log=print) -> tuple[list[Path], list[str]]:
    written: list[Path] = []
    warnings: list[str] = []

    library = ui_sources(spec.game_dir)
    if not library:
        warnings.append("no ui textures found, so the select screen art needs doing by hand")
        return written, warnings

    for folder, template, kind in UI_OUTPUTS:
        if kind == "costume":
            pairs = [(slot, slot) for slot in spec.costumes]
        elif kind == "select":
            # The select screen texture is always 99 in the base game. Optional
            # extras write the same image under other numbers.
            pairs = [("99", "99")]
            if spec.fan_out_ui:
                pairs += [("99", slot) for slot in spec.costumes]
            if spec.ui_255:
                pairs.append(("99", "255"))
        else:
            pairs = [("", "")]

        for source_slot, dest_slot in pairs:
            source_leaf = template.format(name=spec.base_name, slot=source_slot)
            entry = library.get(source_leaf)
            if entry is None:
                warnings.append(f"{source_leaf}.tex not found")
                continue
            path, blob = entry
            data = path.read_bytes() if path is not None else blob

            dest_leaf = template.format(name=spec.new_name, slot=dest_slot)
            dest = spec.out_dir / folder / f"{dest_leaf}.tex"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            written.append(dest)

    log(f"{len(written)} UI textures written")
    for w in written:
        log(f"   {w.relative_to(spec.out_dir).as_posix()}")
    return written, warnings


def next_character_index(ini_path: Path) -> int:
    if not ini_path.is_file():
        return 1
    text = ini_path.read_text(errors="replace")
    used = [int(m) for m in re.findall(r"^\s*\[Character(\d+)\]", text, re.MULTILINE)]
    return max(used) + 1 if used else 1


def find_characters_ini(*hints: Path) -> Path:
    names = ("Characters.ini", "characters.ini")
    for hint in hints:
        if not hint:
            continue
        start = Path(hint)
        start = start if start.is_dir() else start.parent
        for folder in (start, *start.parents):
            for name in names:
                if (folder / name).is_file():
                    return folder / name
            for name in names:
                if (folder / "nativePCx64" / name).is_file():
                    return folder / "nativePCx64" / name
    first = Path(hints[0]) if hints and hints[0] else Path(".")
    return first / "Characters.ini"


def character_list(ini_path: Path) -> list[tuple[int, str, str, str]]:
    if not Path(ini_path).is_file():
        return []
    text = Path(ini_path).read_text(errors="replace")
    out = []
    for index, body in re.findall(
            r"\[Character(\d+)\](.*?)(?=^\s*\[|\Z)", text, re.S | re.M):
        fields = dict(re.findall(r"^\s*(\w+)\s*=\s*(.*?)\s*$", body, re.M))
        cid = fields.get("CharacterID", "")
        if cid:
            out.append((int(index), cid, fields.get("BaseCharacter", ""),
                        fields.get("SoundID", "")))
    return sorted(out)


def existing_character_ids(ini_path: Path) -> dict[str, int]:
    if not ini_path.is_file():
        return {}
    text = ini_path.read_text(errors="replace")
    found = {}
    for index, body in re.findall(
            r"\[Character(\d+)\](.*?)(?=^\s*\[|\Z)", text, re.S | re.M):
        m = re.search(r"^\s*CharacterID\s*=\s*(.*?)\s*$", body, re.M)
        if m and m.group(1):
            found[m.group(1)] = int(index)
    return found


def build_ini_block(spec: CloneSpec, index: int) -> str:
    return (
        f"[Character{index}]\n"
        f"CharacterID={spec.new_name}\n"
        f"BaseCharacter={spec.base_character or spec.base_name}\n"
        f"SoundID={spec.sound_id}\n"
        f"NumColors={spec.num_colors}\n"
        f"Child1=\n"
    )


def verify_output(report: CloneReport, log=print) -> list[str]:
    problems = []
    for result in report.arcs:
        if result.refused or not result.dest.is_file():
            continue
        name = result.dest.name
        if len(name.encode("ascii", "replace")) > 0x3F:
            problems.append(f"{name}: filename is {len(name)} bytes, the buffer holds 63")

    for path in report.files:
        if path.suffix.lower() == ".tex" and len(path.name) > 0x3F:
            problems.append(f"{path.name}: filename is {len(path.name)} bytes")

    for p in problems:
        log(f"OVERRUN  {p}")
    return problems


def _discard(results: list[ArcResult]) -> None:
    for result in results:
        if result.pending is not None:
            result.pending.unlink(missing_ok=True)
            result.pending = None
        if not result.refused:
            result.dest = Path()


def run(spec: CloneSpec, log=print) -> CloneReport:
    report = CloneReport()
    sources = find_sources(spec.game_dir, spec.char_id, spec.sound_lang)
    if not sources:
        raise FileNotFoundError(
            f"no archives for character {spec.char_id} under {spec.game_dir / CHR_ARCHIVE}"
        )
    ini_path = find_characters_ini(spec.game_dir)
    check_clone_name(spec, ini_path)

    if not spec.base_sound_id and "sound" in sources:
        spec.base_sound_id = detect_sound_id(read_arc(sources["sound"])) or ""

    if not spec.sound_id:
        spec.sound_id = spec.base_sound_id

    if spec.sound_id and len(spec.sound_id) != SOUND_ID_LENGTH:
        raise ValueError(
            f"SoundID {spec.sound_id!r} is {len(spec.sound_id)} characters. "
            f"It has to be exactly {SOUND_ID_LENGTH}."
        )
    if spec.sound_id and not SOUND_ID_CHARS.match(spec.sound_id):
        raise ValueError(f"SoundID {spec.sound_id!r} can only use letters and digits.")
    if spec.sound_id and spec.base_sound_id and spec.sound_id != spec.base_sound_id:
        spec.new_sound_id = spec.sound_id
        log(f"custom sound ID: {spec.base_sound_id} becomes {spec.sound_id}")
    elif spec.base_sound_id:
        log(f"sound ID {spec.base_sound_id}, shared with the base character")
    check_sound_id(spec, ini_path)
    bounds = name_bounds(spec)
    size = len(spec.new_name)
    if bounds.minimum == bounds.maximum and size != bounds.maximum:
        raise ValueError(
            f"{spec.new_name!r} is {size} characters. {spec.base_name} needs exactly "
            f"{bounds.maximum} ({bounds.reason}).")
    if size > bounds.maximum:
        raise ValueError(
            f"{spec.new_name!r} is {size} characters. "
            f"{spec.base_name} allows at most {bounds.maximum} ({bounds.reason}). "
            f"Pick a shorter name."
        )
    log(f"name limit for {spec.base_name} is {bounds.maximum} characters ({bounds.reason})")

    spec.base_character = resolve_base_character(spec, ini_path)
    wanted = wanted_suffixes(spec)
    try:
        for suffix, src in sources.items():
            if suffix not in wanted:
                continue
            if suffix == "sound":
                report.arcs.append(clone_sound(spec, src, log, write=False))
            else:
                report.arcs.append(clone_archive(spec, suffix, src, log, write=False))

        ending = find_ending_arc(spec.game_dir, spec.char_id, spec.base_name)
        if ending is not None:
            report.arcs.append(clone_archive(spec, "ending", ending, log, write=False))
        else:
            report.warnings.append(
                f"no ending archive found for {spec.char_id}, so the clone has no "
                f"arcade ending")
    except BaseException:
        _discard(report.arcs)
        raise

    if not report.ok:
        _discard(report.arcs)
        report.warnings.append("nothing was written, because some references did not fit")
        return report

    for result in report.arcs:
        os.replace(result.pending, result.dest)
        result.pending = None

    sound = next((a for a in report.arcs if a.label == "sound"), None)
    if sound is not None and spec.base_sound_id:
        new_sid = spec.new_sound_id or spec.base_sound_id
        files, warns = clone_sound_events(spec, spec.base_sound_id, new_sid, log)
        report.files.extend(files)
        report.warnings.extend(warns)

    missing = wanted - set(sources)
    for m in sorted(missing):
        if m == "sound":
            looked = spec.game_dir / sound_archive_dir(spec.game_dir)
            report.warnings.append(
                f"no voice bank at {looked}, so the clone has no sound of its own")
        else:
            report.warnings.append(f"{spec.char_id}_{m}.arc not found, skipped")

    kids = children_of(spec.base_name)
    if kids:
        report.warnings.append(
            f"{spec.base_name} has a child unit ({', '.join(kids)}). Child1 is left "
            f"empty and the child is not cloned, so set it by hand if the clone needs it.")

    if spec.include_ui:
        written, warns = copy_ui_elements(spec, log)
        report.files.extend(written)
        report.warnings.extend(warns)

    index = next_character_index(ini_path)
    report.ini_block = build_ini_block(spec, index)
    block_file = spec.out_dir / INI_BLOCK_FILE
    block_file.parent.mkdir(parents=True, exist_ok=True)
    block_file.write_text(report.ini_block)
    report.files.append(block_file)

    if not spec.sound_id:
        report.warnings.append("SoundID is empty.")

    overruns = verify_output(report, log)
    if overruns:
        report.warnings.append(
            f"{len(overruns)} strings overran their 0x40 buffer. This clone will "
            f"not load correctly. Use a shorter name.")

    return report


def staged_files(spec: CloneSpec, report: CloneReport) -> list[Path]:
    files = [a.dest for a in report.arcs if not a.refused and a.dest.is_file()]
    files += [f for f in report.files if f.name != INI_BLOCK_FILE]
    missing = [f for f in files if not f.is_file()]
    if missing:
        raise FileNotFoundError(
            f"{len(missing)} staged files are gone from the cloning folder, starting "
            f"with {missing[0]}. Create the clone again.")
    return files


def install(spec: CloneSpec, report: CloneReport, log=print) -> list[Path]:
    if not report.ok:
        raise ValueError("this clone was refused, so there is nothing to install")

    ini = find_characters_ini(spec.game_dir)
    if not ini.is_file():
        raise FileNotFoundError(
            f"Characters.ini not found in {spec.game_dir}, the folders above it or "
            f"nativePCx64. Nothing was installed.")
    for cid, index in existing_character_ids(ini).items():
        if cid.lower() == spec.new_name.lower():
            raise ValueError(
                f"characters.ini already has CharacterID={cid} at [Character{index}]. "
                f"Nothing was installed.")
    files = staged_files(spec, report)

    copied = []
    for src in files:
        rel = src.relative_to(spec.out_dir)
        dest = spec.game_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        copied.append(dest)
        log(f"installed {rel.as_posix()}")

    backup = ini.with_name(f"{ini.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak")
    shutil.copyfile(ini, backup)
    log(f"backed up {ini.name} to {backup.name}")

    report.ini_block = build_ini_block(spec, next_character_index(ini))
    with ini.open("a", encoding="utf-8") as fh:
        fh.write("\n" + report.ini_block)
    log("appended the characters.ini block")
    return copied
