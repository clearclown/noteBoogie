'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ArrowLeft,
  BookUp,
  Download,
  Headphones,
  Image as ImageIcon,
  Loader2,
  MessageCircleQuestion,
  Pause,
  Plus,
  Play,
  RotateCw,
  SkipBack,
  SkipForward,
  ThumbsDown,
  ThumbsUp,
  Trash2,
} from 'lucide-react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { audiobooksApi } from '@/lib/api/audiobooks'
import { downloadEpisodesZip } from '@/lib/api/download'
import { podcastsApi } from '@/lib/api/podcasts'
import { ImportBookDialog } from './ImportBookDialog'
import { AudiobookPlayerControls, formatTime } from './AudiobookPlayerControls'
import { ChapterQuestionPanel } from './ChapterQuestionPanel'
import { useAudiobookPlayback } from '@/lib/hooks/use-audiobook-playback'
import {
  AUDIOBOOK_QUERY_KEYS,
  useAudiobook,
  useAudiobookFigures,
  useAudiobooks,
  useGenerateAudiobook,
} from '@/lib/hooks/use-audiobooks'
import { sourcesApi } from '@/lib/api/sources'
import { useEpisodeProfiles, useSpeakerProfiles } from '@/lib/hooks/use-podcasts'
import { useAudiobookPlayerStore } from '@/lib/stores/audiobook-player-store'
import { useTranslation } from '@/lib/hooks/use-translation'
import { AudiobookChapter, AudiobookMode } from '@/lib/types/audiobooks'
import { useQuery, useQueryClient } from '@tanstack/react-query'

