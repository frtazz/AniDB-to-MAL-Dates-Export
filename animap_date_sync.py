#!/usr/bin/env python3
"""
Sync MyAnimeList XML dates from AniDB watched episode dates.

Features:
- Dry run by default.
- Preserve existing MAL dates by default.
- Optional overwrite flags.
- Explicit Animap v2 mappings.
- Structural mapping validation.
- Unique standalone special inference.
- Manual mapping overrides.
- Duplicate watched-episode handling.
- Byte-preserving MAL XML updates.
- Automatically set update_on_import=1 for changed entries.
- Verified exact movie episode mappings.
- Separate output XML.
- CSV report.
- Detailed debugging.

Requirements:
    Python 3.8+
    No third-party Python packages.
"""

import argparse
import collections
import csv
import datetime as dt
import html
import json
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path


ANIMAP_API = (
    "https://api.github.com/repos/"
    "cplieger/animap/releases/latest"
)


# ============================================================
# HELPERS
# ============================================================

def parse_int(value):
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return None


def parse_date(value):
    if not value:
        return None

    value = str(value).strip()

    formats = (
        "%Y-%m-%d",
        "%d.%m.%Y",
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
    )

    for fmt in formats:
        try:
            return dt.datetime.strptime(
                value, fmt
            ).date()
        except ValueError:
            pass

    try:
        return dt.datetime.fromisoformat(
            value.replace("Z", "+00:00")
        ).date()
    except ValueError:
        return None


def first(mapping, *keys, default=None):
    if not isinstance(mapping, dict):
        return default

    for key in keys:
        if (
            key in mapping
            and mapping[key] is not None
        ):
            return mapping[key]

    return default


def normalize_ids(value):
    if value is None:
        return []

    if isinstance(value, dict):
        value = first(
            value,
            "id",
            "ids",
            "mal",
            "mal_id",
            "anidb",
            "anidb_id",
            default=[],
        )

    if not isinstance(
        value, (list, tuple, set)
    ):
        value = [value]

    result = []

    for item in value:
        if isinstance(item, dict):
            item = first(
                item,
                "id",
                "mal_id",
                "anidb_id",
            )

        number = parse_int(item)

        if number is not None and number > 0:
            result.append(number)

    return list(dict.fromkeys(result))


def normalize_kind(value):
    value = str(
        value or "regular"
    ).strip().lower()

    if value in {
        "special",
        "specials",
        "sp",
        "ova",
        "oad",
    }:
        return "special"

    if value in {
        "regular",
        "episode",
        "episodes",
        "tv",
        "main",
        "normal",
        "movie",
    }:
        return "regular"

    return value


# ============================================================
# MAL XML READING
# ============================================================

def read_mal_xml(path):
    """
    Read anime blocks as original bytes.

    Avoid reserializing the entire MAL document.
    """

    data = Path(path).read_bytes()

    shows = {}
    blocks = {}

    anime_pattern = re.compile(
        rb"<anime(?:\s[^>]*)?>"
        rb".*?</anime\s*>",
        re.DOTALL,
    )

    def extract_field(block, name):
        tag = name.encode("ascii")

        pattern = re.compile(
            rb"<" + tag + rb"(?:\s[^>]*)?>"
            rb"(.*?)"
            rb"</" + tag + rb"\s*>",
            re.DOTALL,
        )

        match = pattern.search(block)

        if not match:
            return ""

        value = match.group(1).decode(
            "utf-8-sig",
            errors="strict",
        )

        if (
            value.startswith("<![CDATA[")
            and value.endswith("]]>")
        ):
            value = value[9:-3]

        return html.unescape(value).strip()

    for match in anime_pattern.finditer(data):
        block = match.group(0)

        mal_id = parse_int(
            extract_field(
                block,
                "series_animedb_id",
            )
        )

        if mal_id is None:
            continue

        if mal_id in shows:
            raise ValueError(
                f"Duplicate MAL ID: {mal_id}"
            )

        shows[mal_id] = {
            "mal_id": mal_id,
            "title": extract_field(
                block,
                "series_title",
            ),
            "episodes": parse_int(
                extract_field(
                    block,
                    "series_episodes",
                )
            ),

            # NEW: Required to safely identify
            # one-episode movie entries.
            "type": extract_field(
                block,
                "series_type",
            ),

            "start": extract_field(
                block,
                "my_start_date",
            ),
            "finish": extract_field(
                block,
                "my_finish_date",
            ),
        }

        blocks[mal_id] = {
            "start": match.start(),
            "end": match.end(),
        }

    if not shows:
        raise ValueError(
            "No MAL anime blocks found."
        )

    return data, shows, blocks


def replace_xml_date(block, tag, new_date):
    tag_bytes = tag.encode("ascii")

    pattern = re.compile(
        rb"(<" + tag_bytes
        + rb"(?:\s[^>]*)?>)"
        rb".*?"
        rb"(</" + tag_bytes
        + rb"\s*>)",
        re.DOTALL,
    )

    replacement = new_date.encode("ascii")

    new_block, count = pattern.subn(
        lambda m: (
            m.group(1)
            + replacement
            + m.group(2)
        ),
        block,
    )

    if count != 1:
        raise ValueError(
            f"Expected exactly one {tag}; "
            f"found {count}."
        )

    return new_block


# ============================================================
# MAL IMPORT UPDATE FLAG
# ============================================================

