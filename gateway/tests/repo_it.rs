//! Integration tests for the repository layer against an in-memory SurrealDB.
//! Hermetic: each test gets its own isolated `mem://` database, no Docker needed.

use gateway::db::connect_mem;
use gateway::repo;
use serde_json::json;

#[tokio::test]
async fn create_and_list_audiobook() {
    let db = connect_mem().await;
    let id = repo::create_audiobook(&db, "ab1", "My Book", Some("source:s1"), "brief", 2, "commentary")
        .await
        .unwrap();
    assert_eq!(id, "audiobook:ab1");

    let rows = repo::list_audiobooks(&db).await.unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].id.as_deref(), Some("audiobook:ab1"));
    assert_eq!(rows[0].name.as_deref(), Some("My Book"));
    assert_eq!(rows[0].chapter_count, Some(2));
    assert_eq!(rows[0].source_id.as_deref(), Some("source:s1"));
}

#[tokio::test]
async fn get_audiobook_some_and_none() {
    let db = connect_mem().await;
    repo::create_audiobook(&db, "abx", "X", None, "b", 0, "commentary")
        .await
        .unwrap();

    let found = repo::get_audiobook(&db, "audiobook:abx").await.unwrap();
    assert!(found.is_some());
    assert_eq!(found.unwrap().name.as_deref(), Some("X"));

    let missing = repo::get_audiobook(&db, "audiobook:nope").await.unwrap();
    assert!(missing.is_none());
}

#[tokio::test]
async fn chapters_are_returned_in_index_order() {
    let db = connect_mem().await;
    repo::create_audiobook(&db, "abc", "Book", None, "b", 3, "commentary")
        .await
        .unwrap();
    let ep = json!({"name": "book_navigator"});
    let sp = json!({"name": "book_navigator_mentor"});
    // Insert out of order to prove ORDER BY chapter_index.
    for (part, idx, title) in [("e2", 2, "Third"), ("e0", 0, "First"), ("e1", 1, "Second")] {
        repo::create_chapter_episode(
            &db, part, "abc", &format!("第{}章：{}", idx + 1, title), &ep, &sp, "brief",
            "body text", idx, title,
        )
        .await
        .unwrap();
    }

    let chapters = repo::get_chapters(&db, "audiobook:abc").await.unwrap();
    let indices: Vec<i64> = chapters.iter().map(|c| c.chapter_index.unwrap()).collect();
    assert_eq!(indices, vec![0, 1, 2]);
    assert_eq!(chapters[0].chapter_title.as_deref(), Some("First"));
    assert!(chapters.iter().all(|c| c.audio_file.is_none()));
}

#[tokio::test]
async fn set_episode_result_records_audio_and_json() {
    let db = connect_mem().await;
    repo::create_audiobook(&db, "abr", "Book", None, "b", 1, "commentary")
        .await
        .unwrap();
    let ep = json!({"name": "book_navigator"});
    let sp = json!({"name": "book_navigator_mentor"});
    let eid = repo::create_chapter_episode(
        &db, "er0", "abr", "第1章：Intro", &ep, &sp, "brief", "body", 0, "Intro",
    )
    .await
    .unwrap();

    repo::set_episode_result(
        &db,
        &eid,
        "/tmp/data/podcasts/episodes/er0/audio/ch0.mp3",
        r#"{"transcript":[{"speaker":"Mentor","dialogue":"hi"}]}"#,
        r#"{"segments":[]}"#,
    )
    .await
    .unwrap();

    let chapters = repo::get_chapters(&db, "audiobook:abr").await.unwrap();
    assert_eq!(chapters.len(), 1);
    // Stored relative to PODCASTS_FOLDER (#1030) so the API can serve it.
    assert_eq!(
        chapters[0].audio_file.as_deref(),
        Some("episodes/er0/audio/ch0.mp3")
    );
}

