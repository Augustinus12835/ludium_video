# Ludium Video

An AI pipeline that turns lectures and textbooks into narrated math and technical videos, driven
end to end from [Claude Code](https://claude.com/claude-code). It makes the courses on
**[ludium.ai](https://ludium.ai)**.

| Mode | For | Visuals |
|---|---|---|
| `--math` | calculus, linear algebra, probability, proofs | Manim animation per frame; every calculation checked with SymPy |
| `--technical` | physics, finance, CS, engineering | the same, plus diagrams and traced code |

Narration comes from ElevenLabs, Cartesia, HeyGen or **Drama 3** (open weights, on your own
[Modal](https://modal.com) GPU). Animations and subtitles sync to it word by word.

## See it

- **[The Video That Made Itself](https://www.youtube.com/watch?v=x-iBXDS6faQ)**: the pipeline,
  explained by a video it made. *(It says you need an ElevenLabs subscription; the
  provider is now your choice.)*
- The finished courses, with notebooks and exercises, are on [ludium.ai](https://ludium.ai); the videos
  are on the [Ludium YouTube channel](https://www.youtube.com/@LudiumAI).

## How it works

```
Source → Transcribe → Clean → Segment → per video: Script → Review → TTS → Visuals → Compile → Subtitles
```

- **Judgement steps** (clean, segment, script, review, frame authoring) run as Claude Code
  subagents under your Claude subscription: no Anthropic API key, no per-token bill.
- **Deterministic steps** (transcribe, TTS, render, compile, subtitles) run through
  `scripts/pipeline.py`, resumable from disk.

## Getting started

You need a **Claude subscription** (Pro or Max) and **one TTS provider**.

1. **Install Claude Code:** `curl -fsSL https://claude.ai/install.sh | bash`, then `claude` and sign in.
2. **Install the project:** run `claude` and paste
   `Set up https://github.com/Augustinus12835/ludium_video for me: clone it and install its dependencies.`
3. **Add your keys:** in `ludium_video`, `cp .env.example .env`, set `TTS_PROVIDER` and that
   provider's key and voice (any voice works, including a clone of your own):

   | `TTS_PROVIDER` | Key | Voice |
   |---|---|---|
   | `elevenlabs` | `ELEVENLABS_API_KEY` (*Text to Speech* enabled) | `ELEVENLABS_VOICE_ID` |
   | `cartesia` | `CARTESIA_API_KEY` | `CARTESIA_VOICE_ID` |
   | `heygen` | `HEYGEN_API_KEY` | `HEYGEN_VOICE_ID` |
   | `drama3` | a Modal account (see below) | 1–3 clips in `inputs/voice/drama3_refs/` |

4. **Make a video:** inside the folder, run `claude` and type

   ```
   /run-pipeline https://www.youtube.com/watch?v=... --math        # pure math
   /run-pipeline inputs/my_recording.mp4 --technical               # science, finance, CS, engineering
   ```

Sources: a YouTube URL, a video or audio file, a PDF or Markdown book chapter, or a PPTX deck
(`.claude/skills/run-pipeline/references/sources.md`). Output:
`pipeline/<source>/Video-N/final_video.mp4` with subtitles beside it.

**Transcription (only for audio/video files or YouTube videos without captions):** add
`ELEVENLABS_API_KEY` with *Speech to Text* enabled for Scribe (~US$0.22/hour, pay as you go);
without it, local files fall back to Whisper (`pip install openai-whisper`).

## Drama 3 on Modal (the open-weights option)

[Fish Audio Drama 3](https://huggingface.co/fishaudio/drama-3) clones a voice zero-shot from a few
clips. `scripts/drama3_modal.py` runs it on a Modal H100 and force-aligns the words on the same GPU,
so you get word timestamps as from a hosted provider. Every clip is also *heard back* in the same
container (Whisper large-v3 + the aligner): a clip cut off, gone silent, or misread — a hyphen read
as "minus", a garbled stretch of notation — is re-voiced automatically, and any take still misheard
after 3 retakes is listed in `audio/stt_flags.json` for you to listen to. `/run-pipeline` voices a
whole lecture per session:

| Cost (measured, Nov 2026) | |
|---|---|
| Session start-up (~4–5 min) | ~US$0.30 per batch |
| Narration, start-up included | ~US$0.60 per 10 min (US$3.50 per hour) |
| Hosted provider, for comparison | ~US$0.35 per 10 min |

It is not the cheap option: choose it for open weights and a voice you host yourself. Modal's
US$30/month starter credit covers about 50 ten-minute videos. Frames go to the GPU one per call,
because the hear-back listeners share its memory with the engine and several frames per call ran
it out (Drama 3 on its own runs fine); that is most of the cost. The figure was measured before two
idle-time fixes (reference clips sent once, denoise in the background) and should now be lower.

**Setup, once:**

1. `pip install modal && modal setup`
2. `python scripts/drama3_modal.py download` (weights, ~40 GB, to a Modal Volume)
3. Add 1–3 clips to `inputs/voice/drama3_refs/`: `ref_1.wav` + `ref_1.txt` (exact transcript),
   ≤ 60 s of clean speech each. Say any rare names in a clip, or they may vary.
4. `TTS_PROVIDER=drama3` in `.env`. Optional: `DRAMA3_TAGS=1` lets a subagent add inline stress
   (`<emphasis>`, `<slow>`, `[pause]`) without changing the words. Optional: `DRAMA3_DENOISE=1`
   removes the faint hiss and tone Drama 3 lays under its speech (DeepFilterNet3 on your own
   machine, free; one-time setup in `scripts/utils/denoise.py`).

Licence: [Fish Audio Community License](https://huggingface.co/fishaudio/drama-3). Free for
commercial use under US$500k annual revenue, with a "Built with Fish Audio" credit. Clone only
voices you have consent to use. Check current prices at [modal.com/pricing](https://modal.com/pricing).

## More

- `CLAUDE.md`: modes, everyday fixes (a frame, a sentence, subtitles), script reference.
- `.claude/skills/run-pipeline/`: the playbooks the supervisor skill follows.

## License

MIT, see [LICENSE](LICENSE).