def set_update_on_import(block):
    """
    Set update_on_import to 1 without
    reserializing the anime XML block.

    Preserve unrelated XML bytes,
    line endings and indentation.
    """

    pattern = re.compile(
        rb"(<update_on_import(?:\s[^>]*)?>)"
        rb".*?"
        rb"(</update_on_import\s*>)",
        re.DOTALL,
    )

    matches = list(pattern.finditer(block))

    if len(matches) > 1:
        raise ValueError(
            "Duplicate update_on_import tags."
        )

    if matches:
        match = matches[0]

        return (
            block[:match.start()]
            + match.group(1)
            + b"1"
            + match.group(2)
            + block[match.end():]
        )

    closing = re.search(
        rb"</anime\s*>$",
        block,
    )

    if not closing:
        raise ValueError(
            "Missing closing anime tag."
        )

    tag = (
        b"<update_on_import>"
        b"1"
        b"</update_on_import>"
    )

    if b"\r\n" in block:
        newline = b"\r\n"
    elif b"\n" in block:
        newline = b"\n"
    elif b"\r" in block:
        newline = b"\r"
    else:
        newline = None

    if newline is None:
        return (
            block[:closing.start()]
            + tag
            + block[closing.start():]
        )

    closing_line = re.search(
        rb"(?:\r\n|\n|\r)([ \t]*)$",
        block[:closing.start()],
    )

    closing_indent = (
        closing_line.group(1)
        if closing_line
        else b""
    )

    child_lines = list(
        re.finditer(
            rb"(?:\r\n|\n|\r)"
            rb"([ \t]*)</[^>]+>",
            block[:closing.start()],
        )
    )

    if child_lines:
        child_indent = (
            child_lines[-1].group(1)
        )
    else:
        child_indent = (
            closing_indent + b"  "
        )

    if child_indent.startswith(
        closing_indent
    ):
        extra_indent = child_indent[
            len(closing_indent):
        ]
    else:
        extra_indent = b"  "

    insertion = (
        extra_indent
        + tag
        + newline
        + closing_indent
    )

    return (
        block[:closing.start()]
        + insertion
        + block[closing.start():]
    )


def apply_xml_updates(data, blocks, updates):
    """
    Apply changes backwards so original
    byte offsets remain valid.

    Every changed anime block receives
    update_on_import=1.
    """

    ordered_ids = sorted(
        updates,
        key=lambda mid: blocks[mid]["start"],
        reverse=True,
    )

    for mal_id in ordered_ids:
        info = blocks[mal_id]

        block = data[
            info["start"]:info["end"]
        ]

        for field, new_date in updates[
            mal_id
        ].items():
            tag = {
                "start": "my_start_date",
                "finish": "my_finish_date",
            }[field]

            block = replace_xml_date(
                block,
                tag,
                new_date,
            )

        block = set_update_on_import(
            block
        )

        data = (
            data[:info["start"]]
            + block
            + data[info["end"]:]
        )

    return data


# ============================================================
# ANIDB XML READING
# ============================================================

def xml_field(element, *names):
    wanted = {
        name.lower()
        for name in names
    }

    for key, value in element.attrib.items():
        local = key.split("}")[-1].lower()

        if local in wanted:
            return value.strip()

    for child in element:
        local = child.tag.split("}")[-1].lower()

        if local in wanted:
            return (child.text or "").strip()

    return None


def read_anidb_xml(path):
    """
    Read AniDB watched episode records.

    Recognizes:
        aid
        ep_id
        ep_epno
        viewdate
    """

    watched = {}
    stats = collections.Counter()

    tree = ET.parse(path)

    for element in tree.getroot().iter():
        aid = parse_int(
            xml_field(
                element,
                "aid",
                "anime_id",
                "anidb_id",
            )
        )

        episode_id = parse_int(
            xml_field(
                element,
                "ep_id",
                "episode_id",
            )
        )

        episode_number = (
            xml_field(
                element,
                "ep_epno",
                "epno",
                "episode_number",
                "episode_no",
            )
            or ""
        ).upper()

        if aid is None:
            continue

        if (
            episode_id is None
            and not episode_number
        ):
            continue

        stats["file_records"] += 1

        raw_date = xml_field(
            element,
            "viewdate",
            "view_date",
            "watched_date",
        )

        if not raw_date:
            stats["missing_viewdate"] += 1
            continue

        stats["records_with_viewdate"] += 1

        watched_date = parse_date(raw_date)

        if watched_date is None:
            stats["invalid_viewdate"] += 1
            continue

        # Prefer stable AniDB episode ID.
        if episode_id is not None:
            key = (
                aid,
                "id",
                episode_id,
            )
        else:
            key = (
                aid,
                "number",
                episode_number,
            )

        record = {
            "aid": aid,
            "episode_id": episode_id,
            "episode_number": episode_number,
            "date": watched_date,
            "raw_date": raw_date,
        }

        if key in watched:
            stats[
                "duplicate_episode_records"
            ] += 1

            # Retain earliest watched date
            # for duplicate file records.
            if (
                watched_date
                < watched[key]["date"]
            ):
                watched[key] = record
        else:
            watched[key] = record

    by_anime = collections.defaultdict(list)

    for record in watched.values():
        by_anime[
            record["aid"]
        ].append(record)

    for aid in by_anime:
        by_anime[aid].sort(
            key=lambda r: (
                r["date"],
                r["episode_id"] or 0,
                r["episode_number"],
            )
        )

    stats["unique_watched_episodes"] = len(
        watched
    )

    stats["distinct_anidb_anime"] = len(
        by_anime
    )

    return dict(by_anime), stats