#[tokio::test]
async fn delete_audiobook_cascades_and_returns_audio_paths() {
    let db = connect_mem().await;
    repo::create_audiobook(&db, "abd", "Book", None, "b", 2, "commentary")
        .await
        .unwrap();
    let ep = json!({"name": "book_navigator"});
    let sp = json!({"name": "book_navigator_mentor"});
    let e0 = repo::create_chapter_episode(&db, "ed0", "abd", "c0", &ep, &sp, "b", "x", 0, "C0")
        .await
        .unwrap();
    repo::create_chapter_episode(&db, "ed1", "abd", "c1", &ep, &sp, "b", "y", 1, "C1")
        .await
        .unwrap();
    repo::set_episode_result(&db, &e0, "/tmp/data/podcasts/episodes/ed0/c0.mp3", "null", "null")
        .await
        .unwrap();

    let removed_files = repo::delete_audiobook(&db, "audiobook:abd").await.unwrap();
    assert_eq!(removed_files, vec!["episodes/ed0/c0.mp3".to_string()]);

    // Audiobook + all chapters are gone.
    assert!(repo::get_audiobook(&db, "audiobook:abd").await.unwrap().is_none());
    assert!(repo::get_chapters(&db, "audiobook:abd").await.unwrap().is_empty());
}

#[tokio::test]
async fn episode_profile_lite_and_speaker_existence() {
    let db = connect_mem().await;
    db.query(
        "CREATE type::thing('episode_profile','book_navigator') SET \
         name='book_navigator', num_segments=3, default_briefing='メンター' RETURN NONE;\
         CREATE type::thing('speaker_profile','book_navigator_mentor') SET \
         name='book_navigator_mentor' RETURN NONE;",
    )
    .await
    .unwrap()
    .check()
    .unwrap();

    let p = repo::get_episode_profile_lite(&db, "book_navigator")
        .await
        .unwrap()
        .expect("profile exists");
    assert_eq!(p.name, "book_navigator");
    assert_eq!(p.num_segments, Some(3));
    assert_eq!(p.default_briefing.as_deref(), Some("メンター"));

    assert!(repo::get_episode_profile_lite(&db, "missing").await.unwrap().is_none());
    assert!(repo::speaker_profile_exists(&db, "book_navigator_mentor").await.unwrap());
    assert!(!repo::speaker_profile_exists(&db, "nope").await.unwrap());
}

#[tokio::test]
async fn source_lite_reads_full_text_and_title() {
    let db = connect_mem().await;
    db.query(
        "CREATE type::thing('source','s1') SET full_text='# 第一章\\n本文', title='テスト本' RETURN NONE",
    )
    .await
    .unwrap()
    .check()
    .unwrap();

    let s = repo::get_source_lite(&db, "source:s1")
        .await
        .unwrap()
        .expect("source exists");
    assert!(s.full_text.unwrap().contains("第一章"));
    assert_eq!(s.title.as_deref(), Some("テスト本"));

    assert!(repo::get_source_lite(&db, "source:missing").await.unwrap().is_none());
}

#[tokio::test]
async fn figures_are_listed_by_page_and_path_is_fetchable() {
    let db = connect_mem().await;
    db.query(
        "CREATE type::thing('book_figure','g2') SET source = type::thing('source','s9'), \
         page = 20, chapter_index = 3, path = '/imgs/late.png', kind = 'figure', caption = '後' RETURN NONE; \
         CREATE type::thing('book_figure','g1') SET source = type::thing('source','s9'), \
         page = 5, chapter_index = NONE, path = '/imgs/early.png', kind = 'full_page', caption = NONE RETURN NONE; \
         CREATE type::thing('book_figure','other') SET source = type::thing('source','other'), \
         page = 1, path = '/imgs/other.png', kind = 'figure' RETURN NONE;",
    )
    .await
    .unwrap()
    .check()
    .unwrap();

    let figures = repo::get_figures_for_source(&db, "source:s9").await.unwrap();
    assert_eq!(figures.len(), 2, "only the requested source's figures");
    assert_eq!(figures[0].page, Some(5), "ordered by page ascending");
    assert_eq!(figures[0].chapter_index, None);
    assert_eq!(figures[0].kind.as_deref(), Some("full_page"));
    assert_eq!(figures[1].page, Some(20));
    assert_eq!(figures[1].caption.as_deref(), Some("後"));

    // Path lookup (not exposed in the list payload).
    let path = repo::get_figure_path(&db, "book_figure:g1").await.unwrap();
    assert_eq!(path.as_deref(), Some("/imgs/early.png"));
    let missing = repo::get_figure_path(&db, "book_figure:nope").await.unwrap();
    assert!(missing.is_none());
}

