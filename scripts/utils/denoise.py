"""DeepFilterNet3 noise removal for Drama 3 narration (opt-in: DRAMA3_DENOISE=1 in .env).

Drama 3 lays a faint broadband hiss and a steady ~516/908 Hz tone under everything it voices —
whatever reference clips it clones from (a v4 PVC reference set without the tone still came back
with it), so it is the model's, not the voice's. On a phone speaker it is audible in every pause.
DeepFilterNet3 (full strength) took the floor from about -61 to -66 dBFS, clean to the ear;
a pause gate was rejected — the background coming and going was
more noticeable than the noise.

With DRAMA3_DENOISE=1 every new Drama 3 clip passes through here (generate_tts_elevenlabs.drama3_prefetch) and the
video's audio/tts_meta.json records "denoise": "deepfilternet3", so a sentence fix re-voices a
denoised video denoised and an older, unfiltered one unfiltered (a clean sentence inside noisy
audio would show the same mismatch).

The model runs in its own venv (DeepFilterNet 0.5.6 needs torch/torchaudio 2.1; the main venv has
torch 2.10 and no torchaudio):

    python3 -m venv venv-dfn
    venv-dfn/bin/pip install torch==2.1.2 torchaudio==2.1.2 "numpy<2" \\
        --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple
    venv-dfn/bin/pip install deepfilternet==0.5.6 soundfile

~50x real time on the CPU; the sample count is preserved exactly, so word timestamps, frame
durations and Manim cues are untouched.

    python -m scripts.utils.denoise FILE.mp3 …     # denoise mp3s in place (backup: *.mp3.noisy)
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DFN_PYTHON = REPO / "venv-dfn" / "bin" / "python"
METHOD = "deepfilternet3"
SR = 44100
# Each clip comes back in the same mp3 form it arrived in, so nothing downstream sees a change:
# - a pipe-encoded clip (drama3_modal's frames: no gapless header, so decoders keep libmp3lame's
#   1105-sample priming) is re-encoded through a pipe too, minus the first encode's priming and
#   as much of the old (silent) tail padding as the new encode adds;
# - a headered clip (written to a file, e.g. the outro take) is written to a file again.
# Either way it decodes to the same sample count with the voice at the same samples, and ffprobe
# reports the same duration; deepfilter_mp3s checks the length to the sample.
LAME_DELAY = 1105


def _headered(mp3: bytes) -> bool:
    return b"Xing" in mp3[:4096] or b"Info" in mp3[:4096]


def _decode(mp3: bytes, wav: Path):
    src = wav.with_suffix(".src.mp3")       # a file, not a pipe: see _samples
    src.write_bytes(mp3)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-ar", str(SR), "-ac", "1",
                    "-c:a", "pcm_f32le", str(wav)], check=True)


def _encode(wav: Path, headered: bool, n: int) -> bytes:
    """The same encode as drama3_modal (44.1 kHz mono, libmp3lame 192k), decoding to n samples."""
    out = wav.with_suffix(".mp3")
    if headered:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-ar", str(SR), "-ac", "1",
                        "-c:a", "libmp3lame", "-b:a", "192k", str(out)], check=True)
        return out.read_bytes()
    cut = 0
    for _ in range(3):
        mp3 = subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), "-af",
                              f"atrim=start_sample={LAME_DELAY}:end_sample={n - cut}", "-ar", str(SR),
                              "-ac", "1", "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "pipe:1"],
                             capture_output=True, check=True).stdout
        extra = _samples(mp3) - n
        if extra == 0:
            return mp3
        cut += extra
    return mp3          # deepfilter_mp3s reports the mismatch


def _samples(mp3: bytes) -> int:
    # decoded from a FILE, as every consumer reads it: from a pipe ffmpeg cannot apply the
    # header's end-padding trim and returns ~47 samples too many
    with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
        f.write(mp3); f.flush()
        return len(subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-ar", str(SR), "-ac", "1",
                                   "-f", "s16le", "pipe:1"], capture_output=True, check=True).stdout) // 2


def deepfilter_mp3s(mp3s: list[bytes]) -> list[bytes]:
    """Denoise mp3 clips (bytes in, bytes out, same order) in one model load."""
    if not mp3s:
        return []
    if not DFN_PYTHON.exists():
        raise SystemExit(f"✗ {DFN_PYTHON} missing — set up venv-dfn (scripts/utils/denoise.py docstring)")
    with tempfile.TemporaryDirectory(prefix="dfn_") as td:
        td = Path(td)
        for i, m in enumerate(mp3s):
            _decode(m, td / f"{i}.in.wav")
        subprocess.run([str(DFN_PYTHON), "-I", str(Path(__file__).resolve()), "--worker", str(td)],
                       check=True, capture_output=True)
        outs = [_encode(td / f"{i}.out.wav", _headered(m), _samples(m)) for i, m in enumerate(mp3s)]
    for i, (m, o) in enumerate(zip(mp3s, outs)):
        if _samples(m) != _samples(o):
            raise RuntimeError(f"denoise: clip {i} changed length ({_samples(m)} → {_samples(o)} samples)")
    return outs


def deepfilter_files(paths, backup_suffix=".noisy"):
    """Denoise mp3 files in place; the original is kept beside it as <name><backup_suffix>
    (an existing backup is never overwritten, so a second pass cannot lose the original)."""
    paths = [Path(p) for p in paths]
    outs = deepfilter_mp3s([p.read_bytes() for p in paths])
    for p, out in zip(paths, outs):
        bak = p.with_name(p.name + backup_suffix)
        if backup_suffix and not bak.exists():
            shutil.copy2(p, bak)
        p.write_bytes(out)


def _worker(td: Path):
    """Runs inside venv-dfn: <i>.in.wav (44.1 kHz) -> <i>.out.wav, same sample count."""
    import logging
    logging.disable(logging.CRITICAL)
    import soundfile as sf
    import torch
    import torchaudio.functional as AF
    from df.enhance import enhance, init_df
    model, state, _ = init_df(log_level="ERROR")
    sr = state.sr()
    for wav in sorted(td.glob("*.in.wav")):
        x, in_sr = sf.read(wav, dtype="float32")
        t = torch.from_numpy(x).unsqueeze(0)
        y = enhance(model, state, AF.resample(t, in_sr, sr))
        y = AF.resample(y, sr, in_sr)[0]
        n = t.shape[1]
        y = y[:n] if y.shape[0] >= n else torch.nn.functional.pad(y, (0, n - y.shape[0]))
        sf.write(td / wav.name.replace(".in.wav", ".out.wav"), y.numpy(), in_sr, subtype="FLOAT")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        _worker(Path(sys.argv[2]))
    elif sys.argv[1:]:
        deepfilter_files(sys.argv[1:])
        print(f"denoised {len(sys.argv) - 1} file(s)")
    else:
        print(__doc__)