# ============================================================
# ANIMAP DOWNLOAD
# ============================================================

def download_animap(path):
    request = urllib.request.Request(
        ANIMAP_API,
        headers={
            "User-Agent": (
                "MAL-AniDB-Date-Sync"
            ),
            "Accept": (
                "application/vnd.github+json"
            ),
        },
    )

    with urllib.request.urlopen(
        request,
        timeout=60,
    ) as response:
        metadata = json.loads(
            response.read().decode("utf-8")
        )

    assets = [
        asset
        for asset in metadata.get(
            "assets", []
        )
        if asset.get(
            "name", ""
        ).lower().endswith(".json")
    ]

    if not assets:
        raise ValueError(
            "No Animap JSON release asset found. "
            "Download it manually and use "
            "--animap."
        )

    assets.sort(
        key=lambda asset: (
            "animap" not in asset[
                "name"
            ].lower(),
            len(asset["name"]),
        )
    )

    asset = assets[0]

    print(
        f"Downloading Animap: "
        f"{asset['name']}"
    )

    request = urllib.request.Request(
        asset["browser_download_url"],
        headers={
            "User-Agent": (
                "MAL-AniDB-Date-Sync"
            ),
        },
    )

    with urllib.request.urlopen(
        request,
        timeout=60,
    ) as response:
        payload = response.read()

    # Validate JSON before writing.
    json.loads(payload.decode("utf-8"))

    Path(path).write_bytes(payload)

    print(f"Saved: {path}")


# ============================================================
# ANIMAP V2 MAPPING NORMALIZATION
# ============================================================

def normalize_part(obj):
    if not isinstance(obj, dict):
        return None

    aid = parse_int(
        obj.get("anidb_id")
    )

    if not aid or aid < 1:
        return None

    start = parse_int(
        obj.get("start")
    )

    end = parse_int(
        obj.get("end")
    )

    if start is not None and end is None:
        end = start

    if end is not None and start is None:
        start = end

    if (
        start is not None
        and (start < 1 or end < start)
    ):
        raise ValueError(
            f"Invalid episode range: {obj}"
        )

    combined = obj.get(
        "combined",
        False,
    )

    if not isinstance(combined, bool):
        raise ValueError(
            f"Invalid combined flag: {obj}"
        )

    return {
        "anidb_id": aid,
        "kind": normalize_kind(
            obj.get("kind")
        ),
        "start": start,
        "end": end,
        "episode_id": parse_int(
            first(
                obj,
                "episode_id",
                "anidb_episode_id",
                "ep_id",
            )
        ),
        "combined": combined,
    }


def deduplicate_parts(parts):
    result = []
    seen = set()

    for part in parts:
        key = (
            part["anidb_id"],
            part["kind"],
            part["start"],
            part["end"],
            part["episode_id"],
            part.get("combined", False),
        )

        if key not in seen:
            seen.add(key)
            result.append(part)

    return result


def build_animap_indexes(animap):
    """
    Read the Animap v2 anime and entries
    tables separately.

    Do not recursively interpret unrelated
    nested objects as MAL mappings.
    """

    if animap.get("version") != 2:
        raise ValueError(
            "Unsupported Animap version. "
            "Expected schema version 2."
        )

    explicit = collections.defaultdict(list)
    direct = collections.defaultdict(set)
    anime_rows = {}

    # Anime table.

    for row in animap["anime"]:
        aid = parse_int(
            row.get("anidb_id")
        )

        if not aid or aid in anime_rows:
            raise ValueError(
                f"Invalid or duplicate AniDB ID: "
                f"{aid}"
            )

        anime_rows[aid] = [row]

        for mal_id in normalize_ids(
            row.get("mal_ids")
        ):
            direct[mal_id].add(aid)

    # Explicit entries table.

    for entry in animap["entries"]:
        ids = entry.get("ids") or {}

        mal_ids = normalize_ids(
            ids.get("mal")
        )

        aid_ids = normalize_ids(
            ids.get("anidb")
        )

        parts = [
            normalize_part(part)
            for part in entry.get(
                "parts", []
            )
        ]

        for mal_id in mal_ids:
            direct[mal_id].update(
                aid_ids
            )

            if parts:
                explicit[mal_id].extend(
                    parts
                )

    explicit = {
        mal_id: deduplicate_parts(parts)
        for mal_id, parts in explicit.items()
    }

    return (
        explicit,
        dict(direct),
        anime_rows,
    )


def extract_regular_count(obj):
    last = obj.get("last") or {}

    return parse_int(
        last.get("regular")
    )


# ============================================================
# UNIQUE SPECIAL INFERENCE
# ============================================================

