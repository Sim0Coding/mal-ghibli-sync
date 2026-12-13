import math
import os
import re
import time
from collections import Counter
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

USERNAME = os.environ.get("MAL_USERNAME", "Picol0")
OUTPUT_FILE = "dynamic-data.css"
LABEL_WIDTH = 10
MAX_FAVORITES = 10

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

GENRE_SHORT_MAP = {
    "Slice of Life": "SLICE LIFE",
    "Supernatural": "SUPERNAT.",
    "Psychological": "PSYCHOL.",
    "Award Winning": "AWARD WIN",
    "Avant Garde": "AVANTGARDE",
    "Boys Love": "BOYS LOVE",
    "Girls Love": "GIRLS LOVE",
}

RADAR_SLOT_ORDER = [0, 4, 2, 6, 1, 5, 3, 7]


def css_escape(text: str, preserve_padding: bool = False) -> str:
    """Escape special characters for safe CSS string values."""
    raw = str(text or "")
    if not preserve_padding:
        raw = re.sub(r"\s+", " ", raw).strip()
    return raw.replace("\\", "\\\\").replace('"', '\\"')


def truncate(text: str, max_len: int = 23) -> str:
    """Shorten long titles so they fit cleanly in the sidebar card."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3].rstrip() + "..."


def upgrade_cover_url(url: str) -> str:
    """Convert MAL thumbnail URLs into full-resolution .jpg cover URLs."""
    if not url:
        return ""
    parsed = urlsplit(url.strip())
    clean_url = (
        f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if parsed.scheme
        else url.split("?")[0]
    )
    clean_url = re.sub(r"/r/\d+x\d+/", "/", clean_url)
    clean_url = re.sub(
        r"(\d+)[tv]\.(jpg|jpeg|png|webp)$",
        r"\1.\2",
        clean_url,
        flags=re.IGNORECASE,
    )
    clean_url = re.sub(r"\.(webp|jpeg)$", ".jpg", clean_url, flags=re.IGNORECASE)
    return clean_url


def shorten_genre(name: str) -> str:
    """Normalize any genre name to at most LABEL_WIDTH characters."""
    cleaned = re.sub(r"\s+", " ", str(name or "")).strip()
    if cleaned in GENRE_SHORT_MAP:
        return GENRE_SHORT_MAP[cleaned][:LABEL_WIDTH]
    upper = cleaned.upper()
    if len(upper) <= LABEL_WIDTH:
        return upper
    return upper[: LABEL_WIDTH - 1].rstrip() + "."


def format_radar_label(label: str, slot: int) -> str:
    """Pad left/right radar labels to fixed width so alignment never shifts."""
    clean = label.strip()[:LABEL_WIDTH]
    if slot in (2, 3, 4):
        return clean.ljust(LABEL_WIDTH)
    if slot in (6, 7, 8):
        return clean.rjust(LABEL_WIDTH)
    return clean


def request_with_retry(url: str, max_retries: int = 4) -> requests.Response:
    """Perform an HTTP GET with exponential backoff for transient errors."""
    last_response = None
    for attempt in range(max_retries):
        resp = requests.get(url, headers=HEADERS, timeout=25)
        last_response = resp
        if resp.status_code == 200:
            return resp
        if resp.status_code in (429, 500, 502, 503, 504):
            wait = 2 ** (attempt + 1)
            print(
                f"Retry {attempt + 1}/{max_retries} for {url} "
                f"(HTTP {resp.status_code}) in {wait}s..."
            )
            time.sleep(wait)
            continue
        resp.raise_for_status()
    if last_response is not None:
        last_response.raise_for_status()
    raise RuntimeError(f"Failed to fetch {url}")


def fetch_media_list(username: str, media_type: str) -> list[dict]:
    """Fetch all public animelist or mangalist entries for the MAL username."""
    items = []
    offset = 0
    list_path = "animelist" if media_type == "anime" else "mangalist"
    try:
        while True:
            url = (
                f"https://myanimelist.net/{list_path}/{username}/load.json"
                f"?status=7&offset={offset}"
            )
            resp = request_with_retry(url)
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            items.extend(batch)
            if len(batch) < 300:
                break
            offset += 300
            time.sleep(1.5)
    except Exception as exc:
        print(f"Warning: could not fetch {list_path} for {username} ({exc}).")
    print(f"Fetched {len(items)} {media_type} entries for {username}.")
    return items


def fetch_profile_soup(username: str) -> BeautifulSoup | None:
    """Fetch and parse the user's MAL profile page once."""
    try:
        url = f"https://myanimelist.net/profile/{username}"
        resp = request_with_retry(url)
        return BeautifulSoup(resp.text, "html.parser")
    except Exception as exc:
        print(f"Warning: could not fetch profile page ({exc}).")
        return None


