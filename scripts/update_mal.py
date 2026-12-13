import os
import re
import time
from collections import Counter
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

USERNAME = os.environ.get("MAL_USERNAME", "Picol0")
OUTPUT_FILE = "dynamic-data.css"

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
    "Avant Garde": "AVANTGRD",
    "Boys Love": "BOYS LOVE",
    "Girls Love": "GIRLS LOVE",
}


def css_escape(text: str) -> str:
    """Escape special characters for safe CSS string values."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def truncate(text: str, max_len: int = 25) -> str:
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
    """Format genre names to fit evenly around the radar chart vertices."""
    if name in GENRE_SHORT_MAP:
        return GENRE_SHORT_MAP[name]
    upper = name.upper()
    if len(upper) <= 10:
        return upper
    return upper[:9].rstrip() + "."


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


def fetch_anime_list(username: str) -> list[dict]:
    """Fetch all public anime list entries for the given MAL username."""
    items = []
    offset = 0
    while True:
        url = (
            f"https://myanimelist.net/animelist/{username}/load.json"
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
    print(f"Fetched {len(items)} anime entries for {username}.")
    return items


def format_anime_info(entry: dict | None) -> str:
    """Build the subtitle line (score + primary genre) for a favorite anime."""
    if not entry:
        return "Favorite Anime"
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
    return "Favorite Anime"


def fetch_favorite_anime(
    username: str, anime_by_id: dict[int, dict]
) -> list[dict]:
    """Scrape favorite anime from the MAL profile, with top-scored fallback."""
    favorites = []
    seen_ids = set()

    try:
        url = f"https://myanimelist.net/profile/{username}"
        resp = request_with_retry(url)
        soup = BeautifulSoup(resp.text, "html.parser")

        candidates = soup.select(
            "#anime_favorites li, "
            "ul.favorites-list.anime li, "
            ".favorites-list.anime .list"
        )
        if not candidates:
            fav_section = soup.select_one(
                "#anime_favorites, .favorites-list.anime, .fav-slide-outer"
            )
            if fav_section:
                candidates = fav_section.select('a[href*="/anime/"]')

        for item in candidates:
            link = (
                item
                if item.name == "a"
                else item.find("a", href=re.compile(r"/anime/\d+"))
            )
            if not link:
                continue
            match = re.search(r"/anime/(\d+)", link.get("href", ""))
            if not match:
                continue
            mal_id = int(match.group(1))
            if mal_id in seen_ids:
                continue
            seen_ids.add(mal_id)

            title_el = item.select_one(".title, .data a, span.title")
            img_el = item.find("img")
            entry = anime_by_id.get(mal_id)

            title = ""
            if title_el and title_el.get_text(strip=True):
                title = title_el.get_text(strip=True)
            elif link.get("title"):
                title = link.get("title")
            elif img_el and img_el.get("alt"):
                title = img_el.get("alt")
            elif entry:
                title = str(entry.get("anime_title", ""))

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
                raw_img = str(entry.get("anime_image_path", ""))

            favorites.append({
                "id": mal_id,
                "title": truncate(title or f"Anime #{mal_id}"),
                "img": upgrade_cover_url(raw_img),
                "info": truncate(format_anime_info(entry), 28),
            })
            if len(favorites) >= 5:
                break
    except Exception as exc:
        print(
            f"Warning: could not parse profile favorites directly ({exc}). "
            "Falling back to top-scored list entries."
        )

    if len(favorites) < 5:
        scored = sorted(
            anime_by_id.values(),
            key=lambda x: (x.get("score") or 0, x.get("status") == 2),
            reverse=True,
        )
        for entry in scored:
            mal_id = entry.get("anime_id")
            if not mal_id or mal_id in seen_ids:
                continue
            seen_ids.add(mal_id)
            favorites.append({
                "id": mal_id,
                "title": truncate(
                    str(entry.get("anime_title", f"Anime #{mal_id}"))
                ),
                "img": upgrade_cover_url(
                    str(entry.get("anime_image_path", ""))
                ),
                "info": truncate(format_anime_info(entry), 28),
            })
            if len(favorites) >= 5:
                break

    print(f"Prepared {len(favorites)} favorite anime entries.")
    return favorites


def compute_top_genres(anime_list: list[dict]) -> list[tuple[str, int]]:
    """Calculate normalized weights (35-100) for the user's top 8 genres."""
    active_entries = [a for a in anime_list if a.get("status") in (1, 2, 3)]
    pool = active_entries if active_entries else anime_list

    counts = Counter()
    for entry in pool:
        for genre in entry.get("genres") or []:
            name = genre.get("name") if isinstance(genre, dict) else None
            if name:
                counts[name] += 1

    defaults = [
        ("ACTION", 90),
        ("FANTASY", 82),
        ("ADVENTURE", 76),
        ("SLICE LIFE", 68),
        ("COMEDY", 64),
        ("SCI-FI", 58),
        ("DRAMA", 74),
        ("ROMANCE", 60),
    ]

    if not counts:
        return defaults

    top_eight = counts.most_common(8)
    max_count = top_eight[0][1] or 1
    result = []
    for name, count in top_eight:
        normalized = max(35, min(100, round((count / max_count) * 100)))
        result.append((shorten_genre(name), normalized))

    while len(result) < 8:
        result.append(defaults[len(result)])

    return result


def generate_css(
    genres: list[tuple[str, int]],
    favorites: list[dict],
    anime_list: list[dict],
) -> str:
    """Generate dynamic-data.css with CSS variables and HD cover overrides."""
    lines = ["html:root {"]

    for idx, (label, score) in enumerate(genres[:8], start=1):
        lines.append(f"  --g{idx}: {score};")
        lines.append(f'  --g{idx}-label: "{css_escape(label)}";')

    for idx, fav in enumerate(favorites[:5], start=1):
        if fav.get("img"):
            lines.append(f'  --fav-{idx}-img: url("{fav["img"]}");')
        lines.append(f'  --fav-{idx}-title: "{css_escape(fav["title"])}";')
        lines.append(f'  --fav-{idx}-info: "{css_escape(fav["info"])}";')

    lines.append("}")
    lines.append("")

    seen_covers = set()
    for entry in anime_list:
        aid = entry.get("anime_id")
        img = upgrade_cover_url(str(entry.get("anime_image_path", "")))
        if not aid or not img or aid in seen_covers:
            continue
        seen_covers.add(aid)
        lines.append(
            f'.list-table .list-table-data .data.image .link[href^="/anime/{aid}/"]::after'
            f'{{background-image:url("{img}");}}'
        )

    return "\n".join(lines) + "\n"


def main() -> None:
    anime_list = fetch_anime_list(USERNAME)
    anime_by_id = {
        int(entry["anime_id"]): entry
        for entry in anime_list
        if entry.get("anime_id") is not None
    }
    favorites = fetch_favorite_anime(USERNAME, anime_by_id)
    genres = compute_top_genres(anime_list)
    css_output = generate_css(genres, favorites, anime_list)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(css_output)
    print(f"Wrote {OUTPUT_FILE} ({len(css_output)} bytes).")


if __name__ == "__main__":
    main()