#[tokio::test]
async fn figures_empty_for_unknown_source() {
    let db = connect_mem().await;
    let figures = repo::get_figures_for_source(&db, "source:none").await.unwrap();
    assert!(figures.is_empty());
}

#[tokio::test]
async fn set_episode_result_wraps_invalid_json_as_null() {
    let db = connect_mem().await;
    repo::create_audiobook(&db, "abj", "B", None, "b", 1, "commentary").await.unwrap();
    let ep = json!({"name": "p"});
    let eid = repo::create_chapter_episode(&db, "ej0", "abj", "c", &ep, &ep, "b", "x", 0, "C")
        .await
        .unwrap();
    // Invalid JSON payloads must not fail the write; they become NULL.
    repo::set_episode_result(&db, &eid, "/tmp/data/podcasts/e/a.mp3", "not json{", "]also bad")
        .await
        .unwrap();
    let chapters = repo::get_chapters(&db, "audiobook:abj").await.unwrap();
    assert_eq!(chapters[0].audio_file.as_deref(), Some("e/a.mp3"));
}

#[tokio::test]
async fn audiobook_mode_roundtrips_and_reaches_retry_info() {
    let db = connect_mem().await;
    repo::create_audiobook(&db, "abn", "Narrated", None, "b", 1, "narration")
        .await
        .unwrap();
    let found = repo::get_audiobook(&db, "audiobook:abn").await.unwrap().unwrap();
    assert_eq!(found.mode.as_deref(), Some("narration"));

    let ep = json!({"name": "book_navigator"});
    let sp = json!({"name": "book_navigator_mentor"});
    let eid = repo::create_chapter_episode(
        &db, "en0", "abn", "第1章 はじめに", &ep, &sp, "brief", "本文", 0, "はじめに",
    )
    .await
    .unwrap();
    let info = repo::get_chapter_retry_info(&db, &eid).await.unwrap().unwrap();
    assert_eq!(info.mode.as_deref(), Some("narration"));
    assert_eq!(info.name.as_deref(), Some("第1章 はじめに"));
    assert_eq!(info.id.as_deref(), Some("episode:en0"));
    assert_eq!(info.speaker_profile_name.as_deref(), Some("book_navigator_mentor"));
}

#[tokio::test]
async fn unfinished_chapters_are_the_audio_less_ones_in_order() {
    let db = connect_mem().await;
    repo::create_audiobook(&db, "abu", "Book", None, "b", 3, "commentary")
        .await
        .unwrap();
    let p = json!({"name": "p"});
    let e2 = repo::create_chapter_episode(&db, "eu2", "abu", "c2", &p, &p, "b", "x", 2, "C2")
        .await
        .unwrap();
    let e0 = repo::create_chapter_episode(&db, "eu0", "abu", "c0", &p, &p, "b", "x", 0, "C0")
        .await
        .unwrap();
    let e1 = repo::create_chapter_episode(&db, "eu1", "abu", "c1", &p, &p, "b", "x", 1, "C1")
        .await
        .unwrap();
    // Chapter 1 finished; chapter 2 failed earlier; chapter 0 never ran.
    repo::set_episode_result(&db, &e1, "/d/podcasts/e/a.mp3", "[]", "{}")
        .await
        .unwrap();
    repo::set_episode_error(&db, &e2, "boom").await.unwrap();

    let pending = repo::get_unfinished_chapters(&db, "audiobook:abu").await.unwrap();
    let ids: Vec<_> = pending.iter().filter_map(|c| c.id.clone()).collect();
    assert_eq!(ids, vec![e0, e2]);
    assert!(repo::get_unfinished_chapters(&db, "audiobook:none")
        .await
        .unwrap()
        .is_empty());
}