def format_media_info(entry: dict | None, media_type: str) -> str:
    """Build the subtitle line (score + primary genre) for a favorite entry."""
    default_label = "Favorite Anime" if media_type == "anime" else "Favorite Manga"
    if not entry:
        return default_label
    score = entry.get("score") or 0
    genres = entry.get("genres") or []
    first_genre = (
        genres[0].get("name")
        if genres and isinstance(genres[0], dict)
        else ""
    )
    if score and first_genre:
        return f"{score}/10 - {first_genre}"
    if score:
        return f"{score}/10 - Favorite"
    if first_genre:
        return f"Favorite - {first_genre}"
    return default_label


def extract_favorites(
    soup: BeautifulSoup | None,
    media_type: str,
    entries_by_id: dict[int, dict],
) -> list[dict]:
    """Extract up to 10 favorite anime or manga from profile + list fallback."""
    id_key = "anime_id" if media_type == "anime" else "manga_id"
    title_key = "anime_title" if media_type == "anime" else "manga_title"
    img_key = "anime_image_path" if media_type == "anime" else "manga_image_path"
    href_re = re.compile(rf"/{media_type}/(\d+)")

    favorites = []
    seen_ids = set()

    if soup is not None:
        candidates = soup.select(
            f"#{media_type}_favorites li, "
            f"ul.favorites-list.{media_type} li, "
            f".favorites-list.{media_type} .list"
        )
        if not candidates:
            fav_section = soup.select_one(
                f"#{media_type}_favorites, .favorites-list.{media_type}"
            )
            if fav_section:
                candidates = fav_section.select(f'a[href*="/{media_type}/"]')

        if not candidates:
            for heading in soup.select(".user-favorites h5, .favorites h5"):
                if media_type in heading.get_text(" ", strip=True).lower():
                    container = heading.find_next_sibling()
                    if container:
                        candidates = container.select(
                            f'li, a[href*="/{media_type}/"]'
                        )
                        break

        for item in candidates:
            link = item if item.name == "a" else item.find("a", href=href_re)
            if not link:
                continue
            match = href_re.search(link.get("href", ""))
            if not match:
                continue
            mal_id = int(match.group(1))
            if mal_id in seen_ids:
                continue
            seen_ids.add(mal_id)

            title_el = item.select_one(".title, .data a, span.title")
            img_el = item.find("img")
            entry = entries_by_id.get(mal_id)

            title = ""
            if title_el and title_el.get_text(strip=True):
                title = title_el.get_text(strip=True)
            elif link.get("title"):
                title = link.get("title")
            elif img_el and img_el.get("alt"):
                title = img_el.get("alt")
            elif entry:
                title = str(entry.get(title_key, ""))

            raw_img = ""
            if img_el:
                raw_img = img_el.get("data-src") or img_el.get("src") or ""
            if not raw_img and link.get("data-bg"):
                raw_img = link.get("data-bg", "")
            if not raw_img and link.get("style"):
                bg_match = re.search(
                    r"url\(['\"]?([^'\")]+)['\"]?\)", link.get("style", "")
                )
                if bg_match:
                    raw_img = bg_match.group(1)
            if not raw_img and entry:
                raw_img = str(entry.get(img_key, ""))

            favorites.append({
                "id": mal_id,
                "title": truncate(title or f"{media_type.title()} #{mal_id}"),
                "img": upgrade_cover_url(raw_img),
                "info": truncate(format_media_info(entry, media_type), 26),
            })
            if len(favorites) >= MAX_FAVORITES:
                break

    if len(favorites) < MAX_FAVORITES:
        scored = sorted(
            entries_by_id.values(),
            key=lambda x: (x.get("score") or 0, x.get("status") == 2),
            reverse=True,
        )
        for entry in scored:
            mal_id = entry.get(id_key)
            if not mal_id or int(mal_id) in seen_ids:
                continue
            mal_id = int(mal_id)
            seen_ids.add(mal_id)
            favorites.append({
                "id": mal_id,
                "title": truncate(
                    str(entry.get(title_key, f"{media_type.title()} #{mal_id}"))
                ),
                "img": upgrade_cover_url(str(entry.get(img_key, ""))),
                "info": truncate(format_media_info(entry, media_type), 26),
            })
            if len(favorites) >= MAX_FAVORITES:
                break

    print(f"Prepared {len(favorites)} favorite {media_type} entries.")
    return favorites


