"""Find and personalize songs released on today's month and day."""

import datetime
from difflib import SequenceMatcher
import json
import logging
import re
import unicodedata
from zoneinfo import ZoneInfo

import requests
from ytmusicapi import YTMusic

from core import history_db

logger = logging.getLogger(__name__)

WDQS_ENDPOINT = "https://query.wikidata.org/sparql"
WIKIDATA_API_ENDPOINT = "https://www.wikidata.org/w/api.php"
_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_WIKIDATA_ID_RE = re.compile(r"^Q\d+$", re.IGNORECASE)


def _normalized_text(value):
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(character for character in text if not unicodedata.combining(character))
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def _is_wikidata_id(value):
    return bool(_WIKIDATA_ID_RE.fullmatch(str(value or "").strip()))


def _text_similarity(left, right):
    left = _normalized_text(left)
    right = _normalized_text(right)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left in right or right in left:
        return 0.9
    sequence_similarity = SequenceMatcher(None, left, right, autojunk=False).ratio()
    left_words = set(left.split())
    right_words = set(right.split())
    if len(left_words) == len(right_words) == 1:
        return sequence_similarity
    word_similarity = len(left_words & right_words) / len(left_words | right_words)
    return (sequence_similarity + word_similarity) / 2


def _matching_preference_weight(value, preferences):
    normalized_value = _normalized_text(value)
    if not normalized_value:
        return 0
    weights = []
    for preferred, weight in preferences.items():
        similarity = _text_similarity(normalized_value, preferred)
        if similarity >= 0.6:
            weights.append(weight * similarity)
    return max(weights, default=0)


def _target_date(target_date, tz_name):
    tz = ZoneInfo(tz_name)
    if target_date is None:
        return datetime.datetime.now(tz).date()
    if isinstance(target_date, datetime.datetime):
        return target_date.astimezone(tz).date() if target_date.tzinfo else target_date.date()
    if isinstance(target_date, datetime.date):
        return target_date
    if isinstance(target_date, str):
        return datetime.date.fromisoformat(target_date.strip())
    raise TypeError("target_date must be a date, datetime, ISO YYYY-MM-DD str, or None")


def _resolve_missing_song_labels(tracks, timeout):
    unresolved_qids = sorted({
        track["song_qid"]
        for track in tracks
        if _is_wikidata_id(track["title"])
    })
    if not unresolved_qids:
        return

    logger.info(
        "Song of the Day debug: resolving Wikidata IDs returned as songLabel: %s",
        ", ".join(unresolved_qids),
    )
    response = requests.get(
        WIKIDATA_API_ENDPOINT,
        params={
            "action": "wbgetentities",
            "ids": "|".join(unresolved_qids),
            "props": "labels",
            "format": "json",
        },
        headers={"User-Agent": "Musicify/1.0 (Song of the Day)"},
        timeout=timeout,
    )
    response.raise_for_status()
    entities = response.json().get("entities", {})
    for track in tracks:
        if not _is_wikidata_id(track["title"]):
            continue
        labels = entities.get(track["song_qid"], {}).get("labels", {})
        label = (
            labels.get("en", {}).get("value")
            or labels.get("mul", {}).get("value")
            or next(
                (entry.get("value") for entry in labels.values() if entry.get("value")),
                "",
            )
        )
        if label:
            track["title"] = label
            logger.info(
                "Song of the Day debug: resolved %s to songLabel %r",
                track["song_qid"],
                label,
            )
        else:
            logger.warning(
                "Song of the Day debug: Wikidata has no display label for %s",
                track["song_qid"],
            )


