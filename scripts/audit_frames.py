#!/usr/bin/env python3
"""
Frame visual-QA aid.

Frames are generated WITHOUT vision (Manim codegen), so they ship with
layout defects: collisions, out-of-bounds text, mis-placed highlights, cramped or
tiny text, mis-placed assets, and dead time (long spans with no on-screen change).

This builds, for each frame_N.mp4 in a video, a labeled CONTACT SHEET — several
stills tiled across the clip's timeline — plus a static-span report, so the agent
can vision-inspect a whole frame's evolution in ONE Read instead of many, then fix
the source (.py) per the usual re-render workflow.

SAMPLING. A Manim frame whose `frame_N_manim.py` is older than its mp4 is
sampled at its SETTLED layouts: a dry run (`scripts/utils/manim_timeline.py`, ~10 s a
frame) gives every play's start/end, and the sheet takes one still after each play,
before the next begins — captioned with the play number and source line (`#7 L54`;
`L88→173` = construct() line 88 called a helper whose self.play is line 173).
Uniform 4-s samples landed mid-Write (noise that reads as a defect) and stepped over
short-lived layouts. Identical consecutive stills are dropped; past 24 tiles the
least-changing ones merge into their successor; 12 tiles a sheet (`frame_N_sheet-2.png`…).
Dead time comes from the timeline too: every hold ≥ 6 s between plays, with the line of
the play it follows (the final layout only past 12 s) — exact, unlike the pixel-diff static flag, which thin strokes on black
fooled. Sources missing or newer than the render, and failed dry runs
fall back to uniform sampling (`--uniform` forces it); the manifest records which.

Usage:
    python scripts/audit_frames.py pipeline/<L>/Video-N             # one video
    python scripts/audit_frames.py pipeline/<L>/Video-N --frame 5   # one frame
    python scripts/audit_frames.py pipeline/<L>/Video-N --cols 4    # grid width
    python scripts/audit_frames.py pipeline/<L>/Video-N --uniform   # old 4-s sampling

Writes <video>/audit/frame_N_sheet.png + audit_manifest.json and prints a summary.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.utils.manim_timeline import play_timeline  # noqa: E402

HOLD = 6.0        # a hold this long between plays is reported (dead-time candidate)
END_HOLD = 12.0   # the final layout is meant to stay up; only a hold this long is reported
MAX_TILES = 24    # per frame; beyond it the least-changing settled states merge
PER_SHEET = 12


def ffprobe_dur(p):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
        capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def extract_still(mp4, t, out):
    subprocess.run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(mp4),
                    "-frames:v", "1", "-q:v", "3", str(out)], capture_output=True)


def load_font(sz):
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(f):
            try:
                return ImageFont.truetype(f, sz)
            except OSError:
                pass
    return ImageFont.load_default()


def sample_times(dur):
    """~1 still every 4s, min 4 / max 12, spanning [0.4 .. dur-0.3] inclusive
    (the last sample captures the fully-composed end state)."""
    if dur <= 0:
        return [0.0]
    n = max(4, min(12, math.ceil(dur / 4)))
    lo, hi = 0.4, max(0.6, dur - 0.3)
    if n == 1:
        return [round((lo + hi) / 2, 2)]
    return [round(lo + (hi - lo) * i / (n - 1), 2) for i in range(n)]


def settled_samples(plays, dur):
    """One sample per settled layout: after each play that is not a wait, before the next
    one starts (its middle, at most 1 s in). Back-to-back plays get the last frame of the
    first. Returns (samples, holds, lead_in); a sample is (t, caption)."""
    moves = [(i, p) for i, p in enumerate(plays) if not p["wait"]]
    samples, holds = [], []
    for k, (i, p) in enumerate(moves):
        nxt = moves[k + 1][1]["start"] if k + 1 < len(moves) else dur
        window = nxt - p["end"]
        t = p["end"] + min(window / 2, 1.0) if window >= 0.2 else p["end"] - 0.04
        t = round(min(max(t, 0.05), max(0.05, dur - 0.05)), 2)
        line = f" L{p['line']}" if p["line"] else ""
        line += f"→{p['inner']}" if p.get("inner") else ""
        samples.append((t, f"t = {t:.1f}s   #{i}{line}"))
        if window >= (END_HOLD if k + 1 == len(moves) else HOLD):
            end = "end" if k + 1 == len(moves) else f"{nxt:.1f}s"
            holds.append(f"{p['end']:.1f}-{end} ({window:.1f}s after #{i}{line})")
    lead_in = moves[0][1]["start"] if moves else None
    return samples, holds, lead_in


def changed_px(a, b):
    """Pixels (full res) that visibly differ between two stills."""
    return int(np.count_nonzero(np.abs(a - b).max(axis=2) > 30))


def timeline_for(mp4, frame_num):
    """The play timeline for a frame mp4, or (None, reason) when it must fall back."""
    src = mp4.with_name(f"frame_{frame_num}_manim.py")
    if not src.exists():
        return None, "no frame_N_manim.py"
    if src.stat().st_mtime > mp4.stat().st_mtime:
        return None, "source newer than render"
    plays = play_timeline(src, media_dir=TEX_CACHE)
    if not plays:
        return None, "dry run failed"
    return plays, None


TEX_CACHE = None  # set per run: one Tex cache shared by this run's sequential dry runs


def build_sheet(mp4, frame_num, video_label, out_dir, tile_w=760, cols=2, uniform=False):
    out_dir = Path(out_dir)
    dur = ffprobe_dur(mp4)
    plays, why = (None, "--uniform") if uniform else timeline_for(mp4, frame_num)
    if plays:
        samples, holds, lead_in = settled_samples(plays, dur)
    if plays and not samples:
        why = "no animated plays"
    if not plays or not samples:
        samples = [(t, f"t = {t:.1f}s") for t in sample_times(dur)]
        holds, lead_in, plays = None, None, None
    tile_h = int(tile_w * 9 / 16)
    full_dir = out_dir / "full"
    full_dir.mkdir(parents=True, exist_ok=True)
    kept = []  # (t, caption, full-res path, full array, thumbnail, change vs previous)
    with tempfile.TemporaryDirectory() as td:
        for i, (t, caption) in enumerate(samples):
            sp = Path(td) / f"s{i}.png"
            extract_still(mp4, t, sp)            # native 1920x1080
            if sp.exists() and sp.stat().st_size > 0:
                full = Image.open(sp).convert("RGB")
            else:
                full = Image.new("RGB", (1920, 1080), (20, 20, 20))
            arr = np.asarray(full, dtype=np.int16)
            change = changed_px(arr, kept[-1][3]) if kept else None
            # a play that changed nothing visible (an opacity tweak on a hidden part)
            if plays and kept and change < 50 and i < len(samples) - 1:
                continue
            # keep the FULL-RES still on disk — small collisions only show here
            fp = full_dir / f"frame_{frame_num}_t{t:.2f}.png"
            full.save(fp)
            kept.append([t, caption, fp, arr, full.resize((tile_w, tile_h)), change])
    # too many settled states: merge the least-changing into its successor (never the last)
    while len(kept) > MAX_TILES:
        k = min(range(1, len(kept) - 1), key=lambda j: kept[j + 1][5])
        kept[k + 1][5] = changed_px(kept[k + 1][3], kept[k - 1][3])
        del kept[k]
    times = [k[0] for k in kept]
    thumbs = [k[4] for k in kept]
    arrs = [np.asarray(im, dtype=np.int16) for im in thumbs]
    content = [float(np.mean(np.abs(a - a[0:1, 0:1]))) for a in arrs]  # ink vs corner bg

    # the 2 busiest moments (most on-screen content) — where collisions live;
    # the skill MUST read these full-res, not just the downscaled sheet.
    order = sorted(range(len(times)), key=lambda i: content[i], reverse=True)
    detail_idx = sorted(order[:2]) if len(times) >= 2 else [0]
    detail_stills = [str(kept[i][2]) for i in detail_idx]

    if holds is not None:
        flags = holds
    else:
        # static-span detection: mean abs pixel diff between consecutive samples
        STATIC = 1.3  # below this ≈ no visible change (low, to avoid flagging small reveals)
        merged = []
        for i in range(1, len(arrs)):
            d = float(np.mean(np.abs(arrs[i] - arrs[i - 1])))
            if d < STATIC:
                s, e = times[i - 1], times[i]
                if merged and abs(merged[-1][1] - s) < 1e-6:
                    merged[-1] = (merged[-1][0], e)
                else:
                    merged.append((s, e))
        flags = [f"{s:.1f}-{e:.1f}s" for s, e in merged if (e - s) >= 6.0]

    mode = "settled after each play" if plays else f"uniform ({why})" if why else "uniform"
    sheets = []
    n_sheets = math.ceil(len(kept) / PER_SHEET)
    for old in out_dir.glob(f"frame_{frame_num}_sheet-*.png"):
        old.unlink()  # a previous run's overflow sheets would read as this run's
    for si in range(n_sheets):
        part = kept[si * PER_SHEET:(si + 1) * PER_SHEET]
        out_png = out_dir / (f"frame_{frame_num}_sheet.png" if si == 0
                             else f"frame_{frame_num}_sheet-{si + 1}.png")
        rows = math.ceil(len(part) / cols)
        W = cols * tile_w + (cols + 1) * 10
        label = "HOLDS ≥6s" if holds is not None else "STATIC (no change ≥6s)"
        foot = (f"{label}: " + "; ".join(flags)) if flags else f"{label}: none"
        foot += "   |   read FULL-RES detail at t = " + ", ".join(f"{times[i]:.1f}s" for i in detail_idx)
        foot_lines = textwrap.wrap(foot, width=max(40, W // 11))
        cap, pad, title_h, foot_h = 24, 10, 48, 12 + 24 * len(foot_lines)
        H = title_h + rows * (tile_h + cap + pad) + pad + foot_h
        sheet = Image.new("RGB", (W, H), (12, 12, 12))
        dr = ImageDraw.Draw(sheet)
        f_t, f_c = load_font(26), load_font(18)
        page = f"   sheet {si + 1}/{n_sheets}" if n_sheets > 1 else ""
        dr.text((pad, 12),
                f"{video_label}  frame {frame_num}  {dur:.1f}s  {len(kept)} samples, "
                f"{mode}{page}",
                fill=(255, 255, 255), font=f_t)
        for i, k in enumerate(part):
            r, c = divmod(i, cols)
            x = pad + c * (tile_w + pad)
            y = title_h + r * (tile_h + cap + pad)
            dr.text((x, y), k[1], fill=(150, 210, 255), font=f_c)
            sheet.paste(k[4], (x, y + cap))
        for li, text in enumerate(foot_lines):
            dr.text((pad, H - foot_h + 6 + 24 * li), text,
                    fill=(255, 170, 90) if flags else (140, 200, 140), font=f_c)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out_png)
        sheets.append(str(out_png))
    return {"frame": frame_num, "duration": round(dur, 1), "samples": times,
            "sampling": "plays" if plays else "uniform", "fallback_reason": None if plays else why,
            "lead_in": lead_in, "static_flags": flags, "sheet": sheets[0], "sheets": sheets,
            "detail_stills": detail_stills}


def main():
    ap = argparse.ArgumentParser(description="Build frame contact sheets for visual QA")
    ap.add_argument("video_dir", help="pipeline/<L>/Video-N")
    ap.add_argument("--frame", type=int, help="audit a single frame only")
    ap.add_argument("--cols", type=int, default=2, help="contact-sheet grid columns")
    ap.add_argument("--uniform", action="store_true",
                    help="sample every ~4 s instead of after each play (Manim frames)")
    args = ap.parse_args()

    vd = Path(args.video_dir)
    fr_dir = vd / "frames"
    label = f"{vd.parent.name}/{vd.name}"
    mp4s = sorted(fr_dir.glob("frame_*.mp4"),
                  key=lambda p: int(p.stem.split("_")[1]))
    if args.frame is not None:
        mp4s = [p for p in mp4s if int(p.stem.split("_")[1]) == args.frame]
    if not mp4s:
        print(f"No frame_*.mp4 found in {fr_dir}")
        return

    out_dir = vd / "audit"
    results = []
    global TEX_CACHE
    with tempfile.TemporaryDirectory() as tex_cache:
        TEX_CACHE = tex_cache
        for mp4 in mp4s:
            fn = int(mp4.stem.split("_")[1])
            r = build_sheet(mp4, fn, label, out_dir, cols=args.cols, uniform=args.uniform)
            results.append(r)
            kind = ("hold" if r["sampling"] == "plays" else "static")
            flag = (f"  ⚠ {kind} " + ", ".join(r["static_flags"])) if r["static_flags"] else ""
            how = "after plays" if r["sampling"] == "plays" else f"uniform: {r['fallback_reason']}"
            extra = f" (+{len(r['sheets']) - 1} more)" if len(r["sheets"]) > 1 else ""
            print(f"frame {fn}: {r['duration']}s, {len(r['samples'])} samples ({how}) "
                  f"-> {r['sheet']}{extra}{flag}")

    (out_dir / "audit_manifest.json").write_text(json.dumps(results, indent=2))
    print("\nFor EACH frame: Read the contact sheet (overview + timing), THEN Read its")
    print("full-res detail stills (small collisions show ONLY at full res):")
    for r in results:
        for sh in r["sheets"]:
            print(f"  frame {r['frame']}: sheet {sh}")
        for d in r.get("detail_stills", []):
            print(f"             detail {d}")
    print(f"\nManifest: {out_dir / 'audit_manifest.json'}")


if __name__ == "__main__":
    main()
