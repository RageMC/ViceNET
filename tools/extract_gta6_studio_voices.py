"""
Fast cached calm-voice extractor for ViceNet Pocket-TTS from GTA VI audio.rpf Archive 89
(Core.Speech.Ped). Strictly read-only on game archives.

Caches RPF9 directory metadata + TFIT/AES cipher material ONCE per run, screens
each Opus ped speech bank with Silero VAD + local Whisper + calm loudness bounds +
unambiguous F0 gender bands, and writes 24 kHz mono PCM_16 WAV voice prompts directly
into ViceNet's voices/library/ folder.

Requirements:
    pip install numpy soundfile torch silero-vad
    ffmpeg on PATH, local whisper-server running, and a local gta6-explorer checkout.

Usage:
    python extract_gta6_studio_voices.py ^
        --game-dir "D:\\Games\\GTA6\\Game" ^
        --gta6-explorer "C:\\path\\to\\gta6-explorer" ^
        --out-dir "C:\\path\\to\\VODKA\\plugins\\ViceNet\\voices\\library" ^
        --whisper-url "http://127.0.0.1:8178/v1/audio/transcriptions" ^
        --target-male 16 --target-female 16
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from silero_vad import get_speech_timestamps, load_silero_vad

BAD_PATTERNS = re.compile(
    r"(\*|\(|\[|scream|cry|grunt|groan|laugh|sigh|cough|gasp|music|"
    r"subject is|subject has|code \d|10-\d|all units|shots fired|"
    r"get down|drop the|don't shoot|oh god|help me|call 911|police|"
    r"kill you|die|motherfuck|bastard|asshole|get out of the)",
    re.I,
)


def estimate_f0_hz(wav_16k: np.ndarray, sr: int = 16000) -> float:
    frame_len = int(0.04 * sr)
    hop = int(0.02 * sr)
    min_lag = int(sr / 320)
    max_lag = int(sr / 70)
    f0s = []
    for start in range(0, len(wav_16k) - frame_len, hop):
        seg = wav_16k[start : start + frame_len]
        if float(np.sqrt(np.mean(seg * seg))) < 0.02:
            continue
        seg = seg - np.mean(seg)
        ac = np.correlate(seg, seg, mode="full")[frame_len - 1 :]
        if ac[0] <= 1e-8:
            continue
        ac = ac / ac[0]
        window = ac[min_lag:max_lag]
        if len(window) == 0:
            continue
        peak_i = int(np.argmax(window))
        if window[peak_i] > 0.48:
            f0s.append(sr / (min_lag + peak_i))
    return float(np.median(f0s)) if len(f0s) >= 6 else 0.0


def whisper_transcribe(wav_path: Path, whisper_url: str) -> str:
    boundary = "----ViceNetVoiceScreen"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{wav_path.name}"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode() + wav_path.read_bytes() + (
        f"\r\n--{boundary}\r\n"
        f'Content-Disposition: form-data; name="model"\r\n\r\nwhisper-1\r\n'
        f"--{boundary}--\r\n"
    ).encode()
    req = urllib.request.Request(
        whisper_url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode()).get("text", "").strip()
    except Exception:
        return ""


def main():
    ap = argparse.ArgumentParser(description="Extract calm GTA VI studio voices for ViceNet Pocket-TTS.")
    ap.add_argument("--game-dir", required=True, help="Path to GTA VI Game folder containing audio.rpf and game_scarlett_master.exe")
    ap.add_argument("--gta6-explorer", required=True, help="Path to local gta6-explorer checkout")
    ap.add_argument("--out-dir", required=True, help="Target ViceNet voices/library/ directory")
    ap.add_argument("--whisper-url", default="http://127.0.0.1:8178/v1/audio/transcriptions")
    ap.add_argument("--archive-index", type=int, default=89, help="Nested archive index in audio.rpf (89 = Core.Speech.Ped)")
    ap.add_argument("--max-banks", type=int, default=150, help="Maximum unseen voice banks to screen")
    ap.add_argument("--target-male", type=int, default=16)
    ap.add_argument("--target-female", type=int, default=16)
    args = ap.parse_args()

    if args.gta6_explorer not in sys.path:
        sys.path.insert(0, args.gta6_explorer)
    from gta6x import audio, audio_ogg, audio_pcm, media, rpf9, rpf9_payload, rpf9_payload_crypto, rpf9_walk

    game_dir = Path(args.game_dir)
    audio_rpf = str(game_dir / "audio.rpf")
    exe = str(game_dir / "game_scarlett_master.exe")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    existing_hashes = set()
    max_m, max_f = 0, 0
    for p in out_dir.glob("gta6_*.wav"):
        parts = p.stem.split("_")
        if len(parts) >= 4:
            existing_hashes.add(parts[3].lower())
            try:
                num = int(parts[2])
                if parts[1] == "m":
                    max_m = max(max_m, num)
                elif parts[1] == "f":
                    max_f = max(max_f, num)
            except ValueError:
                pass

    root = rpf9_walk.inspect_archive(audio_rpf, exe, recursive=False)
    target_arch = next((a for a in root["entries"] if a["kind"] == "archive" and a["index"] == args.archive_index), None)
    if target_arch is None:
        raise SystemExit(f"Nested archive {args.archive_index} not found in audio.rpf")

    cipher_material = rpf9_payload_crypto.from_executable(exe)
    directory = rpf9.read_directory(audio_rpf, exe, start=target_arch["offset"], length=target_arch["size"])
    stream_f = open(audio_rpf, "rb")
    stream_f.seek(directory.start)
    raw_index = rpf9._read_exact(stream_f, directory.header.index_size, "member directory")
    metadata = rpf9_payload._prepare_member_metadata(directory, raw_index, exe)

    def read_fast(entry) -> bytes:
        context = rpf9_payload._member_context(metadata, entry)
        chunks, prefix = rpf9_payload._member_chunks(
            metadata, entry, rpf9_payload._chunk_descriptor(metadata, entry), rpf9_payload.DEFAULT_MAX_CHUNKS
        )
        if chunks is not None:
            rpf9_payload._validate_chunks(
                entry.stored_size, chunks, expected_size=entry.size,
                max_output_bytes=200 * 1024 * 1024, max_chunks=rpf9_payload.DEFAULT_MAX_CHUNKS, prefix_size=prefix,
            )
        stream_f.seek(directory.start + entry.offset)
        stored = rpf9._read_exact(stream_f, entry.stored_size, "stored member")
        if context is not None:
            cipher_prefix = prefix if entry.kind == "resource" else 0
            stored = rpf9_payload_crypto.decrypt_stored_bytes(
                stored, context, cipher_material, prefix_size=cipher_prefix, max_bytes=200 * 1024 * 1024
            )
        if chunks is not None:
            return rpf9_payload._decode_chunks(
                stored, chunks, expected_size=entry.size,
                max_output_bytes=200 * 1024 * 1024, max_chunks=rpf9_payload.DEFAULT_MAX_CHUNKS, prefix_size=prefix,
            )
        if len(stored) >= entry.size:
            return stored[: entry.size]
        return rpf9_payload._inflate_exact(stored, entry.size, wbits=-15, allow_trailing=True)

    file_entries = [e for e in directory.entries if e.kind == "file" and e.size and f"{e.name_hash:08x}" not in existing_hashes]
    file_entries.sort(key=lambda e: -(e.size or 0))
    step = max(1, len(file_entries) // max(1, args.max_banks))
    picks = file_entries[::step][: args.max_banks]
    print(f"Existing GTA6 voices: {len(existing_hashes)} | Screening up to {len(picks)} unseen Archive {args.archive_index} banks...", flush=True)

    vad_model = load_silero_vad()
    added_m, added_f = 0, 0

    with tempfile.TemporaryDirectory(prefix="gta6_voices_") as tmp_s:
        tmp_dir = Path(tmp_s)
        for entry in picks:
            if added_m >= args.target_male and added_f >= args.target_female:
                break
            h32 = f"{entry.name_hash:08x}"
            try:
                data = read_fast(entry)
                meta = media.validate_awc(data)
                if not meta or meta["streams"] < 10:
                    continue
            except Exception:
                continue

            cands = []
            for si, s in enumerate(meta["stream_list"]):
                if s.get("codec_name") != "opus" or s.get("channels") != 1:
                    continue
                dur = (s.get("samples") or 0) / max(1, s.get("sample_rate") or 48000)
                if 2.2 <= dur <= 6.5:
                    cands.append((si, s, dur))
            if len(cands) < 4:
                continue

            step_c = max(1, len(cands) // 12)
            good_clips = []
            for si, s, _ in cands[::step_c][:12]:
                if sum(c["dur"] for c in good_clips) >= 11.0 and len(good_clips) >= 3:
                    break
                try:
                    pkts = audio_pcm.strict_packets(data[s["data_offset"] : s["data_offset"] + s["data_bytes"]])
                    total_48k = sum(audio_ogg.packet_frames(p) for p in pkts)
                    ogg, _ = audio_ogg.ogg_opus(pkts, max(1, total_48k - audio.PRE_SKIP), channels=1, pre_skip=audio.PRE_SKIP)
                    ogp = tmp_dir / f"{entry.index}_{si}.ogg"
                    w24 = tmp_dir / f"{entry.index}_{si}_24k.wav"
                    w16 = tmp_dir / f"{entry.index}_{si}_16k.wav"
                    ogp.write_bytes(ogg)
                    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(ogp), "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(w24)], check=True)
                    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(ogp), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(w16)], check=True)
                    ogp.unlink(missing_ok=True)
                    wav16, _ = sf.read(str(w16), dtype="float32")
                    wav24, _ = sf.read(str(w24), dtype="float32")
                    peak = float(np.max(np.abs(wav24)))
                    rms = float(np.sqrt(np.mean(wav24 * wav24)))
                    if peak > 0.92 or rms < 0.025 or rms > 0.24:
                        w24.unlink(missing_ok=True); w16.unlink(missing_ok=True)
                        continue
                    ts = get_speech_timestamps(torch.from_numpy(wav16), vad_model, sampling_rate=16000)
                    speech_sec = sum(t["end"] - t["start"] for t in ts) / 16000.0
                    if speech_sec < 1.8 or (speech_sec / max(0.1, len(wav16) / 16000.0)) < 0.58:
                        w24.unlink(missing_ok=True); w16.unlink(missing_ok=True)
                        continue
                    t0 = max(0, int((ts[0]["start"] / 16000.0 - 0.08) * 24000))
                    t1 = min(len(wav24), int((ts[-1]["end"] / 16000.0 + 0.08) * 24000))
                    trimmed24 = wav24[t0:t1]
                    txt = whisper_transcribe(w16, args.whisper_url)
                    w24.unlink(missing_ok=True); w16.unlink(missing_ok=True)
                    words = re.findall(r"[A-Za-z']+", txt)
                    if len(words) < 5 or txt.count("!") > 1 or BAD_PATTERNS.search(txt):
                        continue
                    f0 = estimate_f0_hz(wav16)
                    if f0 < 78 or f0 > 290:
                        continue
                    good_clips.append({"audio": trimmed24, "dur": len(trimmed24) / 24000.0, "f0": f0, "txt": txt})
                except Exception:
                    continue

            if len(good_clips) < 3 or sum(c["dur"] for c in good_clips) < 8.0:
                continue

            med_f0 = float(np.median([c["f0"] for c in good_clips]))
            if med_f0 <= 145.0 and added_m < args.target_male:
                max_m += 1; added_m += 1
                vname = f"gta6_m_{max_m:02d}_{h32}"
            elif med_f0 >= 172.0 and added_f < args.target_female:
                max_f += 1; added_f += 1
                vname = f"gta6_f_{max_f:02d}_{h32}"
            else:
                continue

            sil = np.zeros(int(0.22 * 24000), dtype=np.float32)
            parts, acc = [], 0.0
            for c in good_clips:
                if acc + c["dur"] > 12.0 and acc >= 8.0:
                    break
                c_rms = float(np.sqrt(np.mean(c["audio"] ** 2))) + 1e-8
                parts.append(np.clip(c["audio"] * (0.11 / c_rms), -0.90, 0.90))
                parts.append(sil)
                acc += c["dur"] + 0.22
            stitched = np.concatenate(parts[:-1])
            pk = float(np.max(np.abs(stitched)))
            if pk > 0.90:
                stitched = stitched * (0.90 / pk)
            sf.write(str(out_dir / f"{vname}.wav"), stitched, 24000, subtype="PCM_16")
            print(f"  [ADDED] {vname} | F0={med_f0:.1f}Hz | {len(stitched)/24000.0:.1f}s", flush=True)

    stream_f.close()
    print(f"Complete: added {added_m} male + {added_f} female voices into {out_dir}")


if __name__ == "__main__":
    main()
