from __future__ import annotations

import struct
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = b"ARC\x00"
SIZE_MASK = 0x1FFFFFFF
FLAG_MASK = 0xE0000000


def jamcrc(data: bytes) -> int:
    return (~zlib.crc32(data)) & 0xFFFFFFFF


RESOURCE_CLASSES = {
    # confirmed
    "rSoundSourceMSADPCM": "sngw",
    "rSoundBank": "sbkr",
    "rSoundRequest": "srqr",
    "rSoundStreamRequest": "stqr",
    # unconfirmed
    "rTexture": "tex",
    "rModel": "mod",
    "rMaterial": "mrl",
    "rMotionList": "lmt",
    "rEffectList": "efl",
    "rEffectAnim": "epv",
    "rShaderPackage": "spkg",
    "rScheduler": "sdl",
    "rChain": "chn",
    "rCollision": "sbc",
    "rCameraList": "lcm",
    "rSoundSequenceSe": "sqe",
    "rSoundCurveSet": "scs",
}


def _build_ext_table() -> dict[int, str]:
    table: dict[int, str] = {}
    for cls, ext in RESOURCE_CLASSES.items():
        h = jamcrc(cls.encode("ascii"))
        table[h] = ext
        table[h & 0x7FFFFFFF] = ext
    return table


EXT_BY_HASH = _build_ext_table()
CLASS_BY_HASH = {
    jamcrc(cls.encode("ascii")): cls for cls in RESOURCE_CLASSES
}


def ext_for_hash(h: int) -> str:
    return EXT_BY_HASH.get(h) or EXT_BY_HASH.get(h & 0x7FFFFFFF) or f"{h:08x}"


def class_for_hash(h: int) -> str | None:
    return CLASS_BY_HASH.get(h) or CLASS_BY_HASH.get(h & 0x7FFFFFFF)


def hash_for_ext(ext: str) -> int:
    ext = ext.lstrip(".").lower()
    for cls, name in RESOURCE_CLASSES.items():
        if name == ext:
            return jamcrc(cls.encode("ascii"))
    if len(ext) == 8:
        try:
            return int(ext, 16)
        except ValueError:
            pass
    return jamcrc(ext.encode("ascii"))


@dataclass
class ArcEntry:
    path: str            # internal path, no extension, forward or back slashes
    ext_hash: int
    csize: int
    dsize: int
    flags: int
    offset: int
    data: bytes = b""    # decompressed payload, filled by read_arc
    stored: bytes | None = field(default=None, repr=False)
    original: bytes | None = field(default=None, repr=False)
    compressed: bool = True   # False for entries the archive keeps uncompressed

    @property
    def ext(self) -> str:
        return ext_for_hash(self.ext_hash)

    @property
    def filename(self) -> str:
        return f"{self.path}.{self.ext}"


@dataclass
class Arc:
    version: int
    entries: list[ArcEntry] = field(default_factory=list)
    path_len: int = 64
    header_pad: int = 0      # bytes of padding after file_count
    data_start: int = 0      # first payload offset in the original file
    source: Path | None = None

    @property
    def entry_size(self) -> int:
        return self.path_len + 16


def _plausible(raw: bytes, count: int, path_len: int, pad: int,
               total: int | None = None) -> bool:
    total = len(raw) if total is None else total
    entry_size = path_len + 16
    start = 8 + pad
    if start + count * entry_size > len(raw):
        return False
    for i in range(min(count, 8)):
        off = start + i * entry_size
        blob = raw[off:off + entry_size]
        name = blob[:path_len]
        if b"\x00" not in name:
            return False
        text = name.split(b"\x00", 1)[0]
        if text and not all(32 <= b < 127 for b in text):
            return False
        _h, csize, dsize_flags, data_off = struct.unpack_from("<IIII", blob, path_len)
        if data_off < start or data_off > total:
            return False
        if csize > total or (dsize_flags & SIZE_MASK) > 0x10000000:
            return False
    return True


def _layout(raw: bytes, count: int, total: int | None = None) -> tuple[int, int] | None:
    for pad in (0, 4):
        for path_len in (64, 128):
            if _plausible(raw, count, path_len, pad, total):
                return pad, path_len
    return None