def fetch_songs_by_month_day(
    target_date: datetime.date | datetime.datetime | str | None = None,
    *,
    tz_name: str = "Asia/Kolkata",
    limit: int = 50,
    timeout: int = 30,
    output_path: str | None = None,
) -> dict:
    """Query Wikidata for songs/singles released on the target month and day."""
    day_date = _target_date(target_date, tz_name)
    result_limit = int(limit)
    if result_limit < 1:
        raise ValueError("limit must be greater than zero")

    query = f"""
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX bd: <http://www.bigdata.com/rdf#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?song ?songLabel
       (SAMPLE(?artistLabel) AS ?artistName)
       (SAMPLE(?albumLabel) AS ?albumName)
       (GROUP_CONCAT(DISTINCT ?genreLabel; separator=", ") AS ?genres)
       (MIN(?date) AS ?releaseDate)
       ?songLinks
       (MAX(?artistLinks) AS ?topArtistLinks)
WHERE {{
  VALUES ?type {{ wd:Q134556 wd:Q2188189 }}
  ?song wdt:P31 ?type ;
        wdt:P577 ?date ;
        wdt:P175 ?artist ;
        wikibase:sitelinks ?songLinks .

  FILTER(MONTH(?date) = {day_date.month} && DAY(?date) = {day_date.day})
  FILTER(?songLinks >= 5)

  ?artist wikibase:sitelinks ?artistLinks .
  ?artist rdfs:label ?artistLabel .
  FILTER(LANG(?artistLabel) = "en")

  OPTIONAL {{ ?song wdt:P361 ?album . }}
  OPTIONAL {{ ?song wdt:P136 ?genre . }}

  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}}
GROUP BY ?song ?songLabel ?songLinks
ORDER BY DESC(?songLinks) DESC(?topArtistLinks)
LIMIT {result_limit}
""".strip()

    response = requests.get(
        WDQS_ENDPOINT,
        params={"query": query},
        headers={
            "Accept": "application/sparql-results+json",
            "User-Agent": "Musicify/1.0 (Song of the Day)",
        },
        timeout=timeout,
    )
    response.raise_for_status()
    bindings = response.json()["results"]["bindings"]
    tracks = []
    for row in bindings:
        song_label = row.get("songLabel", {}).get("value", "").strip()
        tracks.append({
            "song_qid": row["song"]["value"].rsplit("/", 1)[-1],
            "title": song_label,
            "artist": row.get("artistName", {}).get("value", ""),
            "album": row.get("albumName", {}).get("value") or None,
            "genres": [
                genre.strip()
                for genre in (row.get("genres", {}).get("value") or "").split(",")
                if genre.strip()
            ],
            "release_date": (row.get("releaseDate", {}).get("value") or "")[:10] or None,
            "song_links": int(row.get("songLinks", {}).get("value") or 0),
            "top_artist_links": int(row.get("topArtistLinks", {}).get("value") or 0),
        })

    _resolve_missing_song_labels(tracks, timeout)

    payload = {
        "date": day_date.isoformat(),
        "month_day": day_date.strftime("%m-%d"),
        "count": len(tracks),
        "song_of_the_day": tracks[int(day_date.strftime("%m%d")) % len(tracks)] if tracks else None,
        "tracks": tracks,
    }

    if output_path:
        with open(output_path, "w", encoding="utf-8") as output_file:
            json.dump(payload, output_file, indent=2, ensure_ascii=False)

    return payload


def _history_preferences():
    history_db.init_db()
    table = history_db._safe_table(history_db.get_active_table())
    history_db.create_table(table)
    with history_db.get_connection() as connection:
        rows = connection.execute(
            f"""
            SELECT h.song_name, s.track_name, s.youtube_title,
                   s.artist_name, s.album_name, s.tags, h.number_of_listens
            FROM "{table}" AS h
            LEFT JOIN songs AS s ON s.id = h.song_pk
            ORDER BY h.number_of_listens DESC, h.id DESC
            """
        ).fetchall()

    titles = {}
    artists = {}
    albums = {}
    tags = {}
    for row in rows:
        listens = row["number_of_listens"] or 0

        def add_preferences(preferences, values):
            normalized_values = dict.fromkeys(_normalized_text(value) for value in values)
            for normalized in normalized_values:
                if normalized:
                    preferences[normalized] = preferences.get(normalized, 0) + listens

        history_name = row["song_name"] or ""
        parsed_name = re.split(r"\s+by\s+", history_name, maxsplit=1, flags=re.IGNORECASE)
        if len(parsed_name) == 2:
            history_title, history_artist = parsed_name
        else:
            parsed_name = re.split(r"\s+[–—-]\s+", history_name, maxsplit=1)
            if len(parsed_name) == 2:
                history_artist, history_title = parsed_name
            else:
                history_title, history_artist = history_name, ""

        add_preferences(
            titles,
            (history_title, row["track_name"], row["youtube_title"]),
        )
        add_preferences(
            artists,
            (row["artist_name"] or history_artist,),
        )
        add_preferences(albums, (row["album_name"],))

        try:
            song_tags = json.loads(row["tags"] or "[]")
        except json.JSONDecodeError:
            logger.warning("Ignoring malformed song tags in playback history")
            song_tags = []
        if isinstance(song_tags, list):
            add_preferences(tags, (tag for tag in song_tags if isinstance(tag, str)))
    return titles, artists, albums, tags


