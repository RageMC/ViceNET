"""Fast 12-core cached RPF9 animation clip decoder for GTA VI (1.0.2.1).

Scans all nested RPF9 archives inside anim.rpf using gta6-explorer, caching
TFIT/AES cipher material once per worker process and RPF9 directory metadata
once per nested archive (~41s for all 235 nested archives / 52,331 .ycd dicts /
281,945 clips on a 12+ core CPU). Strictly read-only on game archives.

Usage:
    python decode_gta6_anim_clips.py ^
        --game-dir "D:\\Games\\GTA6\\Game" ^
        --gta6-explorer "C:\\path\\to\\gta6-explorer" ^
        --out gta6_anim_catalog.json ^
        --workers 12
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import sys
import time
from pathlib import Path

DEFAULT_PATTERN = (
    r"(hug|handshake|hand_shake|shake_hand|highfive|high_five|high_5|kiss|embrace|"
    r"fistbump|dap|givetake|give_take|handover|headbutt|slap|dance|drink|smoke|"
    r"beer|cocktail|cheer|clap|laugh|flirt|selfie|sit_down|lean|wave|greet|beckon|"
    r"defuse|dismiss|mock|nod|headshake|shrug|point|salute|toast|cigar|vape|"
    r"stretch|yoga|pushup|flex|cry|sob|bow|chestbump|cheek|shoulder_pat|pat_back|"
    r"paired|cuddle|buddy|thumbsup|peace_base|heart_base|hangten_base|callme_base|"
    r"middle_finger|flip_off|taunt|celebrat|applaud|whistle|wink|blow_kiss)"
)

_CIPHER = None
_STREAM = None
_ANIM_RPF = ""
_EXE = ""
_PAT = None


def _init_worker(anim_rpf: str, exe: str, gta6_explorer: str, pattern: str):
    global _CIPHER, _STREAM, _ANIM_RPF, _EXE, _PAT
    if gta6_explorer and gta6_explorer not in sys.path:
        sys.path.insert(0, gta6_explorer)
    from gta6x import rpf9_payload_crypto

    _ANIM_RPF = anim_rpf
    _EXE = exe
    _PAT = re.compile(pattern, re.I)
    _CIPHER = rpf9_payload_crypto.from_executable(exe)
    _STREAM = open(anim_rpf, "rb")


def _read_entry_fast(metadata, entry) -> bytes:
    from gta6x import rpf9, rpf9_payload, rpf9_payload_crypto

    context = rpf9_payload._member_context(metadata, entry)
    chunks, prefix = rpf9_payload._member_chunks(
        metadata,
        entry,
        rpf9_payload._chunk_descriptor(metadata, entry),
        rpf9_payload.DEFAULT_MAX_CHUNKS,
    )
    if chunks is not None:
        rpf9_payload._validate_chunks(
            entry.stored_size,
            chunks,
            expected_size=entry.size,
            max_output_bytes=16 * 1024 * 1024,
            max_chunks=rpf9_payload.DEFAULT_MAX_CHUNKS,
            prefix_size=prefix,
        )
    _STREAM.seek(metadata.directory.start + entry.offset)
    stored = rpf9._read_exact(_STREAM, entry.stored_size, "stored member")
    if context is not None:
        cipher_prefix = prefix if entry.kind == "resource" else 0
        stored = rpf9_payload_crypto.decrypt_stored_bytes(
            stored, context, _CIPHER, prefix_size=cipher_prefix, max_bytes=16 * 1024 * 1024
        )
    if chunks is not None:
        return rpf9_payload._decode_chunks(
            stored,
            chunks,
            expected_size=entry.size,
            max_output_bytes=16 * 1024 * 1024,
            max_chunks=rpf9_payload.DEFAULT_MAX_CHUNKS,
            prefix_size=prefix,
        )
    if len(stored) >= entry.size:
        return stored[: entry.size]
    return rpf9_payload._inflate_exact(stored, entry.size, wbits=-15, allow_trailing=True)


def _scan_one(a: dict):
    from gta6x import anim_clips, rpf9, rpf9_payload

    aidx = a["index"]
    local_hits = []
    dicts_ok = 0
    total_clips = 0
    try:
        directory = rpf9.read_directory(_ANIM_RPF, _EXE, start=a["offset"], length=a["size"])
        _STREAM.seek(directory.start)
        raw_index = rpf9._read_exact(_STREAM, directory.header.index_size, "member directory")
        metadata = rpf9_payload._prepare_member_metadata(directory, raw_index, _EXE)
    except Exception:
        return aidx, 0, 0, []

    for entry in directory.entries:
        if entry.kind not in ("file", "resource"):
            continue
        if entry.size is None or entry.size < 2048 or entry.size > 16 * 1024 * 1024:
            continue
        if entry.stored_size > 16 * 1024 * 1024:
            continue
        try:
            blob = _read_entry_fast(metadata, entry)
            parsed = anim_clips.parse_dictionary(blob)
            if not isinstance(parsed, dict) or not parsed.get("entries"):
                continue
            dicts_ok += 1
            entries = parsed.get("entries", [])
            total_clips += len(entries)
            dict_hash = parsed.get("unknown_tag") or f"0x{entry.name_hash:08x}"
            for ent in entries:
                nm_obj = ent.get("name") or {}
                nm = nm_obj.get("value", "") if isinstance(nm_obj, dict) else str(nm_obj)
                if _PAT.search(nm):
                    dur = (ent.get("duration_candidate") or {}).get("value")
                    d_ms = int(round(dur * 1000)) if isinstance(dur, float) and 0.1 < dur < 60.0 else 2500
                    local_hits.append(
                        {
                            "arch": aidx,
                            "member": entry.index,
                            "dict": dict_hash,
                            "clip": ent.get("key"),
                            "ms": d_ms,
                            "name": nm,
                        }
                    )
        except Exception:
            continue
    return aidx, dicts_ok, total_clips, local_hits


def main():
    ap = argparse.ArgumentParser(description="Fast parallel RPF9 anim.rpf clip decoder for GTA VI.")
    ap.add_argument("--game-dir", required=True, help="Path to GTA VI Game folder containing anim.rpf and game_scarlett_master.exe")
    ap.add_argument("--gta6-explorer", required=True, help="Path to local gta6-explorer checkout")
    ap.add_argument("--out", default="gta6_anim_catalog.json", help="Output JSON path")
    ap.add_argument("--workers", type=int, default=12, help="Number of worker processes")
    ap.add_argument("--pattern", default=DEFAULT_PATTERN, help="Regex filter for clip names")
    args = ap.parse_args()

    game_dir = Path(args.game_dir)
    anim_rpf = str(game_dir / "anim.rpf")
    exe = str(game_dir / "game_scarlett_master.exe")
    if args.gta6_explorer not in sys.path:
        sys.path.insert(0, args.gta6_explorer)
    from gta6x import rpf9_walk

    t0 = time.perf_counter()
    root = rpf9_walk.inspect_archive(anim_rpf, exe, recursive=False)
    archives = [a for a in root["entries"] if a["kind"] == "archive"]
    archives.sort(key=lambda x: x["size"])
    print(f"Scanning all {len(archives)} nested archives in anim.rpf ({args.workers} workers)...", flush=True)

    all_hits = []
    total_dicts = 0
    total_clips = 0
    done = 0
    with concurrent.futures.ProcessPoolExecutor(
        max_workers=args.workers,
        initializer=_init_worker,
        initargs=(anim_rpf, exe, args.gta6_explorer, args.pattern),
    ) as ex:
        futs = [ex.submit(_scan_one, a) for a in archives]
        for fut in concurrent.futures.as_completed(futs):
            _, dcnt, ccnt, hlist = fut.result()
            done += 1
            total_dicts += dcnt
            total_clips += ccnt
            if hlist:
                all_hits.extend(hlist)
            if done % 25 == 0 or done == len(archives):
                print(
                    f"  {done}/{len(archives)} archives | dicts={total_dicts} | total_clips={total_clips} | matched={len(all_hits)} ({time.perf_counter()-t0:.1f}s)",
                    flush=True,
                )

    out_path = Path(args.out)
    out_path.write_text(json.dumps(all_hits, indent=2) + "\n", encoding="utf-8")
    print(f"Done in {time.perf_counter()-t0:.1f}s -> {out_path} ({len(all_hits)} matched clips)")


if __name__ == "__main__":
    main()
