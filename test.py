import random
from ytmusicapi import YTMusic

# Initialize unauthenticated (no login or API key required)
yt = YTMusic()


def find_song_id(query: str) -> dict | None:
    """Helper to convert a song title/artist string into a YouTube Music videoId."""
    results = yt.search(query, filter="songs", limit=1)
    if not results:
        return None
    track = results[0]
    return {
        "videoId": track["videoId"],
        "title": track["title"],
        "artist": track["artists"][0]["name"]
        if track.get("artists")
        else "Unknown",
    }


def get_hybrid_recommendations(
    current_song_id: str,
    history_song_ids: list[str],
    already_recommended_ids: list[str] = None,
    count: int = 3,
) -> list[dict]:
    """Recommends songs blending the current track (immediate vibe) and local history (overall taste),

    while strictly excluding played or previously recommended songs.
    """
    if already_recommended_ids is None:
        already_recommended_ids = []

    # 1. Fetch "Up Next" radio for the currently playing song (20 candidates)
    current_watch = yt.get_watch_playlist(videoId=current_song_id, limit=20)
    current_tracks = current_watch.get("tracks", [])

    # 2. Fetch "Up Next" radio for a song from local listening history (20 candidates)
    history_tracks = []
    if history_song_ids:
        # Pick one of the last 3 played songs to keep taste fresh
        seed_history_id = random.choice(history_song_ids[-3:])
        history_watch = yt.get_watch_playlist(videoId=seed_history_id, limit=20)
        history_tracks = history_watch.get("tracks", [])

    # 3. Build a strict exclusion set so nothing ever loops
    blocked_ids = set(
        [current_song_id] + history_song_ids + already_recommended_ids
    )

    # 4. Interleave candidates: 2 from current song vibe, 1 from history taste
    candidate_pool = []
    max_len = max(len(current_tracks), len(history_tracks))
    for i in range(max_len):
        if i < len(current_tracks):
            candidate_pool.append(("Current Vibe", current_tracks[i]))
        # Inject a history-based pick every 2 current-vibe tracks
        if i % 2 == 1 and (i // 2) < len(history_tracks):
            candidate_pool.append(
                ("History Taste", history_tracks[i // 2])
            )

    # 5. Filter and select the top N unique recommendations
    recommendations = []
    seen_artists = set()

    for source_tag, track in candidate_pool:
        vid = track.get("videoId")
        if not vid or vid in blocked_ids:
            continue

        artist_name = (
            track["artists"][0]["name"] if track.get("artists") else "Unknown"
        )

        # Optional: Avoid recommending the exact same artist twice in one batch of 3
        if artist_name in seen_artists and len(candidate_pool) > 10:
            continue

        blocked_ids.add(vid)
        seen_artists.add(artist_name)

        recommendations.append({
            "videoId": vid,
            "title": track["title"],
            "artist": artist_name,
            "matched_via": source_tag,
            "thumbnail": track["thumbnail"][-1]["url"]
            if track.get("thumbnail")
            else None,
        })

        if len(recommendations) == count:
            break

    return recommendations


# ==========================================
# TEST RUN (Simulated Session)
# ==========================================
if __name__ == "__main__":
    print("Resolving test tracks on YouTube Music...\n")

    # Simulate a user's past listening history stored locally in your app
    past_queries = [
        "Oh Come all Ye Faithful",
        "Fly me to the Moon",
        "All I Want for Christmas Is You",
    ]
    local_history = []
    for q in past_queries:
        song = find_song_id(q)
        if song:
            local_history.append(song)
            print(f"[History] {song['title']} - {song['artist']}")

    # Simulate the song currently playing
    current_song = find_song_id("Silent Night")
    print(
        f"\n[Now Playing] {current_song['title']} - {current_song['artist']}\n"
    )

    history_ids = [s["videoId"] for s in local_history]
    session_recommended_ids = []

    # Round 1 Recommendations
    print("--- Round 1 Recommendations ---")
    recs_1 = get_hybrid_recommendations(
        current_song["videoId"], history_ids, session_recommended_ids
    )
    for idx, r in enumerate(recs_1, 1):
        print(
            f"{idx}. {r['title']} — {r['artist']}  [{r['matched_via']}] (ID: {r['videoId']})"
        )
        session_recommended_ids.append(r["videoId"])

    # Round 2 Recommendations (Simulating user asks for 3 more without changing song)
    print("\n--- Round 2 Recommendations (Zero Repeats) ---")
    recs_2 = get_hybrid_recommendations(
        current_song["videoId"], history_ids, session_recommended_ids
    )
    for idx, r in enumerate(recs_2, 1):
        print(
            f"{idx}. {r['title']} — {r['artist']}  [{r['matched_via']}] (ID: {r['videoId']})"
        )