def read_arc(path: str | Path) -> Arc:
    path = Path(path)
    raw = path.read_bytes()
    if raw[:4] != MAGIC:
        raise ValueError(f"{path.name}: not an ARC (magic was {raw[:4]!r})")

    version, count = struct.unpack_from("<HH", raw, 4)

    layout = _layout(raw, count)
    if layout is None:
        raise ValueError(
            f"{path.name}: could not work out the entry layout. "
            f"version={version} count={count}. Dump it in 010 and extend read_arc."
        )
    pad, path_len = layout

    arc = Arc(version=version, path_len=path_len, header_pad=pad, source=path)
    entry_size = path_len + 16
    base = 8 + pad

    for i in range(count):
        off = base + i * entry_size
        blob = raw[off:off + entry_size]
        name = blob[:path_len].split(b"\x00", 1)[0].decode("ascii", "replace")
        ext_hash, csize, dsize_flags, data_off = struct.unpack_from("<IIII", blob, path_len)
        payload = raw[data_off:data_off + csize]
        try:
            data = zlib.decompress(payload)
            compressed = True
        except zlib.error:
            data = payload
            compressed = False
        arc.entries.append(ArcEntry(
            path=name,
            ext_hash=ext_hash,
            csize=csize,
            dsize=dsize_flags & SIZE_MASK,
            flags=dsize_flags & FLAG_MASK,
            offset=data_off,
            data=data,
            stored=payload,
            original=data,
            compressed=compressed,
        ))
    if arc.entries:
        arc.data_start = min(e.offset for e in arc.entries)
    return arc


def write_arc(arc: Arc, out_path: str | Path, compress: bool = True) -> Path:
    out_path = Path(out_path)
    entry_size = arc.entry_size
    base = 8 + arc.header_pad
    header_end = base + len(arc.entries) * entry_size
    data_start = arc.data_start if arc.data_start >= header_end else header_end

    blobs: list[bytes] = []
    cursor = data_start
    header = bytearray()
    header += MAGIC
    header += struct.pack("<HH", arc.version, len(arc.entries))
    header += b"\x00" * arc.header_pad

    for e in arc.entries:
        if not compress:
            payload = e.data
        elif e.stored is not None and e.original is not None and e.data == e.original:
            payload = e.stored
        elif e.compressed:
            payload = zlib.compress(e.data, 9)
        else:
            payload = e.data
        name = e.path.encode("ascii")
        if len(name) >= arc.path_len:
            raise ValueError(
                f"internal path too long for this archive: {e.path!r} "
                f"is {len(name)} bytes, the field holds {arc.path_len - 1}"
            )
        header += name.ljust(arc.path_len, b"\x00")
        header += struct.pack(
            "<IIII", e.ext_hash, len(payload), (len(e.data) & SIZE_MASK) | e.flags, cursor
        )
        blobs.append(payload)
        cursor += len(payload)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as fh:
        fh.write(header)
        fh.write(b"\x00" * (data_start - len(header)))
        for b in blobs:
            fh.write(b)
    return out_path


def read_arc_paths(path: str | Path) -> list[str]:
    """Internal paths only, read from the header without touching any payload."""
    path = Path(path)
    total = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(8)
        if head[:4] != MAGIC or len(head) < 8:
            raise ValueError(f"{path.name}: not an ARC")
        count = struct.unpack_from("<H", head, 6)[0]
        fh.seek(0)
        raw = fh.read(8 + 4 + count * (128 + 16))
    layout = _layout(raw, count, total)
    if layout is None:
        raise ValueError(f"{path.name}: could not work out the entry layout")
    pad, path_len = layout
    base, size = 8 + pad, path_len + 16
    return [
        raw[base + i * size:base + i * size + path_len].split(b"\x00", 1)[0]
        .decode("ascii", "replace")
        for i in range(count)
    ]


def unpack(arc: Arc, out_dir: str | Path) -> list[Path]:
    out_dir = Path(out_dir)
    written = []
    for e in arc.entries:
        rel = Path(e.filename.replace("\\", "/"))
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(e.data)
        written.append(dest)
    return written


def verify_roundtrip(src: str | Path) -> tuple[bool, str]:
    src = Path(src)
    a = read_arc(src)
    with tempfile.TemporaryDirectory(prefix="arc_roundtrip_") as scratch:
        tmp = Path(scratch) / src.name
        write_arc(a, tmp)
        b = read_arc(tmp)

    if len(a.entries) != len(b.entries):
        return False, f"entry count changed: {len(a.entries)} -> {len(b.entries)}"
    for x, y in zip(a.entries, b.entries):
        if x.path != y.path:
            return False, f"path changed: {x.path!r} -> {y.path!r}"
        if x.ext_hash != y.ext_hash:
            return False, f"{x.path}: ext hash changed"
        if x.data != y.data:
            return False, f"{x.path}: payload changed ({len(x.data)} -> {len(y.data)} bytes)"
    return True, f"{len(a.entries)} entries survived the round trip"