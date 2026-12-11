# ADR-009: Audiobooks have a verbatim narration mode next to commentary

- **Status**: Accepted
- **Date**: 2026-12
- **Related**: [Book Navigator usage](../../book-navigator/USAGE.md), [ADR-008](ADR-008-chapter-listening-questions.md)

## Context

The audiobook pipeline only produced mentor commentary: an LLM rewrites each chapter
into a short explanation, then TTS reads it. Listeners who want the book itself had no
way to get it, and every chapter paid for a script LLM call plus the quality gate.
Chapters left without audio after a gateway restart could only be retried one by one,
and a repeated retry started a second generation of the same chapter.

## Decision

- An audiobook has a `mode`: `commentary` (default, unchanged) or `narration`.
  The mode is stored on the `audiobook` record (migration 33) and sent to the sidecar
  in `CreatePodcastRequest.mode`, so retries and resumes use the book's own mode.
- Narration skips the script LLM and the quality gate. The sidecar turns the stored
  chapter Markdown into speakable text (`sidecar/narration.py`), splits it at sentence
  boundaries and sends the pieces to the existing podcast-creator TTS and combine nodes.
- `POST /audiobooks/{id}/resume` re-queues every chapter without audio. The gateway
  keeps an in-process registry of chapters being generated; retry returns 409 and
  resume skips chapters already in it.

## Alternatives considered

- A narration episode profile with a "repeat the text" prompt: still pays for an LLM,
  and the model paraphrases or drops passages.
- A separate audiobook type and table: duplicates the chapter, player and export code
  for one flag.
- A persistent job queue for resume: more robust across processes, but the gateway is a
  single process today and the registry is enough to stop duplicate work.

## Consequences

- Narration costs only TTS and keeps the author's wording; long chapters mean many TTS
  calls, controlled by `SIDECAR_NARRATION_CHUNK_CHARS`.
- The in-flight registry is per gateway process. Running several gateways against one
  database would need a DB-level claim instead.
- Older audiobooks have no `mode` and are treated as commentary.