def find_unique_tvdb_special(anime_rows):
    """
    Find exactly one individually mapped,
    default TVDB season-zero special.

    Broad ranges are deliberately ignored.
    """

    candidates = {}

    for row in anime_rows:
        aid = parse_int(
            row.get("anidb_id")
        )

        for run in row.get(
            "episodes", []
        ):
            if run.get("kind") != "special":
                continue

            start = parse_int(
                run.get("start")
            )

            end = parse_int(
                run.get("end")
            )

            episode_ids = run.get(
                "anidb_episode_ids", []
            )

            if (
                start is None
                or end is None
            ):
                continue

            # Require one individual episode.
            if start != end:
                continue

            if len(episode_ids) != 1:
                continue

            episode_id = parse_int(
                episode_ids[0]
            )

            if episode_id is None:
                continue

            targets = [
                target
                for target in run.get(
                    "tvdb", []
                )
                if (
                    parse_int(
                        target.get("season")
                    ) == 0
                    and target.get(
                        "default"
                    ) is True
                )
            ]

            if len(targets) != 1:
                continue

            candidates[episode_id] = {
                "anidb_id": aid,
                "kind": "special",
                "start": start,
                "end": end,
                "episode_id": episode_id,
                "combined": False,
            }

    if len(candidates) != 1:
        return None

    return next(
        iter(candidates.values())
    )


def infer_special_mapping(
    mal_id,
    shows,
    direct,
    anime_rows,
):
    """
    Conservative standalone special inference.

    Requirements:
    - MAL entry has exactly one episode.
    - Exactly one associated AniDB anime.
    - Exactly one standalone MAL entry
      sharing that AniDB anime.
    - Exactly one multi-episode main entry.
    - Main episode count matches AniDB.
    - Exactly one individually mapped
      default TVDB special.
    """

    show = shows[mal_id]

    if show["episodes"] != 1:
        return None

    aids = direct.get(
        mal_id, set()
    )

    if len(aids) != 1:
        return None

    aid = next(iter(aids))

    sharing = [
        other_id
        for other_id in shows
        if aid in direct.get(
            other_id, set()
        )
    ]

    standalone = [
        other_id
        for other_id in sharing
        if (
            shows[other_id]["episodes"]
            == 1
        )
    ]

    if standalone != [mal_id]:
        return None

    mains = [
        other_id
        for other_id in sharing
        if (
            shows[other_id]["episodes"]
            or 0
        ) > 1
    ]

    if len(mains) != 1:
        return None

    main_count = shows[
        mains[0]
    ]["episodes"]

    rows = anime_rows.get(aid, [])

    if len(rows) != 1:
        return None

    if (
        extract_regular_count(rows[0])
        != main_count
    ):
        return None

    special = find_unique_tvdb_special(
        rows
    )

    if special is None:
        return None

    return [special]


# ============================================================
# MANUAL OVERRIDES
# ============================================================

def load_overrides(path):
    if not path:
        return {}

    raw = json.loads(
        Path(path).read_text(
            encoding="utf-8-sig"
        )
    )

    if not isinstance(raw, dict):
        raise ValueError(
            "Overrides must be an object "
            "keyed by MAL ID."
        )

    result = {}

    for key, value in raw.items():
        mal_id = parse_int(key)

        if mal_id is None:
            raise ValueError(
                f"Invalid override MAL ID: {key}"
            )

        if isinstance(value, list):
            raw_parts = value

        elif isinstance(value, dict):
            raw_parts = value.get(
                "parts",
                [value],
            )

        else:
            raise ValueError(
                f"Invalid override: {key}"
            )

        if not isinstance(raw_parts, list):
            raise ValueError(
                f"Invalid override parts: {key}"
            )

        normalized = []

        for item in raw_parts:
            part = normalize_part(item)

            if not part:
                raise ValueError(
                    f"Invalid override part: "
                    f"{item}"
                )

            normalized.append(part)

        if not normalized:
            raise ValueError(
                f"Empty override: {key}"
            )

        result[mal_id] = normalized

    return result


# ============================================================
# EPISODE SELECTION
# ============================================================

def episode_matches(record, kind, number):
    epno = record[
        "episode_number"
    ].upper()

    if kind == "regular":
        return epno == str(number)

    if kind == "special":
        return epno in {
            f"S{number}",
            f"SP{number}",
            f"SPECIAL{number}",
        }

    if kind == "credit":
        return epno == f"C{number}"

    if kind == "trailer":
        return epno == f"T{number}"

    if kind == "parody":
        return epno == f"P{number}"

    if kind == "other":
        return epno == f"O{number}"

    return False


def select_watched_episodes(
    parts,
    watched_by_anime,
):
    selected = {}

    for part in parts:
        aid = part["anidb_id"]

        exact_id = part["episode_id"]

        start = part["start"]
        end = part["end"]

        records = watched_by_anime.get(
            aid, []
        )

        for record in records:
            matches = False

            # Exact episode ID takes priority.
            if exact_id is not None:
                matches = (
                    record["episode_id"]
                    == exact_id
                )

            elif (
                start is not None
                and end is not None
                and start <= end
            ):
                for number in range(
                    start,
                    end + 1,
                ):
                    if episode_matches(
                        record,
                        part["kind"],
                        number,
                    ):
                        matches = True
                        break

            if not matches:
                continue

            key = (
                record["aid"],
                record["episode_id"],
                record["episode_number"],
            )

            selected[key] = record

    return sorted(
        selected.values(),
        key=lambda r: (
            r["date"],
            r["episode_id"] or 0,
            r["episode_number"],
        ),
    )


# ============================================================
# STRUCTURAL MAPPING VALIDATION
# ============================================================

