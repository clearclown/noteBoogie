/**
 * Book Navigator audiobooks (personal fork feature).
 *
 * Served by the Rust gateway (reinhardt-web, :8088), NOT the FastAPI backend.
 * Chapter audio itself is streamed through the existing protected API
 * endpoint `/api/podcasts/episodes/{id}/audio` because chapters are regular
 * `episode` records.
 */

export interface AudiobookChapter {
  id: string | null
  name: string | null
  chapter_index: number | null
  chapter_title: string | null
  /** Relative audio path; null until the chapter has been generated. */
  audio_file: string | null
  /** Permanent generation failure message (null while pending/succeeded). */
  generation_error?: string | null
  feedback?: 'up' | 'down' | null
}

export interface Audiobook {
  id: string | null
  name: string | null
  source_id: string | null
  briefing: string | null
  chapter_count: number | null
  /** "commentary" (mentor-style explanation) or "narration" (read aloud as written). Older books: null = commentary. */
  mode?: AudiobookMode | null
  created?: string | null
}

export type AudiobookMode = 'commentary' | 'narration'

export interface GenerateAudiobookRequest {
  audiobook_name: string
  source_id?: string
  content?: string
  max_chapters?: number
  briefing_suffix?: string
  /** Episode profile name (script model preset); gateway default: book_navigator */
  episode_profile?: string
  /** Speaker profile name (voice/TTS preset); gateway default: book_navigator_mentor */
  speaker_profile?: string
  /** "commentary" (default) or "narration" (verbatim, no script LLM). */
  mode?: AudiobookMode
}

export interface ResumeAudiobookResponse {
  /** processing: chapters queued; already_running: all unfinished chapters are in flight; complete: nothing left. */
  status: 'processing' | 'already_running' | 'complete'
  id: string
  queued: number
  already_running: number
}

export interface GenerateAudiobookResponse {
  audiobook_id: string
  audiobook_name: string
  chapter_count: number
  status: string
}

export interface AudiobookDetail extends Audiobook {
  chapters: AudiobookChapter[]
}

export interface BookFigure {
  id: string | null
  page: number | null
  chapter_index: number | null
  kind: string | null
  caption: string | null
}
