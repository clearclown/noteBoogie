//! HTTP handlers for `/audiobooks` and the generation orchestration.

use reinhardt::{delete, get, post, Json, Path, Response, ViewResult};
use serde_json::json;

use crate::chapters::split_into_chapters;
use crate::config::Config;
use crate::models::{
    normalize_mode, AudiobookDetail, GenerateAudiobookRequest, GenerateAudiobookResponse,
};
use crate::repo::ChapterRetryInfo;
use crate::sidecar::{self, CreatePodcastRequest};
use crate::{db, repo};

use std::collections::HashSet;
use std::sync::{Mutex, OnceLock};

/// Chapter episodes queued or generating in THIS process.
///
/// The generation loop runs in a detached task, so the DB alone cannot tell
/// "still queued" from "orphaned by a restart". Every chapter is claimed here
/// before it is queued and released after its result (or error) is persisted.
/// Retry/resume skip claimed chapters, so a double click never pays for the
/// same chapter twice, while chapters orphaned by a restart (empty set after
/// boot) become resumable.
fn in_flight() -> &'static Mutex<HashSet<String>> {
    static IN_FLIGHT: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    IN_FLIGHT.get_or_init(|| Mutex::new(HashSet::new()))
}

/// Claim a chapter for generation; false when it is already queued/running.
fn claim(episode_full_id: &str) -> bool {
    in_flight()
        .lock()
        .map(|mut set| set.insert(episode_full_id.to_string()))
        .unwrap_or(false)
}

fn release(episode_full_id: &str) {
    if let Ok(mut set) = in_flight().lock() {
        set.remove(episode_full_id);
    }
}

/// One chapter's sidecar call, ready to run.
struct ChapterJob {
    episode_full_id: String,
    request: CreatePodcastRequest,
}

/// Output directory of a chapter episode (`<data>/podcasts/episodes/<id>`).
fn episode_output_dir(data_folder: &str, ep_id_part: &str) -> String {
    format!("{}/podcasts/episodes/{}", data_folder.trim_end_matches('/'), ep_id_part)
}

/// Rebuild a chapter's sidecar request from its stored inputs (retry/resume).
fn job_from_stored(episode_full_id: &str, info: ChapterRetryInfo, data_folder: &str) -> ChapterJob {
    let ep_id_part = episode_full_id
        .strip_prefix("episode:")
        .unwrap_or(episode_full_id)
        .to_string();
    ChapterJob {
        episode_full_id: episode_full_id.to_string(),
        request: CreatePodcastRequest {
            content: info.content.unwrap_or_default(),
            briefing: info.briefing.unwrap_or_default(),
            episode_name: ep_id_part.clone(),
            output_dir: episode_output_dir(data_folder, &ep_id_part),
            speaker_config: info
                .speaker_profile_name
                .unwrap_or_else(|| "book_navigator_mentor".into()),
            episode_profile: info
                .episode_profile_name
                .unwrap_or_else(|| "book_navigator".into()),
            // Rows created before migration 33 have no mode: they were commentary.
            mode: normalize_mode(info.mode.as_deref())
                .unwrap_or(crate::models::MODE_COMMENTARY)
                .to_string(),
            chapter_title: info.name.unwrap_or_default(),
        },
    }
}

/// Run already-claimed chapter jobs one after another, persisting each result
/// or error, and release each claim once its outcome is stored. Sequential on
/// purpose: chapters share LLM/TTS rate limits, and the order matches reading
/// order so the first chapters become playable first.
fn spawn_chapter_jobs(sidecar_addr: String, jobs: Vec<ChapterJob>) {
    tokio::spawn(async move {
        let Some(db) = db::get() else {
            for job in &jobs {
                release(&job.episode_full_id);
            }
            return;
        };
        for job in jobs {
            let id = job.episode_full_id.clone();
            match sidecar::create_podcast(&sidecar_addr, job.request).await {
                Ok(resp) => {
                    if let Err(e) = repo::set_episode_result(
                        db,
                        &id,
                        &resp.final_output_file_path,
                        &resp.transcript_json,
                        &resp.outline_json,
                    )
                    .await
                    {
                        eprintln!("failed to save chapter result {id}: {e}");
                    }
                }
                Err(e) => {
                    eprintln!("chapter generation failed {id}: {e}");
                    if let Err(persist_err) = repo::set_episode_error(db, &id, &e.to_string()).await {
                        eprintln!("failed to record chapter error {id}: {persist_err}");
                    }
                }
            }
            release(&id);
        }
    });
}