def expand_candidate(parts, anime_rows):
    """
    Resolve unbounded Animap parts.

    Count logical MAL episodes represented
    by the mapping, independently of how
    many episodes have been watched.
    """

    expanded = []
    logical_count = 0

    for original in parts:
        part = dict(original)

        aid = part["anidb_id"]

        rows = anime_rows.get(aid, [])

        if len(rows) != 1:
            return (
                None,
                0,
                "missing_anime_metadata",
            )

        # Exact AniDB episode ID.
        if part["episode_id"] is not None:
            logical_count += 1
            expanded.append(part)
            continue

        start = part["start"]
        end = part["end"]

        # No explicit range means all
        # episodes of this kind.
        if start is None and end is None:
            last = rows[0].get(
                "last"
            ) or {}

            end = parse_int(
                last.get(part["kind"])
            )

            if not end:
                return (
                    None,
                    0,
                    "unknown_unbounded_part",
                )

            start = 1

            part["start"] = start
            part["end"] = end

        if (
            start is None
            or end is None
            or start < 1
            or end < start
        ):
            return (
                None,
                0,
                "invalid_episode_range",
            )

        if part.get("combined", False):
            # Several AniDB episodes represent
            # one logical MAL episode.
            logical_count += 1
        else:
            logical_count += (
                end - start + 1
            )

        expanded.append(part)

    return (
        expanded,
        logical_count,
        "ok",
    )


def validate_selection(
    show,
    records,
    logical_count,
):
    expected = show["episodes"]

    # Validate the mapping itself.
    if (
        expected is not None
        and expected > 0
        and logical_count != expected
    ):
        return (
            False,
            "mapping_episode_count_mismatch",
        )

    # A structurally valid mapping may
    # still have no watched episodes.
    if not records:
        return (
            False,
            "no_watched_episodes",
        )

    return True, "ok"


def calculate_dates(show, records):
    if not records:
        return None, None

    dates = [
        record["date"]
        for record in records
    ]

    if show["episodes"] == 1:
        # For a combined one-episode entry,
        # use its earliest watched component.
        value = min(dates).isoformat()

        return value, value

    return (
        min(dates).isoformat(),
        max(dates).isoformat(),
    )


# ============================================================
# NEW: VERIFIED EXACT MOVIE MAPPINGS
# ============================================================

VERIFIED_MOVIE_EPISODES = {
    # Hotaru no Haka
    #
    # MAL:   578
    # AniDB: 332
    #
    # The broad Animap mapping expands to
    # regular episodes 1-3, but the movie
    # itself is exact AniDB episode 4064.
    #
    # Supplied watched date: 31.03.2004
    578: {
        "anidb_id": 332,
        "episode_id": 4064,
    },
}


def verified_movie_mapping(
    mal_id,
    shows,
    direct,
):
    """
    Return a known exact movie mapping.

    Safeguards:
    - The MAL ID must be listed explicitly.
    - The MAL entry must be a movie.
    - The MAL entry must contain one episode.
    - Animap must associate it uniquely
      with the expected AniDB anime.
    - The exact AniDB episode ID must be
      selected by the normal episode logic.

    This mapping is intentionally narrow.
    It does not infer episode identities
    from titles or release dates.
    """

    known = VERIFIED_MOVIE_EPISODES.get(
        mal_id
    )

    if known is None:
        return None

    show = shows[mal_id]

    if (
        show.get("type", "").strip().lower()
        != "movie"
    ):
        return None

    if show["episodes"] != 1:
        return None

    aid = known["anidb_id"]

    associated_aids = direct.get(
        mal_id, set()
    )

    # Require the expected unique AniDB
    # association rather than guessing.
    if associated_aids != {aid}:
        return None

    return [
        {
            "anidb_id": aid,
            "kind": "regular",
            "start": None,
            "end": None,
            "episode_id": known["episode_id"],
            "combined": False,
        }
    ]


# ============================================================
# MAPPING ATTEMPTS
# ============================================================

def build_mapping_attempts(
    mal_id,
    shows,
    explicit,
    direct,
    anime_rows,
    overrides,
    infer_specials,
):
    """
    Return ordered candidate mappings.

    An invalid explicit mapping does not
    prevent later candidates from being tried.

    Manual overrides remain authoritative.
    """

    attempts = []

    # Manual overrides are authoritative.
    if mal_id in overrides:
        return [
            (
                "manual_override",
                overrides[mal_id],
            )
        ]

    # --------------------------------------------------------
    # Attempt 0: Verified exact movie episode.
    # --------------------------------------------------------

    verified = verified_movie_mapping(
        mal_id,
        shows,
        direct,
    )

    if verified:
        attempts.append(
            (
                "verified_movie_episode",
                verified,
            )
        )

    # --------------------------------------------------------
    # Attempt 1: Explicit Animap mapping.
    # --------------------------------------------------------

    if explicit.get(mal_id):
        attempts.append(
            (
                "animap_explicit",
                explicit[mal_id],
            )
        )

    # --------------------------------------------------------
    # Attempt 2: Unique standalone special.
    # --------------------------------------------------------

    if infer_specials:
        inferred = infer_special_mapping(
            mal_id,
            shows,
            direct,
            anime_rows,
        )

        if inferred:
            attempts.append(
                (
                    "inferred_unique_tvdb_special",
                    inferred,
                )
            )

    # --------------------------------------------------------
    # Attempt 3: Direct regular mapping.
    # --------------------------------------------------------

    aids = direct.get(
        mal_id, set()
    )

    count = shows[
        mal_id
    ]["episodes"]

    if len(aids) == 1 and count:
        aid = next(iter(aids))

        rows = anime_rows.get(aid, [])

        regular_counts = {
            n
            for row in rows
            for n in [
                extract_regular_count(row)
            ]
            if n is not None
        }

        if count in regular_counts:
            attempts.append(
                (
                    "animap_direct_count_match",
                    [
                        {
                            "anidb_id": aid,
                            "kind": "regular",
                            "start": 1,
                            "end": count,
                            "episode_id": None,
                            "combined": False,
                        }
                    ],
                )
            )

    return attempts