def _rank_tracks(tracks, title_weights, artist_weights, album_weights, tag_weights):
    def score(track):
        artist_weight = _matching_preference_weight(track.get("artist"), artist_weights)
        title_weight = _matching_preference_weight(track.get("title"), title_weights)
        album_weight = _matching_preference_weight(track.get("album"), album_weights)
        tag_weight = sum(
            _matching_preference_weight(genre, tag_weights)
            for genre in track.get("genres", [])
            if isinstance(genre, str)
        )
        return (
            artist_weight > 0 or title_weight > 0 or album_weight > 0 or tag_weight > 0,
            artist_weight,
            title_weight,
            album_weight,
            tag_weight,
        )

    return [
        track
        for _, track in sorted(
            enumerate(tracks),
            key=lambda item: (*score(item[1]), -item[0]),
            reverse=True,
        )
    ]


def _matches_history(track, title_weights, artist_weights, album_weights, tag_weights):
    title_match = _matching_preference_weight(track.get("title"), title_weights) > 0
    artist_match = _matching_preference_weight(track.get("artist"), artist_weights) > 0
    album_match = _matching_preference_weight(track.get("album"), album_weights) > 0
    tag_match = any(
        _matching_preference_weight(genre, tag_weights) > 0
        for genre in track.get("genres", [])
        if isinstance(genre, str)
    )
    return title_match or artist_match or album_match or tag_match


def _ytmusic_track(track, client):
    title = track.get("title") or ""
    title_is_id = _is_wikidata_id(title)
    query = " ".join(
        part
        for part in (
            track.get("artist"),
            "" if title_is_id else title,
            track.get("album"),
            *(track.get("genres", [])[:2] if title_is_id else []),
        )
        if part
    ).strip()
    if not query:
        return None

    results = client.search(query, filter="songs", limit=10)
    candidates = [
        result
        for result in results or []
        if isinstance(result, dict) and _YOUTUBE_ID_RE.fullmatch(result.get("videoId") or "")
    ]
    if not candidates:
        return None

    def artist_similarity(result):
        result_artists = result.get("artists") or []
        if isinstance(result_artists, str):
            result_artists = [result_artists]
        return max(
            (
                _text_similarity(
                    artist.get("name") if isinstance(artist, dict) else artist,
                    track.get("artist"),
                )
                for artist in result_artists
            ),
            default=0,
        )

    def album_similarity(result):
        album = result.get("album") or ""
        if isinstance(album, dict):
            album = album.get("name") or album.get("title") or ""
        return _text_similarity(album, track.get("album"))

    artist_matches = [
        candidate
        for candidate in candidates
        if artist_similarity(candidate) >= 0.6
    ]
    if artist_matches:
        candidates = artist_matches
    elif track.get("artist") and any(candidate.get("artists") for candidate in candidates):
        return None

    result = max(
        candidates,
        key=lambda candidate: (
            (
                artist_similarity(candidate)
                if title_is_id
                else _text_similarity(candidate.get("title"), title)
                * (1 + 2 * artist_similarity(candidate))
            )
            + 0.25 * album_similarity(candidate),
            artist_similarity(candidate),
        ),
    )
    video_id = result["videoId"]
    display_title = result.get("title") if title_is_id else title or result.get("title")
    if not display_title or _is_wikidata_id(display_title):
        return None
    if title_is_id:
        logger.info(
            "Song of the Day debug: resolved %s to YouTube Music title %r",
            track["song_qid"],
            display_title,
        )
    return {
        **track,
        "title": display_title,
        "videoId": video_id,
        "thumbnail": f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg",
        "artists": (
            [{"name": track["artist"]}]
            if track.get("artist")
            else result.get("artists") or []
        ),
        "duration": result.get("duration") or "",
    }


def get_song_of_the_day(target_date=None):
    """Return up to five playable recommendations personalized by playback history."""
    daily_songs = fetch_songs_by_month_day(target_date)
    title_weights, artist_weights, album_weights, tag_weights = _history_preferences()
    ranked_tracks = _rank_tracks(
        daily_songs["tracks"],
        title_weights,
        artist_weights,
        album_weights,
        tag_weights,
    )

    client = YTMusic()
    recommendations = []
    personalized = False
    seen_video_ids = set()
    for track in ranked_tracks:
        if not track.get("title"):
            continue
        playable_track = _ytmusic_track(track, client)
        if playable_track and playable_track["videoId"] not in seen_video_ids:
            recommendations.append(playable_track)
            seen_video_ids.add(playable_track["videoId"])
            personalized = personalized or _matches_history(
                track,
                title_weights,
                artist_weights,
                album_weights,
                tag_weights,
            )
        if len(recommendations) == 5:
            break

    return {
        "date": daily_songs["date"],
        "month_day": daily_songs["month_day"],
        "count": daily_songs["count"],
        "personalized": personalized,
        "song_of_the_day": recommendations[0] if recommendations else None,
        "recommendations": recommendations,
    }