function AudiobookDetailView({
  audiobookId,
  onBack,
}: {
  audiobookId: string
  onBack: () => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { data: detail, isLoading } = useAudiobook(audiobookId)
  const { data: figures } = useAudiobookFigures(audiobookId)

  const autoAdvance = useAudiobookPlayerStore((s) => s.autoAdvance)
  const setAutoAdvance = useAudiobookPlayerStore((s) => s.setAutoAdvance)
  const savedProgress = useAudiobookPlayerStore((s) => s.progress[audiobookId])
  const [hydrated, setHydrated] = useState(false)
  useEffect(() => {
    setHydrated(useAudiobookPlayerStore.persist.hasHydrated())
    return useAudiobookPlayerStore.persist.onFinishHydration(() => setHydrated(true))
  }, [])
  const chapters = useMemo(() => detail?.chapters ?? [], [detail])
  const player = useAudiobookPlayback(audiobookId, chapters)
  const { audioRef, audioSrc, audioError, playing } = player
  const currentIndex = player.chapterId
    ? chapters.findIndex((chapter) => chapter.id === player.chapterId) : -1
  const [questionOpen, setQuestionOpen] = useState(false)
  const resumable = hydrated && savedProgress
    ? chapters.find((chapter) => chapter.id === savedProgress.chapterId && chapter.audio_file)
    : undefined

  const chooseChapter = (id: string, seconds = 0) => {
    setQuestionOpen(false)
    player.selectChapter(id, seconds)
  }

  // 一括ダウンロード（この本の完成章を1つのZIPで保存。スマホで1ファイル完結）。
  const [zipping, setZipping] = useState(false)
  const downloadableIds = useMemo(
    () => chapters.filter((c) => c.audio_file && c.id).map((c) => c.id as string),
    [chapters]
  )
  const handleDownloadAll = useCallback(async () => {
    if (downloadableIds.length === 0) return
    setZipping(true)
    try {
      await downloadEpisodesZip(downloadableIds, detail?.name ?? 'audiobook')
    } catch {
      toast.error(t('podcasts.downloadFailed'))
    } finally {
      setZipping(false)
    }
  }, [downloadableIds, detail?.name, t])

  // 音声のない章（失敗・ゲートウェイ再起動で取り残された章）をまとめて再投入する。
  const [resuming, setResuming] = useState(false)
  const unfinishedCount = useMemo(
    () => chapters.filter((c) => !c.audio_file).length,
    [chapters]
  )
  const handleResume = useCallback(async () => {
    setResuming(true)
    try {
      const result = await audiobooksApi.resume(audiobookId)
      if (result.status === 'processing') {
        toast.success(
          t('podcasts.audiobookResumeQueued', { count: result.queued })
        )
      } else if (result.status === 'already_running') {
        toast.info(t('podcasts.audiobookResumeRunning'))
      } else {
        toast.info(t('podcasts.audiobookResumeComplete'))
      }
      await queryClient.invalidateQueries({
        queryKey: AUDIOBOOK_QUERY_KEYS.audiobook(audiobookId),
      })
    } catch {
      toast.error(t('podcasts.audiobookResumeFailed'))
    } finally {
      setResuming(false)
    }
  }, [audiobookId, queryClient, t])

  const advance = (step: number) => {
    if (currentIndex < 0) return
    let next = currentIndex + step
    while (next >= 0 && next < chapters.length && !(chapters[next].audio_file && chapters[next].id)) {
      next += step
    }
    if (next >= 0 && next < chapters.length) chooseChapter(chapters[next].id as string)
  }

  const handleEnded = () => {
    player.onPause()
    if (autoAdvance) advance(1)
  }

  const togglePlay = () => {
    if (audioRef.current?.paused) player.play()
    else player.pause()
  }

  const figuresByChapter = useMemo(() => {
    const groups = new Map<number | null, NonNullable<typeof figures>>()
    for (const figure of figures ?? []) {
      const key = figure.chapter_index
      const bucket = groups.get(key) ?? []
      bucket.push(figure)
      groups.set(key, bucket)
    }
    return groups
  }, [figures])

  const currentChapter: AudiobookChapter | undefined =
    currentIndex >= 0 ? chapters[currentIndex] : undefined
  const currentFigures =
    (currentChapter ? figuresByChapter.get(currentChapter.chapter_index) : undefined) ?? []

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-12">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <Button variant="ghost" size="sm" onClick={onBack} aria-label={t('common.back')}>
          <ArrowLeft className="h-4 w-4" />
        </Button>
        <h2 className="text-lg font-semibold">{detail?.name}</h2>
        {detail?.mode === 'narration' ? (
          <Badge variant="secondary">{t('podcasts.audiobookModeNarration')}</Badge>
        ) : null}
        {unfinishedCount > 0 ? (
          <Button
            variant="outline"
            size="sm"
            className="ml-auto"
            onClick={() => void handleResume()}
            disabled={resuming}
            aria-label={t('podcasts.audiobookResumeUnfinished')}
          >
            {resuming ? (
              <Loader2 className="h-4 w-4 animate-spin sm:mr-1" />
            ) : (
              <RotateCw className="h-4 w-4 sm:mr-1" />
            )}
            <span className="hidden sm:inline">
              {t('podcasts.audiobookResumeUnfinished')} ({unfinishedCount})
            </span>
          </Button>
        ) : null}
        <Button
          variant="outline"
          size="sm"
          className={unfinishedCount > 0 ? undefined : 'ml-auto'}
          onClick={handleDownloadAll}
          disabled={zipping || downloadableIds.length === 0}
        >
          {zipping ? (
            <Loader2 className="h-4 w-4 animate-spin sm:mr-1" />
          ) : (
            <Download className="h-4 w-4 sm:mr-1" />
          )}
          <span className="hidden sm:inline">
            {t('podcasts.downloadAllZip')} ({downloadableIds.length})
          </span>
        </Button>
        <label className="flex items-center gap-2 text-sm text-muted-foreground cursor-pointer">
          <Checkbox
            checked={autoAdvance}
            onCheckedChange={(checked) => setAutoAdvance(checked === true)}
          />
          <span className="hidden sm:inline">{t('podcasts.audiobookAutoAdvance')}</span>
        </label>
      </div>

      {resumable && currentIndex < 0 && savedProgress && (
        <Button className="min-h-11 w-full" variant="outline"
          onClick={() => chooseChapter(resumable.id as string, savedProgress.seconds)}>
          <Play className="h-4 w-4 shrink-0" />
          <span className="truncate">{t('podcasts.audiobookResume', {
            chapter: resumable.name, time: formatTime(savedProgress.seconds),
          })}</span>
        </Button>
      )}

      {/* Player */}
      <Card>
        <CardContent className="pt-6 space-y-3">
          <div className="flex items-center justify-center gap-4">
            <Button
              variant="outline"
              size="icon"
              onClick={() => advance(-1)}
              disabled={currentIndex < 0}
              aria-label={t('podcasts.audiobookPrevChapter')}
            >
              <SkipBack className="h-5 w-5" />
            </Button>
            <Button
              size="icon"
              className="h-14 w-14 rounded-full"
              onClick={togglePlay}
              disabled={!audioSrc}
              aria-label={playing ? t('podcasts.audiobookPause') : t('podcasts.audiobookPlay')}
            >
              {playing ? <Pause className="h-7 w-7" /> : <Play className="h-7 w-7" />}
            </Button>
            <Button
              variant="outline"
              size="icon"
              onClick={() => advance(1)}
              disabled={currentIndex < 0}
              aria-label={t('podcasts.audiobookNextChapter')}
            >
              <SkipForward className="h-5 w-5" />
            </Button>
          </div>
          <p className="text-center text-sm text-muted-foreground min-h-5">
            {audioError
              ? t('podcasts.audioUnavailable')
              : currentChapter?.name ?? t('podcasts.audiobookSelectChapter')}
          </p>
          {audioSrc ? (
            <>
              {/* ネイティブ controls は使わず、スマホ最適のカスタム操作を重ねる */}
              <audio
                ref={audioRef}
                src={audioSrc}
                className="hidden"
                onLoadedMetadata={player.onLoadedMetadata}
                onTimeUpdate={player.remember}
                onSeeked={player.remember}
                onPlay={player.onPlay}
                onPause={player.onPause}
                onEnded={handleEnded}
              />
              <AudiobookPlayerControls audioRef={audioRef} audioSrc={audioSrc} />
            </>
          ) : null}
          {currentChapter?.id && (
            <>
              <Button variant="outline" className="min-h-11 w-full"
                onClick={() => {
                  if (questionOpen) { setQuestionOpen(false); player.play() }
                  else { player.pause(); setQuestionOpen(true) }
                }}>
                {questionOpen ? <Play className="h-4 w-4" /> : <MessageCircleQuestion className="h-4 w-4" />}
                {t(questionOpen ? 'podcasts.chapterQuestionResume' : 'podcasts.chapterQuestionTitle')}
              </Button>
              {questionOpen && (
                <ChapterQuestionPanel key={currentChapter.id} episodeId={currentChapter.id}
                  chapterName={currentChapter.name ?? ''} />
              )}
            </>
          )}
        </CardContent>
      </Card>

      {/* Tracklist */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t('podcasts.audiobookChapters')}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-1">
          {chapters.map((chapter, index) => {
            const ready = Boolean(chapter.audio_file)
            const active = index === currentIndex
            return (
              <div
                key={chapter.id ?? index}
                className={`w-full flex items-center gap-3 rounded-md px-3 py-2 text-left text-sm transition-colors ${
                  active
                    ? 'bg-primary/10 text-primary'
                    : ready
                      ? 'hover:bg-muted'
                      : 'opacity-50 cursor-not-allowed'
                }`}
              >
                <button
                  type="button"
                  onClick={() => chapter.id && chooseChapter(chapter.id)}
                  disabled={!ready}
                  aria-current={active ? 'true' : undefined}
                  className="flex min-h-11 min-w-0 flex-1 items-center gap-3 text-left disabled:cursor-not-allowed"
                >
                  <span className="w-6 shrink-0 text-center font-mono text-xs text-muted-foreground">
                    {(chapter.chapter_index ?? index) + 1}
                  </span>
                  <span className="truncate">{chapter.name}</span>
                </button>
                {ready ? (
                  <span className="flex items-center gap-0.5 shrink-0">
                    {active && playing ? <Headphones className="h-4 w-4" /> : null}
                    {(['up', 'down'] as const).map((rating) => {
                      const selected = chapter.feedback === rating
                      const Icon = rating === 'up' ? ThumbsUp : ThumbsDown
                      return (
                        <Button
                          key={rating}
                          variant="ghost"
                          size="sm"
                          className="h-6 w-6 p-0 text-muted-foreground"
                          aria-label={t(
                            rating === 'up'
                              ? 'podcasts.chapterFeedbackUp'
                              : 'podcasts.chapterFeedbackDown'
                          )}
                          aria-pressed={selected}
                          onClick={(event) => {
                            event.stopPropagation()
                            // 同じ評価をもう一度押すと取り消し（null）
                            void podcastsApi
                              .setEpisodeFeedback(
                                chapter.id as string,
                                selected ? null : rating
                              )
                              .then(() =>
                                queryClient.invalidateQueries({
                                  queryKey:
                                    AUDIOBOOK_QUERY_KEYS.audiobook(audiobookId),
                                })
                              )
                              .catch((error) =>
                                console.error('Failed to set feedback', error)
                              )
                          }}
                        >
                          <Icon
                            className={
                              selected
                                ? rating === 'up'
                                  ? 'h-3.5 w-3.5 fill-current text-emerald-600'
                                  : 'h-3.5 w-3.5 fill-current text-destructive'
                                : 'h-3.5 w-3.5'
                            }
                          />
                        </Button>
                      )
                    })}
                  </span>
                ) : chapter.generation_error ? (
                  <span className="flex items-center gap-1 shrink-0">
                    <Badge variant="destructive" title={chapter.generation_error}>
                      {t('podcasts.audiobookFailed')}
                    </Badge>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-6 px-2 text-xs"
                      aria-label={t('podcasts.audiobookRetry')}
                      onClick={(event) => {
                        event.stopPropagation()
                        void audiobooksApi
                          .retryChapter(chapter.id as string)
                          .then(() =>
                            queryClient.invalidateQueries({
                              queryKey: AUDIOBOOK_QUERY_KEYS.audiobook(audiobookId),
                            })
                          )
                          .catch((error) =>
                            console.error('Failed to retry chapter', error)
                          )
                      }}
                    >
                      {t('podcasts.audiobookRetry')}
                    </Button>
                  </span>
                ) : (
                  <Badge variant="outline" className="shrink-0">
                    {t('podcasts.audiobookAudioPending')}
                  </Badge>
                )}
              </div>
            )
          })}
        </CardContent>
      </Card>

      {/* Figure gallery for the playing chapter (falls back to all figures) */}
      {(figures?.length ?? 0) > 0 ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base flex items-center gap-2">
              <ImageIcon className="h-4 w-4" />
              {t('podcasts.audiobookFigures')}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {(currentFigures.length > 0 ? currentFigures : (figures ?? [])).map(
                (figure) =>
                  figure.id ? (
                    <figure key={figure.id} className="space-y-1">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img
                        src={audiobooksApi.figureImageUrl(figure.id)}
                        alt={figure.caption ?? ''}
                        loading="lazy"
                        className="w-full rounded-md border object-contain bg-muted"
                      />
                      {figure.caption ? (
                        <figcaption className="text-xs text-muted-foreground line-clamp-3">
                          {figure.caption}
                        </figcaption>
                      ) : null}
                    </figure>
                  ) : null
              )}
            </div>
          </CardContent>
        </Card>
      ) : null}
    </div>
  )
}

function GenerateAudiobookDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { t } = useTranslation()
  const generate = useGenerateAudiobook()
  const [sourceId, setSourceId] = useState<string>('')
  const [name, setName] = useState('')
  const [episodeProfile, setEpisodeProfile] = useState('book_navigator')
  const [speakerProfile, setSpeakerProfile] = useState('book_navigator_mentor')
  const [mode, setMode] = useState<AudiobookMode>('commentary')
  const { data: sources } = useQuery({
    queryKey: ['sources', 'all-for-audiobook'],
    queryFn: () => sourcesApi.list({ limit: 100 }),
    enabled: open,
  })
  // Model/voice presets = existing episode & speaker profiles (editable in
  // the Templates tab), so cost/quality is the user's choice per generation.
  const { episodeProfiles } = useEpisodeProfiles()
  const { speakerProfiles } = useSpeakerProfiles(episodeProfiles)

  const handleSubmit = async () => {
    if (!sourceId || !name.trim()) {
      return
    }
    try {
      await generate.mutateAsync({
        audiobook_name: name.trim(),
        source_id: sourceId,
        episode_profile: episodeProfile,
        speaker_profile: speakerProfile,
        mode,
      })
      onOpenChange(false)
    } catch (error) {
      console.error('Failed to start audiobook generation', error)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t('podcasts.audiobookGenerateTitle')}</DialogTitle>
          <DialogDescription>{t('podcasts.audiobookGenerateDesc')}</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <label className="block text-sm font-medium">
            {t('podcasts.audiobookSourceLabel')}
            <select
              className="mt-1 w-full rounded-md border bg-background px-3 py-2 text-sm"
              value={sourceId}
              onChange={(event) => {
                setSourceId(event.target.value)
                const src = sources?.find((s) => s.id === event.target.value)
                if (src?.title && !name) {
                  setName(src.title)
                }
              }}
            >
              <option value="">—</option>
              {(sources ?? []).map((source) => (
                <option key={source.id} value={source.id}>
                  {source.title ?? source.id}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-sm font-medium">
            {t('podcasts.audiobookNameLabel')}
            <Input
              className="mt-1"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <fieldset className="space-y-1">
            <legend className="text-sm font-medium">{t('podcasts.audiobookModeLabel')}</legend>
            <div className="grid grid-cols-2 gap-2">
              {(['commentary', 'narration'] as const).map((value) => (
                <label
                  key={value}
                  className={`flex cursor-pointer items-start gap-2 rounded-md border p-2 text-sm ${
                    mode === value ? 'border-primary bg-primary/5' : ''
                  }`}
                >
                  <input
                    type="radio"
                    name="audiobook-mode"
                    className="mt-1"
                    value={value}
                    checked={mode === value}
                    onChange={() => setMode(value)}
                  />
                  <span>
                    <span className="block font-medium">
                      {value === 'narration'
                        ? t('podcasts.audiobookModeNarration')
                        : t('podcasts.audiobookModeCommentary')}
                    </span>
                    <span className="block text-xs text-muted-foreground">
                      {value === 'narration'
                        ? t('podcasts.audiobookModeNarrationDesc')
                        : t('podcasts.audiobookModeCommentaryDesc')}
                    </span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="grid grid-cols-2 gap-3">
            <label className="block text-sm font-medium">
              {t('podcasts.audiobookScriptProfile')}
              <select
                className="mt-1 w-full rounded-md border bg-background px-3 py-2 text-sm"
                value={episodeProfile}
                disabled={mode === 'narration'}
                title={mode === 'narration' ? t('podcasts.audiobookModeNarrationNoScript') : undefined}
                onChange={(event) => setEpisodeProfile(event.target.value)}
              >
                {(episodeProfiles ?? []).map((profile) => (
                  <option key={profile.id} value={profile.name}>
                    {profile.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="block text-sm font-medium">
              {t('podcasts.audiobookVoiceProfile')}
              <select
                className="mt-1 w-full rounded-md border bg-background px-3 py-2 text-sm"
                value={speakerProfile}
                onChange={(event) => setSpeakerProfile(event.target.value)}
              >
                {(speakerProfiles ?? []).map((profile) => (
                  <option key={profile.id} value={profile.name}>
                    {profile.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {generate.isError ? (
            <p className="text-sm text-destructive">
              {t('podcasts.audiobookGenerateError')}
            </p>
          ) : null}
        </div>
        <DialogFooter>
          <Button
            onClick={() => void handleSubmit()}
            disabled={!sourceId || !name.trim() || generate.isPending}
          >
            {generate.isPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : null}
            {t('podcasts.audiobookGenerateStart')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function AudiobooksTab() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { data: audiobooks, isLoading } = useAudiobooks()
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [generateOpen, setGenerateOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)

  const handleDelete = async (audiobookId: string) => {
    setDeletingId(audiobookId)
    try {
      await audiobooksApi.delete(audiobookId)
      await queryClient.invalidateQueries({ queryKey: AUDIOBOOK_QUERY_KEYS.audiobooks })
    } catch (error) {
      console.error('Failed to delete audiobook', error)
    } finally {
      setDeletingId(null)
    }
  }

  if (selectedId) {
    return <AudiobookDetailView key={selectedId} audiobookId={selectedId} onBack={() => setSelectedId(null)} />
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-12">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    )
  }

  const generateBar = (
    <div className="flex flex-wrap justify-end gap-2">
      <Button size="sm" variant="outline" onClick={() => setImportOpen(true)}>
        <BookUp className="h-4 w-4" />
        {t('podcasts.importBook')}
      </Button>
      <Button size="sm" onClick={() => setGenerateOpen(true)}>
        <Plus className="h-4 w-4" />
        {t('podcasts.audiobookGenerate')}
      </Button>
      <GenerateAudiobookDialog open={generateOpen} onOpenChange={setGenerateOpen} />
      {/* key で開くたびに再マウント＝毎回まっさらなフォームに戻す（監査 M1） */}
      {importOpen && (
        <ImportBookDialog
          key={String(importOpen)}
          open={importOpen}
          onOpenChange={setImportOpen}
        />
      )}
    </div>
  )

  if (!audiobooks || audiobooks.length === 0) {
    return (
      <div className="space-y-4">
        {generateBar}
        <div className="rounded-lg border border-dashed p-10 text-center text-muted-foreground">
          <Headphones className="mx-auto mb-3 h-8 w-8" />
          <p>{t('podcasts.audiobooksEmpty')}</p>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {generateBar}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      {audiobooks.map((audiobook) =>
        audiobook.id ? (
          <Card
            key={audiobook.id}
            className="cursor-pointer hover:border-primary/50 transition-colors"
            onClick={() => setSelectedId(audiobook.id)}
          >
            <CardHeader>
              <CardTitle className="text-base flex items-start justify-between gap-2">
                <span className="line-clamp-2">{audiobook.name}</span>
                <Button
                  variant="ghost"
                  size="icon"
                  className="shrink-0 h-8 w-8 text-muted-foreground"
                  disabled={deletingId === audiobook.id}
                  onClick={(event) => {
                    event.stopPropagation()
                    void handleDelete(audiobook.id as string)
                  }}
                  aria-label={t('common.delete')}
                >
                  {deletingId === audiobook.id ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Trash2 className="h-4 w-4" />
                  )}
                </Button>
              </CardTitle>
            </CardHeader>
            <CardContent>
              <Badge variant="secondary">
                {t('podcasts.audiobookChapterCount').replace(
                  '{{count}}',
                  String(audiobook.chapter_count ?? 0)
                )}
              </Badge>
              {audiobook.mode === 'narration' ? (
                <Badge variant="outline" className="ml-2">
                  {t('podcasts.audiobookModeNarration')}
                </Badge>
              ) : null}
            </CardContent>
          </Card>
        ) : null
      )}
      </div>
    </div>
  )
}