# ============================================================
# DATE UPDATE POLICY
# ============================================================

def choose_updates(
    show,
    calculated_start,
    calculated_finish,
    overwrite_start=False,
    overwrite_finish=False,
):
    """
    Preserve existing dates unless explicitly
    permitted to overwrite them.
    """

    updates = {}
    messages = []

    for field, calculated, overwrite in (
        (
            "start",
            calculated_start,
            overwrite_start,
        ),
        (
            "finish",
            calculated_finish,
            overwrite_finish,
        ),
    ):
        old = show[field]

        old_valid = (
            parse_date(old) is not None
        )

        xml_tag = (
            "my_start_date"
            if field == "start"
            else "my_finish_date"
        )

        if calculated is None:
            continue

        if old_valid and not overwrite:
            messages.append(
                f"{xml_tag}: existing date "
                f"preserved ({old})"
            )
            continue

        if old == calculated:
            messages.append(
                f"{xml_tag}: unchanged"
            )
            continue

        updates[field] = calculated

        messages.append(
            f"{xml_tag}: "
            f"{old or '0000-00-00'} "
            f"-> {calculated}"
        )

    return updates, messages


# ============================================================
# CSV REPORT
# ============================================================

def write_report(path, rows):
    fields = [
        "mal_id",
        "title",
        "episodes",
        "old_start",
        "old_finish",
        "mapping_source",
        "attempts",
        "anidb_ids",
        "selected_episodes",
        "calculated_start",
        "calculated_finish",
        "new_start",
        "new_finish",
        "result",
        "details",
    ]

    with Path(path).open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=fields,
            extrasaction="ignore",
        )

        writer.writeheader()
        writer.writerows(rows)


def print_summary(summary):
    print()
    print("=" * 60)
    print("SUMMARY")
    print("=" * 60)

    for key in sorted(summary):
        print(
            f"{key:40} "
            f"{summary[key]:>8}"
        )