def compute_top_genres(media_list: list[dict]) -> list[tuple[str, int]]:
    """Compute balanced, symmetrically arranged radar weights for top 8 genres."""
    active_entries = [a for a in media_list if a.get("status") in (1, 2, 3)]
    pool = active_entries if active_entries else media_list

    counts = Counter()
    for entry in pool:
        for genre in entry.get("genres") or []:
            name = genre.get("name") if isinstance(genre, dict) else None
            if name:
                counts[name] += 1

    fallback_genres = [
        "ACTION",
        "FANTASY",
        "ADVENTURE",
        "DRAMA",
        "COMEDY",
        "SCI-FI",
        "SLICE LIFE",
        "ROMANCE",
    ]

    if not counts:
        ranked = [(name, 92 - i * 5) for i, name in enumerate(fallback_genres)]
    else:
        top_eight = counts.most_common(8)
        max_count = top_eight[0][1] or 1
        min_count = top_eight[-1][1]
        used_labels = set()
        ranked = []

        for name, count in top_eight:
            label = shorten_genre(name)
            used_labels.add(label)
            if max_count == min_count:
                score = 78
            else:
                ratio = max(0.0, min(1.0, count / max_count))
                score = round(28 + 68 * math.sqrt(ratio))
            ranked.append((label, max(25, min(96, score))))

        for fb in fallback_genres:
            if len(ranked) >= 8:
                break
            if fb not in used_labels:
                used_labels.add(fb)
                ranked.append((fb, 25))

    return [ranked[idx] for idx in RADAR_SLOT_ORDER]


def emit_variable_block(
    selector: str,
    genres: list[tuple[str, int]],
    favorites: list[dict],
) -> list[str]:
    """Format a CSS variable block for radar genres and 10 favorites."""
    lines = [f"{selector} {{"]

    for slot, (label, score) in enumerate(genres[:8], start=1):
        padded = format_radar_label(label, slot)
        lines.append(f"  --g{slot}: {score};")
        lines.append(
            f'  --g{slot}-label: "{css_escape(padded, preserve_padding=True)}";'
        )

    for idx in range(1, MAX_FAVORITES + 1):
        if idx <= len(favorites):
            fav = favorites[idx - 1]
            img_val = f'url("{fav["img"]}")' if fav.get("img") else "none"
            title_val = css_escape(fav["title"])
            info_val = css_escape(fav["info"])
        else:
            img_val = "none"
            title_val = "-"
            info_val = ""
        lines.append(f"  --fav-{idx}-img: {img_val};")
        lines.append(f'  --fav-{idx}-title: "{title_val}";')
        lines.append(f'  --fav-{idx}-info: "{info_val}";')

    lines.append("}")
    return lines


def generate_css(
    anime_genres: list[tuple[str, int]],
    anime_favorites: list[dict],
    anime_list: list[dict],
    manga_genres: list[tuple[str, int]],
    manga_favorites: list[dict],
    manga_list: list[dict],
) -> str:
    """Generate dynamic-data.css for both animelist and mangalist."""
    lines = []
    lines.extend(emit_variable_block("html:root", anime_genres, anime_favorites))
    lines.append("")
    lines.extend(
        emit_variable_block(
            'body.manga, body[data-work="manga"], body:has(.status-button.reading)',
            manga_genres,
            manga_favorites,
        )
    )
    lines.append("")

    seen_anime = set()
    for entry in anime_list:
        aid = entry.get("anime_id")
        img = upgrade_cover_url(str(entry.get("anime_image_path", "")))
        if not aid or not img or aid in seen_anime:
            continue
        seen_anime.add(aid)
        lines.append(
            f'.list-table .list-table-data .data.image .link[href^="/anime/{aid}/"]::after'
            f'{{background-image:url("{img}");}}'
        )

    seen_manga = set()
    for entry in manga_list:
        mid = entry.get("manga_id")
        img = upgrade_cover_url(str(entry.get("manga_image_path", "")))
        if not mid or not img or mid in seen_manga:
            continue
        seen_manga.add(mid)
        lines.append(
            f'.list-table .list-table-data .data.image .link[href^="/manga/{mid}/"]::after'
            f'{{background-image:url("{img}");}}'
        )

    return "\n".join(lines) + "\n"


def main() -> None:
    anime_list = fetch_media_list(USERNAME, "anime")
    manga_list = fetch_media_list(USERNAME, "manga")
    profile_soup = fetch_profile_soup(USERNAME)

    anime_by_id = {
        int(entry["anime_id"]): entry
        for entry in anime_list
        if entry.get("anime_id") is not None
    }
    manga_by_id = {
        int(entry["manga_id"]): entry
        for entry in manga_list
        if entry.get("manga_id") is not None
    }

    anime_favorites = extract_favorites(profile_soup, "anime", anime_by_id)
    manga_favorites = extract_favorites(profile_soup, "manga", manga_by_id)

    anime_genres = compute_top_genres(anime_list)
    manga_genres = compute_top_genres(manga_list)

    css_output = generate_css(
        anime_genres,
        anime_favorites,
        anime_list,
        manga_genres,
        manga_favorites,
        manga_list,
    )

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(css_output)
    print(f"Wrote {OUTPUT_FILE} ({len(css_output)} bytes).")


if __name__ == "__main__":
    main()
