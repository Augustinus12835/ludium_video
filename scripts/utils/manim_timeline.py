#!/usr/bin/env python3
"""
Dry-run a Manim frame source and return its play timeline: when each `self.play(...)`
starts and ends, which source line called it, and whether it was only a wait.

WHY THIS EXISTS. `audit_frames.py` used to sample a frame every ~4 s. Uniform samples
land mid-animation (a half-drawn Write reads as a defect) and step over any layout that
lives less than 4 s. The moments worth looking at are the SETTLED ones — between the end
of one play and the start of the next — and only the scene knows where those are. The
idea comes from ManimGX's `inspect` (github.com/academa-labs/manimgx, MIT), which samples
play endings; this is the Manim CE equivalent, without rendering a pixel.

A dry run (`config.dry_run`) executes `construct()` with every animation jumped to its
end state, so a 65 s frame takes ~10 s — nearly all of it LaTeX compilation. The scene is
prepared by `prepare_scene_file()`, the same function the render uses (images copied, T1
preamble injected), so the timeline is the render's timeline.

    from scripts.utils.manim_timeline import play_timeline
    plays = play_timeline("pipeline/<L>/Video-N/frames/frame_3_manim.py")
    # [{"start": 0.0, "end": 1.5, "line": 22, "inner": None, "wait": False}, ...] or None
    # line = construct()'s call; inner = the self.play line inside a helper it called

    python scripts/utils/manim_timeline.py pipeline/<L>/Video-N/frames/frame_3_manim.py
    python scripts/utils/manim_timeline.py --self-test     # proves it can FAIL, too
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

MARKER = "@@TIMELINE@@"


def play_timeline(source, media_dir=None, timeout=600):
    """The play timeline of a `frame_N_manim.py`, or None if the dry run fails.

    media_dir: a Tex cache to share across calls made ONE AT A TIME (an audit run's
    frames). Never share one between concurrent calls — the Tex cache races."""
    from scripts.generate_math_animation import prepare_scene_file

    code = Path(source).read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as td:
        scene = prepare_scene_file(code, td)
        # the injected preamble line shifts every line below the import; report SOURCE lines
        shift = Path(scene).read_text(encoding="utf-8").count("\n") - code.count("\n")
        media = media_dir or os.path.join(td, "media")
        try:
            r = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "--child", scene, media],
                cwd=td, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
    for line in reversed(r.stdout.splitlines()):
        if line.startswith(MARKER):
            plays = json.loads(line[len(MARKER):])
            for p in plays:
                for key in ("line", "inner"):
                    if p[key] is not None:
                        p[key] -= shift
            return plays
    return None


def _child(scene_path, media_dir):
    """Runs inside the subprocess: patch Scene.play, dry-run the scene, print the timeline."""
    import inspect
    import runpy

    from manim import Scene, Wait, config

    plays = []
    original = Scene.play
    scene_file = os.path.abspath(scene_path)

    def play(self, *animations, **kwargs):
        start = float(self.renderer.time)
        original(self, *animations, **kwargs)
        # the scene's own lines (Scene.wait() calls play() from inside manim): the
        # outermost is construct()'s call, the innermost a helper's self.play, if any
        frame, lines = inspect.currentframe().f_back, []
        while frame is not None:
            if os.path.abspath(frame.f_code.co_filename) == scene_file:
                lines.append(frame.f_lineno)
            frame = frame.f_back
        wait = all(isinstance(a, Wait) for a in animations)
        plays.append({"start": round(start, 3), "end": round(float(self.renderer.time), 3),
                      "line": lines[-1] if lines else None,
                      "inner": lines[0] if len(lines) > 1 else None, "wait": wait})

    Scene.play = play
    os.makedirs(media_dir, exist_ok=True)
    config.dry_run = True
    config.media_dir = media_dir
    ns = runpy.run_path(scene_file, run_name="__scene__")
    kinds = [v for v in ns.values() if isinstance(v, type) and issubclass(v, Scene)
             and v.__module__ == "__scene__"]
    kind = ns.get("MathAnimation") or (kinds[0] if len(kinds) == 1 else None)
    if kind is None:
        sys.exit("no MathAnimation (or single) Scene class")
    kind().render()
    print(MARKER + json.dumps(plays))


_GOOD = '''from manim import *
class MathAnimation(Scene):
    def construct(self):
        a = MathTex(r"x^2")
        self.play(Write(a), run_time=1.5)
        self.wait(2)
        self.play(a.animate.shift(UP), run_time=0.5)
        self.nudge(a)

    def nudge(self, m):
        self.play(m.animate.shift(DOWN), run_time=0.5)
'''

_BAD = '''from manim import *
class MathAnimation(Scene):
    def construct(self):
        self.play(Write(MathTex(r"x^2")))
        raise RuntimeError("authored bug")
'''


def _self_test():
    with tempfile.TemporaryDirectory() as td:
        good, bad = Path(td, "good.py"), Path(td, "bad.py")
        good.write_text(_GOOD)
        bad.write_text(_BAD)
        plays = play_timeline(good)
        expect = [(0.0, 1.5, 5, None, False), (1.5, 3.5, 6, None, True),
                  (3.5, 4.0, 7, None, False), (4.0, 4.5, 8, 11, False)]
        got = [(p["start"], p["end"], p["line"], p["inner"], p["wait"]) for p in plays or []]
        assert got == expect, f"timeline {got} != {expect}"
        assert play_timeline(bad) is None, "a crashing scene must return None, not a timeline"
    print("self-test OK: timeline exact (times, construct + helper lines, waits); crashing scene -> None")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        _child(sys.argv[2], sys.argv[3])
        return
    ap = argparse.ArgumentParser(description="Dry-run a Manim frame and print its play timeline")
    ap.add_argument("source", nargs="?", help="frames/frame_N_manim.py")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        _self_test()
        return
    if not args.source:
        ap.error("source required")
    plays = play_timeline(args.source)
    if plays is None:
        sys.exit("dry run failed")
    for i, p in enumerate(plays):
        inner = f"→{p['inner']}" if p["inner"] else ""
        print(f"#{i:<3} {p['start']:7.2f} → {p['end']:7.2f}s  L{p['line']}{inner}"
              f"{'  (wait)' if p['wait'] else ''}")


if __name__ == "__main__":
    main()