# ============================================================
# MAIN
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description=(
            "Fill missing MAL dates from "
            "AniDB watched episode dates."
        )
    )

    parser.add_argument(
        "mal_xml",
        help="MyAnimeList XML export",
    )

    parser.add_argument(
        "anidb_xml",
        help="AniDB XML export",
    )

    parser.add_argument(
        "--animap",
        default="animap.json",
        help="Local Animap JSON",
    )

    parser.add_argument(
        "--refresh-animap",
        action="store_true",
        help="Download latest Animap",
    )

    parser.add_argument(
        "--overrides",
        help="Manual overrides JSON",
    )

    parser.add_argument(
        "--output",
        help="Output XML filename",
    )

    parser.add_argument(
        "--report",
        default="animap_date_sync_report.csv",
        help="CSV report filename",
    )

    parser.add_argument(
        "--mal-id",
        type=int,
        help="Process only one MAL ID",
    )

    parser.add_argument(
        "--infer-specials",
        action="store_true",
        help="Try unique special inference",
    )

    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite both existing dates",
    )

    parser.add_argument(
        "--overwrite-start",
        action="store_true",
        help="Overwrite existing start dates",
    )

    parser.add_argument(
        "--overwrite-finish",
        action="store_true",
        help="Overwrite existing finish dates",
    )

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write updated XML",
    )

    parser.add_argument(
        "--debug",
        action="store_true",
        help="Print all mapping attempts",
    )

    args = parser.parse_args()

    mal_path = Path(args.mal_xml)
    anidb_path = Path(args.anidb_xml)
    animap_path = Path(args.animap)

    if not mal_path.is_file():
        parser.error(
            f"MAL XML not found: {mal_path}"
        )

    if not anidb_path.is_file():
        parser.error(
            f"AniDB XML not found: {anidb_path}"
        )

    if args.overwrite and (
        args.overwrite_start
        or args.overwrite_finish
    ):
        parser.error(
            "--overwrite cannot be combined "
            "with individual overwrite flags."
        )

    overwrite_start = (
        args.overwrite
        or args.overwrite_start
    )

    overwrite_finish = (
        args.overwrite
        or args.overwrite_finish
    )

    # Prevent the report from replacing
    # an input file.
    if args.report:
        report_path = Path(args.report)

        protected_paths = {
            mal_path.resolve(),
            anidb_path.resolve(),
            animap_path.resolve(),
        }

        if args.overrides:
            protected_paths.add(
                Path(args.overrides).resolve()
            )

        if (
            report_path.resolve()
            in protected_paths
        ):
            parser.error(
                "Report path must differ "
                "from every input file."
            )

    if (
        args.refresh_animap
        or not animap_path.exists()
    ):
        download_animap(animap_path)

    print("Reading MyAnimeList XML...")

    (
        original_data,
        shows,
        blocks,
    ) = read_mal_xml(mal_path)

    print("Reading AniDB XML...")

    (
        watched_by_anime,
        stats,
    ) = read_anidb_xml(anidb_path)

    print("Reading Animap JSON...")

    animap = json.loads(
        animap_path.read_text(
            encoding="utf-8-sig"
        )
    )

    (
        explicit,
        direct,
        anime_rows,
    ) = build_animap_indexes(animap)

    overrides = load_overrides(
        args.overrides
    )

    # ========================================================
    # INPUT STATISTICS
    # ========================================================

    print()
    print("Input statistics:")

    print(
        f"  MAL anime entries:          "
        f"{len(shows)}"
    )

    print(
        f"  AniDB file records:         "
        f"{stats['file_records']}"
    )

    print(
        f"  Records with viewdate:      "
        f"{stats['records_with_viewdate']}"
    )

    print(
        f"  Duplicate episode records:  "
        f"{stats['duplicate_episode_records']}"
    )

    print(
        f"  Missing viewdate:           "
        f"{stats['missing_viewdate']}"
    )

    print(
        f"  Invalid viewdate:           "
        f"{stats['invalid_viewdate']}"
    )

    print(
        f"  Unique watched episodes:    "
        f"{stats['unique_watched_episodes']}"
    )

    print(
        f"  Distinct AniDB anime:       "
        f"{stats['distinct_anidb_anime']}"
    )

    print(
        f"  Explicit MAL mappings:      "
        f"{len(explicit)}"
    )

    print(
        f"  Direct MAL mappings:        "
        f"{len(direct)}"
    )

    print(
        f"  Manual overrides:           "
        f"{len(overrides)}"
    )

    print(
        f"  Verified movie mappings:    "
        f"{len(VERIFIED_MOVIE_EPISODES)}"
    )

    # ========================================================
    # TARGET MAL ENTRIES
    # ========================================================

    if args.mal_id is not None:
        if args.mal_id not in shows:
            parser.error(
                f"MAL ID {args.mal_id} "
                "not found."
            )

        target_ids = [args.mal_id]

    else:
        target_ids = list(shows)

    updates = {}
    report = []
    summary = collections.Counter()

    # ========================================================
    # PROCESS MAL ENTRIES
    # ========================================================

    for mal_id in target_ids:
        show = shows[mal_id]

        summary["processed"] += 1

        row = {
            "mal_id": mal_id,
            "title": show["title"],
            "episodes": show["episodes"],
            "old_start": show["start"],
            "old_finish": show["finish"],
            "mapping_source": "",
            "attempts": "",
            "anidb_ids": "",
            "selected_episodes": 0,
            "calculated_start": "",
            "calculated_finish": "",
            "new_start": show["start"],
            "new_finish": show["finish"],
            "result": "",
            "details": "",
        }

        # ====================================================
        # PRESERVE EXISTING DATES
        # ====================================================

        has_start = (
            parse_date(show["start"])
            is not None
        )

        has_finish = (
            parse_date(show["finish"])
            is not None
        )

        if (
            has_start
            and has_finish
            and not overwrite_start
            and not overwrite_finish
        ):
            row["mapping_source"] = (
                "not_needed"
            )

            row["result"] = (
                "existing_dates_preserved"
            )

            row["details"] = (
                "Both dates already exist."
            )

            summary[
                "existing_dates_preserved"
            ] += 1

            report.append(row)

            if args.debug:
                print()
                print(
                    f"MAL {mal_id}: "
                    f"{show['title']}"
                )

                print(
                    "  SKIP: existing dates "
                    "preserved"
                )

                print(
                    f"  Start: {show['start']}"
                )

                print(
                    f"  Finish: {show['finish']}"
                )

            continue

        # ====================================================
        # BUILD CANDIDATE MAPPINGS
        # ====================================================

        attempts = build_mapping_attempts(
            mal_id=mal_id,
            shows=shows,
            explicit=explicit,
            direct=direct,
            anime_rows=anime_rows,
            overrides=overrides,
            infer_specials=args.infer_specials,
        )

        if args.debug:
            print()
            print("=" * 60)

            print(
                f"MAL {mal_id}: "
                f"{show['title']}"
            )

            print(
                f"  MAL type: "
                f"{show['type']}"
            )

            print(
                f"  MAL episodes: "
                f"{show['episodes']}"
            )

            print(
                f"  Mapping attempts: "
                f"{len(attempts)}"
            )

        # ====================================================
        # TRY CANDIDATES IN ORDER
        # ====================================================

        chosen_source = None
        chosen_parts = None
        chosen_records = None

        attempt_messages = []

        last_failure = "no_safe_mapping"

        for source, original_parts in attempts:
            (
                expanded_parts,
                logical_count,
                expansion_reason,
            ) = expand_candidate(
                original_parts,
                anime_rows,
            )

            if expanded_parts is None:
                parts = original_parts
                records = []
                valid = False
                reason = expansion_reason

            else:
                parts = expanded_parts

                records = select_watched_episodes(
                    parts,
                    watched_by_anime,
                )

                valid, reason = validate_selection(
                    show,
                    records,
                    logical_count,
                )

            attempt_messages.append(
                f"{source}: "
                f"{len(records)} watched episodes; "
                f"{logical_count} logical episodes "
                f"({reason})"
            )

            # Debug output.

            if args.debug:
                print()

                print(
                    f"  Attempt: {source}"
                )

                for part in parts:
                    aid = part["anidb_id"]

                    print(
                        "    Part: "
                        f"AniDB={aid} "
                        f"kind={part['kind']} "
                        f"range={part['start']}-"
                        f"{part['end']} "
                        f"episode_id="
                        f"{part['episode_id']} "
                        f"combined="
                        f"{part.get('combined', False)}"
                    )

                    print(
                        "    Available watched "
                        "episodes: "
                        f"{len(watched_by_anime.get(aid, []))}"
                    )

                print(
                    f"    Mapping logical episodes: "
                    f"{logical_count}"
                )

                print(
                    f"    Selected: "
                    f"{len(records)}"
                )

                for record in records:
                    print(
                        "      "
                        f"AniDB={record['aid']} "
                        f"ep={record['episode_number']} "
                        f"ep_id={record['episode_id']} "
                        f"date={record['date']}"
                    )

                print(
                    f"    Result: {reason}"
                )

            # Reject invalid candidate.

            if not valid:
                last_failure = reason

                if args.debug:
                    print(
                        "    Trying next mapping "
                        "candidate..."
                    )

                continue

            # Accept valid candidate.

            chosen_source = source
            chosen_parts = parts
            chosen_records = records

            break

        row["attempts"] = "; ".join(
            attempt_messages
        )

        # ====================================================
        # NO CANDIDATE SUCCEEDED
        # ====================================================

        if chosen_source is None:
            row["result"] = last_failure

            row["details"] = (
                "; ".join(attempt_messages)
                if attempt_messages
                else "No safe mapping resolved."
            )

            summary[last_failure] += 1

            report.append(row)

            if args.debug:
                print()

                print(
                    f"  FINAL SKIP: "
                    f"{last_failure}"
                )

            continue

        # ====================================================
        # SUCCESSFUL MAPPING
        # ====================================================

        aids = sorted(
            {
                part["anidb_id"]
                for part in chosen_parts
            }
        )

        (
            calculated_start,
            calculated_finish,
        ) = calculate_dates(
            show,
            chosen_records,
        )

        row["mapping_source"] = (
            chosen_source
        )

        row["anidb_ids"] = ",".join(
            str(aid)
            for aid in aids
        )

        row["selected_episodes"] = len(
            chosen_records
        )

        row["calculated_start"] = (
            calculated_start
        )

        row["calculated_finish"] = (
            calculated_finish
        )

        # ====================================================
        # APPLY DATE POLICY
        # ====================================================

        changes, messages = choose_updates(
            show=show,
            calculated_start=calculated_start,
            calculated_finish=calculated_finish,
            overwrite_start=overwrite_start,
            overwrite_finish=overwrite_finish,
        )

        if changes:
            updates[mal_id] = changes

            row["new_start"] = changes.get(
                "start",
                show["start"],
            )

            row["new_finish"] = changes.get(
                "finish",
                show["finish"],
            )

            row["result"] = "changed"

            row["details"] = "; ".join(
                messages
            )

            summary["changed_entries"] += 1

            summary["changed_date_values"] += (
                len(changes)
            )

            summary[
                f"success_{chosen_source}"
            ] += 1

        else:
            row["result"] = "no_change"

            row["details"] = "; ".join(
                messages
            )

            summary["no_change"] += 1

        report.append(row)

        # ====================================================
        # SUCCESS DEBUG OUTPUT
        # ====================================================

        if args.debug:
            print()

            print(
                f"  Successful mapping: "
                f"{chosen_source}"
            )

            print(
                f"  Calculated start: "
                f"{calculated_start}"
            )

            print(
                f"  Calculated finish: "
                f"{calculated_finish}"
            )

            for message in messages:
                print(f"  {message}")

        elif changes:
            for message in messages:
                if "->" in message:
                    print(
                        f"MAL {mal_id}: "
                        f"{message}"
                    )

    # ========================================================
    # OUTPUT XML PATH
    # ========================================================

    if args.output:
        output_path = Path(args.output)

    else:
        output_path = mal_path.with_name(
            f"{mal_path.stem}_dated"
            f"{mal_path.suffix}"
        )

    # Protect all input files and the report.
    protected_paths = {
        mal_path.resolve(),
        anidb_path.resolve(),
        animap_path.resolve(),
    }

    if args.overrides:
        protected_paths.add(
            Path(args.overrides).resolve()
        )

    if args.report:
        protected_paths.add(
            Path(args.report).resolve()
        )

    # ========================================================
    # WRITE UPDATED XML
    # ========================================================

    if args.apply:
        if (
            output_path.resolve()
            in protected_paths
        ):
            raise ValueError(
                "Output path must differ "
                "from all inputs and the report."
            )

        updated_data = apply_xml_updates(
            original_data,
            blocks,
            updates,
        )

        # Check XML syntax without
        # reserializing the document.
        ET.fromstring(updated_data)

        output_path.write_bytes(
            updated_data
        )

        summary["xml_blocks_written"] = len(
            updates
        )

        # Every written block with date
        # changes receives update_on_import=1.
        summary["update_on_import_flags"] = len(
            updates
        )

        print()

        print(
            f"Updated XML written to: "
            f"{output_path}"
        )

    else:
        print()

        print(
            "DRY RUN — no XML file "
            "was written."
        )

        print(
            "Add --apply to write "
            "the updated XML."
        )

    # ========================================================
    # WRITE CSV REPORT
    # ========================================================

    if args.report:
        write_report(
            args.report,
            report,
        )

        print(
            f"CSV report written to: "
            f"{args.report}"
        )

    print_summary(summary)


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print(
            "\nInterrupted.",
            file=sys.stderr,
        )
        sys.exit(130)

    except Exception as exc:
        print(
            f"\nERROR: {exc}",
            file=sys.stderr,
        )
        sys.exit(1)