fn conflict(msg: &str) -> Response {
    Response::new(reinhardt::StatusCode::CONFLICT)
        .with_json(&json!({ "error": msg }))
        .unwrap_or_else(|_| Response::new(reinhardt::StatusCode::CONFLICT))
}

/// Build a 500 JSON response from any displayable error.
fn server_error(msg: impl std::fmt::Display) -> Response {
    eprintln!("gateway error: {msg}");
    Response::internal_server_error()
        .with_json(&json!({ "error": msg.to_string() }))
        .unwrap_or_else(|_| Response::internal_server_error())
}

fn require_db() -> Result<&'static surrealdb::Surreal<surrealdb::engine::any::Any>, Response> {
    db::get().ok_or_else(|| server_error("database not initialized"))
}

/// Percent-decode a path parameter. Clients (the frontend included) URL-encode
/// record ids ("audiobook%3Axyz"); the router hands the segment through raw,
/// so without this every encoded id 404s. Invalid escapes pass through as-is.
fn decode_id(raw: &str) -> String {
    let bytes = raw.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            if let Some(hex) = bytes.get(i + 1..i + 3) {
                if let Ok(value) =
                    u8::from_str_radix(std::str::from_utf8(hex).unwrap_or(""), 16)
                {
                    out.push(value);
                    i += 3;
                    continue;
                }
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8(out).unwrap_or_else(|_| raw.to_string())
}

#[get("/health")]
pub async fn health() -> ViewResult<Response> {
    Response::ok()
        .with_json(&json!({"status": "ok", "service": "noteboogie-gateway"}))
        .map_err(Into::into)
}

#[get("/audiobooks")]
pub async fn list_audiobooks() -> ViewResult<Response> {
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    match repo::list_audiobooks(db).await {
        Ok(rows) => Response::ok().with_json(&rows).map_err(Into::into),
        Err(e) => Ok(server_error(e)),
    }
}

#[get("/audiobooks/{id}")]
pub async fn get_audiobook(Path(id): Path<String>) -> ViewResult<Response> {
    let id = decode_id(&id);
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    let audiobook = match repo::get_audiobook(db, &id).await {
        Ok(Some(a)) => a,
        Ok(None) => {
            return Response::not_found()
                .with_json(&json!({"error": "audiobook not found"}))
                .map_err(Into::into)
        }
        Err(e) => return Ok(server_error(e)),
    };
    let chapters = match repo::get_chapters(db, &id).await {
        Ok(c) => c,
        Err(e) => return Ok(server_error(e)),
    };
    let detail = AudiobookDetail { audiobook, chapters };
    Response::ok().with_json(&detail).map_err(Into::into)
}

#[delete("/audiobooks/{id}")]
pub async fn delete_audiobook(Path(id): Path<String>) -> ViewResult<Response> {
    let id = decode_id(&id);
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    match repo::delete_audiobook(db, &id).await {
        Ok(audio_files) => {
            // Best-effort on-disk cleanup of generated mp3s. Stored paths are
            // relative to PODCASTS_FOLDER since #1030; tolerate legacy
            // absolute values from pre-migration rows.
            let podcasts_root = format!(
                "{}/podcasts",
                Config::from_env().data_folder.trim_end_matches('/')
            );
            for f in audio_files {
                let path = f.strip_prefix("file://").unwrap_or(&f);
                let resolved = if path.starts_with('/') {
                    path.to_string()
                } else {
                    format!("{podcasts_root}/{path}")
                };
                let _ = std::fs::remove_file(resolved);
            }
            Response::ok()
                .with_json(&json!({"message": "deleted", "id": id}))
                .map_err(Into::into)
        }
        Err(e) => Ok(server_error(e)),
    }
}

/// Figures of the book behind an audiobook, ordered by page — powers the
/// frontend figure gallery (grouped client-side by chapter_index).
#[get("/audiobooks/{id}/figures")]
pub async fn get_audiobook_figures(Path(id): Path<String>) -> ViewResult<Response> {
    let id = decode_id(&id);
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    let audiobook = match repo::get_audiobook(db, &id).await {
        Ok(Some(a)) => a,
        Ok(None) => {
            return Response::not_found()
                .with_json(&json!({"error": "audiobook not found"}))
                .map_err(Into::into)
        }
        Err(e) => return Ok(server_error(e)),
    };
    let Some(source_id) = audiobook.source_id else {
        return Response::ok().with_json(&Vec::<crate::models::BookFigure>::new()).map_err(Into::into);
    };
    match repo::get_figures_for_source(db, &source_id).await {
        Ok(figures) => Response::ok().with_json(&figures).map_err(Into::into),
        Err(e) => Ok(server_error(e)),
    }
}

/// Serve one figure's image bytes. The path comes from the DB record (written
/// by the ingest pipeline), never from the request — no traversal surface.
#[get("/figures/{id}/image")]
pub async fn get_figure_image(Path(id): Path<String>) -> ViewResult<Response> {
    let id = decode_id(&id);
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    let path = match repo::get_figure_path(db, &id).await {
        Ok(Some(p)) => p,
        Ok(None) => {
            return Response::not_found()
                .with_json(&json!({"error": "figure not found"}))
                .map_err(Into::into)
        }
        Err(e) => return Ok(server_error(e)),
    };
    match std::fs::read(&path) {
        Ok(bytes) => {
            let content_type = if path.ends_with(".jpg") || path.ends_with(".jpeg") {
                "image/jpeg"
            } else {
                "image/png"
            };
            Response::ok()
                .with_body(bytes)
                .try_with_header("content-type", content_type)
                .map_err(Into::into)
        }
        Err(read_err) => {
            // Containerized gateway: the DB may hold a host-absolute path from
            // an on-host ingest. Retry inside this process's DATA_FOLDER.
            let data_folder = Config::from_env().data_folder;
            if let Some(remapped) = repo::remap_into_data_folder(&path, &data_folder) {
                if let Ok(bytes) = std::fs::read(&remapped) {
                    let content_type = if remapped.ends_with(".jpg") || remapped.ends_with(".jpeg")
                    {
                        "image/jpeg"
                    } else {
                        "image/png"
                    };
                    return Response::ok()
                        .with_body(bytes)
                        .try_with_header("content-type", content_type)
                        .map_err(Into::into);
                }
            }
            eprintln!("figure image read failed {path}: {read_err}");
            Response::not_found()
                .with_json(&json!({"error": "image file missing"}))
                .map_err(Into::into)
        }
    }
}

/// Re-run one failed (or stuck) chapter's generation using its stored inputs.
///
/// 409 when the chapter is already queued or generating in this process —
/// re-running it would pay for the same chapter twice.
#[post("/chapters/{id}/retry")]
pub async fn retry_chapter(Path(id): Path<String>) -> ViewResult<Response> {
    let id = decode_id(&id);
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    let info = match repo::get_chapter_retry_info(db, &id).await {
        Ok(Some(info)) => info,
        Ok(None) => {
            return Response::not_found()
                .with_json(&json!({"error": "chapter episode not found"}))
                .map_err(Into::into)
        }
        Err(e) => return Ok(server_error(e)),
    };
    if !claim(&id) {
        return Ok(conflict("chapter is already queued or generating"));
    }
    if let Err(e) = repo::clear_episode_error(db, &id).await {
        release(&id);
        return Ok(server_error(e));
    }

    let cfg = Config::from_env();
    let job = job_from_stored(&id, info, &cfg.data_folder);
    spawn_chapter_jobs(cfg.sidecar_addr.clone(), vec![job]);

    Response::ok()
        .with_json(&json!({"status": "processing", "id": id}))
        .map_err(Into::into)
}

/// Resume an audiobook: queue every chapter that still has no audio —
/// failed ones and ones orphaned when the gateway stopped mid-generation —
/// in reading order. Chapters already queued/generating are left alone.
#[post("/audiobooks/{id}/resume")]
pub async fn resume_audiobook(Path(id): Path<String>) -> ViewResult<Response> {
    let id = decode_id(&id);
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    match repo::get_audiobook(db, &id).await {
        Ok(Some(_)) => {}
        Ok(None) => {
            return Response::not_found()
                .with_json(&json!({"error": "audiobook not found"}))
                .map_err(Into::into)
        }
        Err(e) => return Ok(server_error(e)),
    }
    let unfinished = match repo::get_unfinished_chapters(db, &id).await {
        Ok(rows) => rows,
        Err(e) => return Ok(server_error(e)),
    };

    let cfg = Config::from_env();
    let mut jobs: Vec<ChapterJob> = Vec::new();
    let mut already_running = 0usize;
    for info in unfinished {
        let Some(chapter_id) = info.id.clone() else { continue };
        if !claim(&chapter_id) {
            already_running += 1;
            continue;
        }
        if let Err(e) = repo::clear_episode_error(db, &chapter_id).await {
            release(&chapter_id);
            for job in &jobs {
                release(&job.episode_full_id);
            }
            return Ok(server_error(e));
        }
        jobs.push(job_from_stored(&chapter_id, info, &cfg.data_folder));
    }

    let queued = jobs.len();
    if queued > 0 {
        spawn_chapter_jobs(cfg.sidecar_addr.clone(), jobs);
    }
    let status = if queued > 0 {
        "processing"
    } else if already_running > 0 {
        "already_running"
    } else {
        "complete"
    };
    Response::ok()
        .with_json(&json!({
            "status": status,
            "id": id,
            "queued": queued,
            "already_running": already_running,
        }))
        .map_err(Into::into)
}

#[post("/audiobooks/generate")]
pub async fn generate_audiobook(
    Json(req): Json<GenerateAudiobookRequest>,
) -> ViewResult<Response> {
    let db = match require_db() {
        Ok(db) => db,
        Err(r) => return Ok(r),
    };
    let cfg = Config::from_env();
    let mode = match normalize_mode(req.mode.as_deref()) {
        Ok(m) => m,
        Err(msg) => {
            return Response::bad_request()
                .with_json(&json!({ "error": msg }))
                .map_err(Into::into)
        }
    };

    // 1. Resolve content + fallback chapter title.
    let (content, fallback_title) = match (&req.source_id, &req.content) {
        (Some(sid), _) => match repo::get_source_lite(db, sid).await {
            Ok(Some(s)) => (
                s.full_text.unwrap_or_default(),
                s.title.unwrap_or_else(|| req.audiobook_name.clone()),
            ),
            Ok(None) => {
                return Response::not_found()
                    .with_json(&json!({"error": "source not found"}))
                    .map_err(Into::into)
            }
            Err(e) => return Ok(server_error(e)),
        },
        (None, Some(c)) => (c.clone(), req.audiobook_name.clone()),
        (None, None) => {
            return Response::bad_request()
                .with_json(&json!({"error": "source_id or content is required"}))
                .map_err(Into::into)
        }
    };

    // 2. Validate + snapshot profiles.
    let ep_profile = match repo::get_episode_profile_lite(db, &req.episode_profile).await {
        Ok(Some(p)) => p,
        Ok(None) => {
            return Response::bad_request()
                .with_json(&json!({"error": format!("episode profile '{}' not found", req.episode_profile)}))
                .map_err(Into::into)
        }
        Err(e) => return Ok(server_error(e)),
    };
    match repo::speaker_profile_exists(db, &req.speaker_profile).await {
        Ok(true) => {}
        Ok(false) => {
            return Response::bad_request()
                .with_json(&json!({"error": format!("speaker profile '{}' not found", req.speaker_profile)}))
                .map_err(Into::into)
        }
        Err(e) => return Ok(server_error(e)),
    }

    let base_briefing = {
        let mut b = ep_profile.default_briefing.clone().unwrap_or_default();
        if let Some(suffix) = &req.briefing_suffix {
            b.push_str("\n\n");
            b.push_str(suffix);
        }
        b
    };
    let ep_snapshot = serde_json::to_value(&ep_profile).unwrap_or(json!({"name": req.episode_profile}));
    let sp_snapshot = json!({ "name": req.speaker_profile });

    // 3. Split into chapters (capped).
    let mut chapters = split_into_chapters(&content, &fallback_title);
    if let Some(max) = req.max_chapters {
        chapters.truncate(max.max(1));
    }
    let chapter_count = chapters.len();

    // 4. Create parent audiobook.
    let ab_id_part = uuid::Uuid::new_v4().simple().to_string();
    let audiobook_full_id = match repo::create_audiobook(
        db,
        &ab_id_part,
        &req.audiobook_name,
        req.source_id.as_deref(),
        &base_briefing,
        chapter_count as i64,
        mode,
    )
    .await
    {
        Ok(id) => id,
        Err(e) => return Ok(server_error(e)),
    };

    // 5. Create chapter episodes (pending) and collect generation jobs.
    let mut jobs: Vec<ChapterJob> = Vec::with_capacity(chapter_count);
    for (idx, ch) in chapters.iter().enumerate() {
        let ep_id_part = uuid::Uuid::new_v4().simple().to_string();
        // 章タイトルが既に「第N章…」で始まるなら二重前置しない（注入見出しの本で
        // 「第2章：第1章 …」になるのを防ぐ）。先頭章(idx 0)は前付け扱いで「序章」。
        let title_has_marker = {
            let t = ch.title.trim_start();
            t.starts_with('第')
                && t.chars().nth(1).is_some_and(|c| {
                    c.is_ascii_digit()
                        || ('０'..='９').contains(&c)
                        || "一二三四五六七八九十百".contains(c)
                })
        };
        let ep_name = if title_has_marker {
            ch.title.clone()
        } else if idx == 0 {
            format!("序章 {}", ch.title)
        } else {
            format!("第{}章 {}", idx, ch.title)
        };
        let chapter_briefing = format!("この章のタイトル：{}\n\n{}", ch.title, base_briefing);
        let episode_full_id = match repo::create_chapter_episode(
            db,
            &ep_id_part,
            &ab_id_part,
            &ep_name,
            &ep_snapshot,
            &sp_snapshot,
            &chapter_briefing,
            &ch.body,
            idx as i64,
            &ch.title,
        )
        .await
        {
            Ok(id) => id,
            Err(e) => {
                for job in &jobs {
                    release(&job.episode_full_id);
                }
                return Ok(server_error(e));
            }
        };
        // Claimed up front: a resume issued while this book is still queued
        // must not start a second run of the same chapters.
        claim(&episode_full_id);
        jobs.push(ChapterJob {
            request: CreatePodcastRequest {
                content: ch.body.clone(),
                briefing: chapter_briefing,
                episode_name: ep_id_part.clone(),
                output_dir: episode_output_dir(&cfg.data_folder, &ep_id_part),
                speaker_config: req.speaker_profile.clone(),
                episode_profile: req.episode_profile.clone(),
                mode: mode.to_string(),
                chapter_title: ep_name.clone(),
            },
            episode_full_id,
        });
    }

    // 6. Spawn best-effort background generation (calls the Python sidecar per chapter).
    spawn_chapter_jobs(cfg.sidecar_addr.clone(), jobs);

    let body = GenerateAudiobookResponse {
        audiobook_id: audiobook_full_id,
        audiobook_name: req.audiobook_name,
        chapter_count,
        status: "processing".to_string(),
    };
    Response::created().with_json(&body).map_err(Into::into)
}


#[cfg(test)]
mod tests {
    use super::decode_id;

    #[test]
    fn decodes_percent_escapes() {
        assert_eq!(decode_id("audiobook%3Aabc"), "audiobook:abc");
        assert_eq!(decode_id("episode%3Ax%2Fy"), "episode:x/y");
        // Already-decoded ids pass through untouched.
        assert_eq!(decode_id("audiobook:abc"), "audiobook:abc");
        // Invalid/truncated escapes degrade gracefully.
        assert_eq!(decode_id("abc%GZdef"), "abc%GZdef");
        assert_eq!(decode_id("abc%2"), "abc%2");
        assert_eq!(decode_id("%E3%81%82"), "あ");
    }
}
