#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
IPTV-Sources main program.

Publication scope:
- Mainland CCTV numbered channels.
- Mainland provincial-level satellite channels.
- Hong Kong, Macao and Taiwan channels.

Unknown channels and mainland city/county channels are rejected.

Outputs:
- cctv.m3u
- mainland-satellite.m3u
- hk-macau-taiwan.m3u
- all.m3u
- collected_sources.json
- run-summary.json
"""

import os
import sys
import re
import json
import gzip
import time
import argparse
import logging
import xml.etree.ElementTree as ET

from collections import defaultdict
from urllib.parse import urlparse

import requests

from collector import IPTVSourceCollector
from checker import IPTVSourceChecker
from channel_policy import classify_allowed_channel


# ============================================================
# Logging
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(
            os.path.join(BASE_DIR, "iptv_update.log"),
            encoding="utf-8"
        ),
        logging.StreamHandler(sys.stdout)
    ]
)

logger = logging.getLogger("IPTV-Main")


# ============================================================
# Configuration
# ============================================================

def load_config():
    """Load config.json."""

    config_path = os.path.join(BASE_DIR, "config.json")

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)

        if not isinstance(config, dict):
            raise ValueError("config.json 顶层必须是 JSON 对象")

        if not isinstance(config.get("sources", []), list):
            raise ValueError("config.json 的 sources 必须是数组")

        logger.info("Configuration loaded: %s", config_path)
        return config

    except Exception:
        logger.exception("Failed to load configuration")
        raise


# ============================================================
# URL helpers
# ============================================================

SUPPORTED_SCHEMES = {
    "http",
    "https",
    "rtmp",
    "rtmps",
    "rtsp",
    "rtsps",
    "udp",
    "rtp",
    "mms"
}


def is_stream_url(value):
    """Return True if value looks like a supported stream URL."""

    value = str(value or "").strip()

    if not value:
        return False

    try:
        parsed = urlparse(value)
        return parsed.scheme.lower() in SUPPORTED_SCHEMES
    except Exception:
        return False


def clean_url(value):
    """Remove surrounding whitespace and reject malformed URL strings."""

    value = str(value or "").strip()

    if not value:
        return ""

    if any(char in value for char in ("\r", "\n", "\0")):
        return ""

    if not is_stream_url(value):
        return ""

    return value


# ============================================================
# M3U parsing
# ============================================================

_EXTINF_ATTR_PATTERN = re.compile(
    r'([\w-]+)\s*=\s*"([^"]*)"'
)


def parse_extinf(extinf_line):
    """Parse an EXTINF line into an info dictionary."""

    info = {}

    if not str(extinf_line).lstrip().startswith("#EXTINF"):
        return info

    parts = extinf_line.split(",", 1)

    if len(parts) == 2:
        info["title"] = parts[1].strip()

    attrs_part = parts[0]

    for key, value in _EXTINF_ATTR_PATTERN.findall(attrs_part):
        info[key] = value

    return info


def _channel_identity(info):
    """Get a stable channel identity from EXTINF metadata."""

    for key in ("tvg-id", "tvg-name", "title"):
        value = str(info.get(key, "") or "").strip()

        if value:
            return value

    return ""


def _merge_channel_info(target, incoming):
    """Fill missing metadata without overwriting existing values."""

    for key, value in incoming.items():
        if value and not target.get(key):
            target[key] = value


def parse_m3u_file(filepath):
    """
    Parse an M3U file.

    Return format:
        {
            channel_id: [info_dict, [url1, url2, ...]]
        }

    #EXTBURL entries are associated with the preceding channel URL.
    Duplicate channel identities are merged.
    """

    logger.info("Parsing M3U: %s", filepath)

    channels = {}

    try:
        with open(
            filepath,
            "r",
            encoding="utf-8-sig",
            errors="replace"
        ) as f:
            lines = f.readlines()

    except Exception:
        logger.exception("Failed to read M3U: %s", filepath)
        return channels

    if not lines:
        return channels

    if not any(
        line.strip().startswith("#EXTM3U")
        for line in lines[:5]
    ):
        logger.warning("Invalid M3U file: %s", filepath)
        return channels

    current_info = None
    current_channel_id = None

    for raw_line in lines:

        line = raw_line.strip()

        if not line:
            continue

        if line.startswith("#EXTINF"):
            current_info = parse_extinf(line)
            current_channel_id = None
            continue

        # Backup URL for the most recently parsed channel.
        if line.startswith("#EXTBURL:"):

            backup_url = clean_url(
                line.split(":", 1)[1]
            )

            if (
                backup_url
                and current_channel_id
                and current_channel_id in channels
            ):
                channels[current_channel_id][1].append(
                    backup_url
                )

            continue

        # Other M3U directives are not stream URLs.
        if line.startswith("#"):
            continue

        # A normal URL belongs to the pending EXTINF entry.
        if current_info is not None:

            channel_id = _channel_identity(current_info)
            stream_url = clean_url(line)

            if not channel_id or not stream_url:
                current_info = None
                current_channel_id = None
                continue

            if channel_id not in channels:
                channels[channel_id] = [
                    current_info.copy(),
                    []
                ]
            else:
                _merge_channel_info(
                    channels[channel_id][0],
                    current_info
                )

            channels[channel_id][1].append(stream_url)

            current_channel_id = channel_id
            current_info = None
            continue

        # Ignore URLs not associated with an EXTINF entry.

    # Deduplicate URLs within each channel.
    for channel_id, item in channels.items():
        item[1] = list(dict.fromkeys(item[1]))

    logger.info(
        "Parsed %d channels from %s",
        len(channels),
        filepath
    )

    return channels


# ============================================================
# Channel name normalization
# ============================================================

_CCTV_NAME_PATTERN = re.compile(
    r"^\s*(?:cctv|中央电视台|央视)"
    r"[\s._-]*"
    r"(5\+|0?[1-9]|1[0-7])"
    r"(?!\d)",
    re.IGNORECASE
)


def normalize_channel_name(name, config):
    """
    Normalize channel names using config mappings.

    CCTV names are handled separately so that CCTV-1 cannot
    accidentally match CCTV-10 through CCTV-17.
    """

    if not name:
        return name

    original = str(name).strip()
    mapping = config.get("channel_name_map", {})

    # Exact CCTV number handling.
    cctv_match = _CCTV_NAME_PATTERN.match(original)

    if cctv_match:
        number = cctv_match.group(1).replace(" ", "")

        if number == "5+":
            return "CCTV-5+ 体育赛事"

        number = str(int(number))

        # Prefer the configured display name for this exact channel.
        expected = f"CCTV-{number}"

        for normalized_name in mapping.values():
            if str(normalized_name).upper().startswith(
                expected.upper()
            ):
                return normalized_name

        return f"CCTV-{number}"

    name_lower = original.casefold()

    # Other configured mappings.
    for pattern, normalized_name in mapping.items():

        # CCTV patterns have already been handled above.
        if str(pattern).lower().startswith("cctv"):
            continue

        try:
            if re.search(pattern, name_lower, re.IGNORECASE):
                return normalized_name

        except re.error:
            logger.warning(
                "Invalid channel_name_map regex: %s",
                pattern
            )

    return original


# ============================================================
# EPG
# ============================================================

def download_and_parse_epg(config):
    """Download and parse configured XMLTV EPG sources."""

    epg_urls = config.get("epg_urls", [])

    if not epg_urls:
        logger.info("No EPG sources configured")
        return {}

    epg_data = {}

    logger.info("Starting EPG download")

    for epg_url in epg_urls:

        try:
            logger.info("Downloading EPG: %s", epg_url)

            response = requests.get(
                epg_url,
                timeout=(15, 120)
            )

            response.raise_for_status()

            content = response.content

            # Detect gzip by URL suffix or gzip magic bytes.
            if (
                str(epg_url).lower().split("?", 1)[0].endswith(".gz")
                or content.startswith(b"\x1f\x8b")
            ):
                content = gzip.decompress(content)

            root = ET.fromstring(content)

            count = 0

            for channel in root.findall(".//channel"):

                channel_id = str(
                    channel.get("id", "")
                ).strip()

                if not channel_id:
                    continue

                display_name = channel.find("display-name")
                icon = channel.find("icon")

                name = (
                    display_name.text.strip()
                    if display_name is not None
                    and display_name.text
                    else ""
                )

                icon_url = (
                    icon.get("src", "").strip()
                    if icon is not None
                    else ""
                )

                if channel_id not in epg_data:

                    epg_data[channel_id] = {
                        "id": channel_id,
                        "name": name,
                        "icon": icon_url
                    }

                    count += 1

                else:

                    if (
                        not epg_data[channel_id]["name"]
                        and name
                    ):
                        epg_data[channel_id]["name"] = name

                    if (
                        not epg_data[channel_id]["icon"]
                        and icon_url
                    ):
                        epg_data[channel_id]["icon"] = icon_url

            logger.info(
                "EPG source parsed: %s, %d new channels",
                epg_url,
                count
            )

        except Exception:
            logger.exception(
                "Failed to process EPG source: %s",
                epg_url
            )
            continue

    logger.info(
        "EPG processing completed: %d channels",
        len(epg_data)
    )

    return epg_data


def simplify_epg_name(name):
    """Normalize a name for conservative exact EPG matching."""

    if not name:
        return ""

    value = str(name).casefold()

    return re.sub(
        r"[\s._\-+·・()（）【】\[\]]+",
        "",
        value
    )


def match_channels_with_epg(sources_data, epg_data, config):
    """
    Match EPG information.

    EPG matching only fills tvg-id and tvg-logo.
    It never determines whether a channel is allowed.
    """

    if not epg_data:
        return sources_data

    logger.info("Starting EPG matching")

    epg_index = defaultdict(list)

    for epg_id, data in epg_data.items():

        name = simplify_epg_name(
            data.get("name", "")
        )

        if name:
            epg_index[name].append(epg_id)

    matched_count = 0

    for channel_id, data in sources_data.items():

        info = data.get("info", {})

        title = (
            info.get("title")
            or info.get("tvg-name")
            or channel_id
        )

        normalized_title = normalize_channel_name(
            title,
            config
        )

        if normalized_title:
            info["title"] = normalized_title

        # Existing exact EPG ID is preferred.
        existing_id = str(
            info.get("tvg-id", "")
        ).strip()

        if existing_id in epg_data:

            epg_item = epg_data[existing_id]

            if (
                not info.get("tvg-logo")
                and epg_item.get("icon")
            ):
                info["tvg-logo"] = epg_item["icon"]

            matched_count += 1
            continue

        # Exact normalized display-name match only.
        simple_title = simplify_epg_name(
            normalized_title or title
        )

        candidates = epg_index.get(simple_title, [])

        if len(candidates) == 1:

            epg_id = candidates[0]

            info["tvg-id"] = epg_id

            if (
                not info.get("tvg-logo")
                and epg_data[epg_id].get("icon")
            ):
                info["tvg-logo"] = epg_data[epg_id]["icon"]

            matched_count += 1

    logger.info(
        "EPG matching completed: %d channels",
        matched_count
    )

    return sources_data


# ============================================================
# Source filtering
# ============================================================

def should_exclude_channel(info, url, config):
    """Exclude configured source URLs and malformed metadata."""

    url = str(url or "")

    for excluded_source in config.get(
        "excluded_sources",
        []
    ):

        if excluded_source and excluded_source.casefold() in url.casefold():
            return True

    if not clean_url(url):
        return True

    return False


# ============================================================
# Channel identity and whitelist
# ============================================================

def get_channel_category(info, fallback_name=""):
    """Determine channel category using channel_policy.py."""

    info = info or {}

    title = (
        info.get("title")
        or info.get("tvg-name")
        or fallback_name
    )

    group = info.get("group-title", "")

    return classify_allowed_channel(
        title,
        group,
        info
    )


# ============================================================
# Source result compatibility
# ============================================================

def unpack_checked_source(source):
    """
    Support the current checker tuple format and legacy dict format.

    Current checker format:
        (url, is_valid, latency)

    Legacy format:
        {"url": ..., "valid": ..., "latency": ...}
    """

    if isinstance(source, dict):

        url = source.get("url", "")
        valid = bool(source.get("valid", False))
        latency = source.get("latency", float("inf"))

    elif isinstance(source, (tuple, list)) and len(source) >= 3:

        url, valid, latency = source[:3]
        valid = bool(valid)

    else:
        return "", False, float("inf")

    url = clean_url(url)

    try:
        latency = float(latency)
    except (TypeError, ValueError):
        latency = float("inf")

    if latency < 0:
        latency = float("inf")

    return url, valid, latency


# ============================================================
# Source aggregation
# ============================================================

def organize_channels(sources_data, config):
    """
    Aggregate sources by normalized channel identity.

    - Accepts checker.py tuple results.
    - Also accepts legacy dictionary results.
    - Rejects channels outside channel_policy.py.
    - Merges all valid URLs.
    - Deduplicates URLs.
    - Sorts by measured latency.
    - Keeps at most two URLs per channel.
    """

    logger.info("Starting channel aggregation")

    channels_by_name = {}

    for channel_id, data in sources_data.items():

        if not isinstance(data, dict):
            continue

        info = data.get("info", {})

        if not isinstance(info, dict):
            info = {}

        info = info.copy()

        title = (
            info.get("title")
            or info.get("tvg-name")
            or channel_id
        )

        if not title:
            continue

        title = normalize_channel_name(
            title,
            config
        )

        info["title"] = title

        category = get_channel_category(
            info,
            title
        )

        # Strict whitelist: reject everything else.
        if category is None:
            continue

        info["group-title"] = category

        valid_sources = []

        for source in data.get("sources", []):

            url, is_valid, latency = unpack_checked_source(
                source
            )

            if not url or not is_valid:
                continue

            if should_exclude_channel(
                info,
                url,
                config
            ):
                continue

            valid_sources.append(
                (url, latency)
            )

        if not valid_sources:
            continue

        # Use normalized title as aggregation key.
        key = simplify_epg_name(title)

        if not key:
            continue

        if key not in channels_by_name:

            channels_by_name[key] = {
                "info": info.copy(),
                "sources": []
            }

        existing = channels_by_name[key]

        # Fill missing metadata only.
        _merge_channel_info(
            existing["info"],
            info
        )

        # Keep the policy-derived group, not an input group.
        existing["info"]["group-title"] = category

        existing["sources"].extend(
            valid_sources
        )

    # Deduplicate and rank URLs.
    for key, data in channels_by_name.items():

        source_map = {}

        for url, latency in data["sources"]:

            if (
                url not in source_map
                or latency < source_map[url]
            ):
                source_map[url] = latency

        ranked_sources = sorted(
            source_map.items(),
            key=lambda item: (
                item[1],
                item[0]
            )
        )

        best_sources = ranked_sources[:2]

        data["sources"] = [
            url
            for url, latency in best_sources
        ]

        data["latency"] = (
            best_sources[0][1]
            if best_sources
            else float("inf")
        )

    channels_by_name = {
        key: value
        for key, value in channels_by_name.items()
        if value["sources"]
    }

    logger.info(
        "Channel aggregation completed: %d channels",
        len(channels_by_name)
    )

    return channels_by_name


# ============================================================
# Sorting and output grouping
# ============================================================

CATEGORY_ORDER = {
    "中国大陆 · 央视": 0,
    "中国大陆 · 卫视": 1,
    "港澳台": 2,
}


def sort_channels_by_category(channels, config=None):
    """Apply whitelist again and sort channels by category."""

    result = []

    for channel_name, data in channels.items():

        info = data.get("info", {})

        title = (
            info.get("title")
            or info.get("tvg-name")
            or channel_name
        )

        category = get_channel_category(
            info,
            title
        )

        if category is None:
            continue

        info["group-title"] = category

        result.append(
            (channel_name, data)
        )

    result.sort(
        key=lambda item: (
            CATEGORY_ORDER.get(
                item[1]["info"].get("group-title"),
                99
            ),
            item[1]["info"].get("title", item[0]).casefold()
        )
    )

    return result


def split_channels_by_category(sorted_channels):
    """Split channels into the three publication groups."""

    groups = {
        "cctv": [],
        "mainland_satellite": [],
        "hk_macau_taiwan": [],
    }

    for item in sorted_channels:

        info = item[1]["info"]
        category = info.get("group-title")

        if category == "中国大陆 · 央视":
            groups["cctv"].append(item)

        elif category == "中国大陆 · 卫视":
            groups["mainland_satellite"].append(item)

        elif category == "港澳台":
            groups["hk_macau_taiwan"].append(item)

    return groups


# ============================================================
# M3U generation
# ============================================================

def normalize_referrer(value):
    """Normalize HTTP referrer URLs."""

    value = str(value or "").strip()

    if not value:
        return value

    if value.startswith("//"):
        value = "https:" + value

    elif not re.match(
        r"^[a-zA-Z][a-zA-Z0-9+.-]*://",
        value
    ):
        value = "https://" + value

    if re.match(
        r"^https?://[^/?#]+$",
        value
    ):
        value += "/"

    return value


def build_extinf(info):
    """Build a safe EXTINF line."""

    attrs = []

    for key, value in info.items():

        if key == "title" or value is None:
            continue

        if key == "http-referrer":
            value = normalize_referrer(value)

        value = str(value)

        # Prevent malformed EXTINF attributes.
        value = value.replace('"', "'")
        value = value.replace("\r", "")
        value = value.replace("\n", "")

        attrs.append(
            f'{key}="{value}"'
        )

    attrs_str = " ".join(attrs)

    title = str(
        info.get("title", "")
    )

    title = title.replace("\r", "")
    title = title.replace("\n", "")
    title = title.replace(",", " ")

    if attrs_str:
        return f"#EXTINF:-1 {attrs_str},{title}"

    return f"#EXTINF:-1,{title}"


def generate_m3u(sorted_channels, output_path):
    """Generate one M3U playlist."""

    logger.info(
        "Generating M3U: %s",
        output_path
    )

    output_parent = os.path.dirname(output_path)

    if output_parent:
        os.makedirs(
            output_parent,
            exist_ok=True
        )

    written = 0

    with open(
        output_path,
        "w",
        encoding="utf-8",
        newline="\n"
    ) as f:

        f.write("#EXTM3U\n")

        for channel_name, data in sorted_channels:

            info = data.get("info", {})
            sources = data.get("sources", [])

            if not sources:
                continue

            # Final whitelist check before publication.
            category = get_channel_category(
                info,
                channel_name
            )

            if category is None:
                continue

            info["group-title"] = category

            usable_sources = []

            for source in sources:
                url = clean_url(source)

                if (
                    url
                    and not should_exclude_channel(
                        info,
                        url,
                        {}
                    )
                ):
                    usable_sources.append(url)

            usable_sources = list(
                dict.fromkeys(usable_sources)
            )[:2]

            if not usable_sources:
                continue

            f.write(
                build_extinf(info) + "\n"
            )

            # Primary source.
            f.write(
                usable_sources[0] + "\n"
            )

            # Secondary source.
            if len(usable_sources) > 1:
                f.write(
                    "#EXTBURL:" + usable_sources[1] + "\n"
                )

            written += 1

    logger.info(
        "M3U generated: %s, %d channels",
        output_path,
        written
    )

    return written


def generate_all_playlists(sorted_channels, output_dir):
    """Generate all four playlists."""

    os.makedirs(
        output_dir,
        exist_ok=True
    )

    groups = split_channels_by_category(
        sorted_channels
    )

    outputs = {
        "cctv.m3u": groups["cctv"],
        "mainland-satellite.m3u":
            groups["mainland_satellite"],
        "hk-macau-taiwan.m3u":
            groups["hk_macau_taiwan"],
        "all.m3u": sorted_channels,
    }

    summary = {}

    for filename, channels in outputs.items():

        output_path = os.path.join(
            output_dir,
            filename
        )

        summary[filename] = generate_m3u(
            channels,
            output_path
        )

    return summary


# ============================================================
# JSON output
# ============================================================

def save_check_results(check_results, output_dir):
    """Save checker results as JSON."""

    serializable = {}

    for channel_id, result in check_results.items():

        serializable[channel_id] = {
            "info": result.get("info", {}),
            "sources": []
        }

        for source in result.get("sources", []):

            url, valid, latency = unpack_checked_source(
                source
            )

            if latency == float("inf"):
                latency = -1

            serializable[channel_id]["sources"].append({
                "url": url,
                "valid": bool(valid),
                "latency": latency
            })

    output_path = os.path.join(
        output_dir,
        "collected_sources.json"
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as f:

        json.dump(
            serializable,
            f,
            ensure_ascii=False,
            indent=2
        )

    logger.info(
        "Check results saved: %s",
        output_path
    )


def save_run_summary(summary, output_dir):
    """Save a machine-readable run summary."""

    output_path = os.path.join(
        output_dir,
        "run-summary.json"
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as f:

        json.dump(
            summary,
            f,
            ensure_ascii=False,
            indent=2
        )

    logger.info(
        "Run summary saved: %s",
        output_path
    )


# ============================================================
# Main workflow
# ============================================================

def main():

    parser = argparse.ArgumentParser(
        description="IPTV collection, checking and whitelist publishing"
    )

    parser.add_argument(
        "--no-check",
        action="store_true",
        help="Skip stream checking (development only)"
    )

    parser.add_argument(
        "--no-epg",
        action="store_true",
        help="Skip EPG processing"
    )

    parser.add_argument(
        "--max-channels",
        type=int,
        default=0,
        help="Maximum number of channels for testing"
    )

    args = parser.parse_args()

    if args.max_channels < 0:
        parser.error("--max-channels 不能小于 0")

    start_time = time.time()

    logger.info("=" * 60)
    logger.info("Starting IPTV processing")
    logger.info("=" * 60)

    try:

        # ----------------------------------------------------
        # 1. Load configuration
        # ----------------------------------------------------

        config = load_config()

        logger.info(
            "Configured source count: %d",
            len(config.get("sources", []))
        )

        output_dir_setting = config.get(
            "output_dir",
            "data/output"
        )

        if os.path.isabs(output_dir_setting):
            output_dir = output_dir_setting
        else:
            output_dir = os.path.join(
                BASE_DIR,
                output_dir_setting
            )

        os.makedirs(
            output_dir,
            exist_ok=True
        )

        # ----------------------------------------------------
        # 2. Collect sources
        # ----------------------------------------------------

        collector = IPTVSourceCollector(
            config
        )

        source_files = collector.collect()

        logger.info(
            "Collection completed: %d files",
            len(source_files)
        )

        if not source_files:
            raise RuntimeError(
                "没有成功下载任何直播源文件"
            )

        # ----------------------------------------------------
        # 3. Parse and merge source files
        # ----------------------------------------------------

        all_channels = {}

        for filepath in source_files:

            channels = parse_m3u_file(
                filepath
            )

            for channel_id, (info, urls) in channels.items():

                if channel_id not in all_channels:

                    all_channels[channel_id] = [
                        info.copy(),
                        list(urls)
                    ]

                else:

                    _merge_channel_info(
                        all_channels[channel_id][0],
                        info
                    )

                    all_channels[channel_id][1].extend(
                        urls
                    )

            # Enforce max channel count during collection.
            if (
                args.max_channels > 0
                and len(all_channels) >= args.max_channels
            ):

                all_channels = dict(
                    list(all_channels.items())[:args.max_channels]
                )

                logger.info(
                    "Reached max channel limit: %d",
                    args.max_channels
                )

                break

        # Deduplicate collected URLs.
        for channel_id, item in all_channels.items():

            item[1] = list(
                dict.fromkeys(
                    url
                    for raw_url in item[1]
                    if (url := clean_url(raw_url))
                )
            )

        logger.info(
            "Parsed %d unique channel IDs",
            len(all_channels)
        )

        if not all_channels:
            raise RuntimeError(
                "没有解析到有效频道"
            )

        # ----------------------------------------------------
        # 4. Check streams or create unchecked results
        # ----------------------------------------------------

        if not args.no_check:

            logger.info("Starting stream checker")

            checker = IPTVSourceChecker(
                config
            )

            check_results = checker.check(
                all_channels
            )

            save_check_results(
                check_results,
                output_dir
            )

        else:

            logger.warning(
                "Stream checking disabled. "
                "Unchecked URLs will be published. "
                "仅建议用于开发测试。"
            )

            check_results = {}

            for channel_id, (info, urls) in all_channels.items():

                check_results[channel_id] = {
                    "info": info,
                    "sources": [
                        (
                            url,
                            True,
                            float("inf")
                        )
                        for url in urls
                    ]
                }

            save_check_results(
                check_results,
                output_dir
            )

        if not check_results:
            raise RuntimeError(
                "没有得到任何直播源检测结果"
            )

        # ----------------------------------------------------
        # 5. EPG processing
        # ----------------------------------------------------

        if not args.no_epg:

            epg_data = download_and_parse_epg(
                config
            )

            check_results = match_channels_with_epg(
                check_results,
                epg_data,
                config
            )

        else:

            logger.info("EPG processing skipped")

        # ----------------------------------------------------
        # 6. Aggregate channels
        # ----------------------------------------------------

        channels_by_name = organize_channels(
            check_results,
            config
        )

        # ----------------------------------------------------
        # 7. Apply whitelist and sort
        # ----------------------------------------------------

        sorted_channels = sort_channels_by_category(
            channels_by_name,
            config
        )

        logger.info(
            "Whitelisted channel count: %d",
            len(sorted_channels)
        )

        if not sorted_channels:
            raise RuntimeError(
                "没有频道通过白名单和线路有效性筛选，未生成空白播放列表"
            )

        # ----------------------------------------------------
        # 8. Generate four playlists
        # ----------------------------------------------------

        playlist_summary = generate_all_playlists(
            sorted_channels,
            output_dir
        )

        # ----------------------------------------------------
        # 9. Generate run summary
        # ----------------------------------------------------

        category_counts = {
            "中国大陆 · 央视": 0,
            "中国大陆 · 卫视": 0,
            "港澳台": 0
        }

        for channel_name, data in sorted_channels:

            category = data["info"].get(
                "group-title"
            )

            if category in category_counts:
                category_counts[category] += 1

        elapsed = time.time() - start_time

        summary = {
            "status": "success",
            "elapsed_seconds": round(elapsed, 2),
            "collected_channel_ids": len(all_channels),
            "checked_channel_ids": len(check_results),
            "published_channels": len(sorted_channels),
            "category_counts": category_counts,
            "playlists": playlist_summary,
            "stream_check_enabled": not args.no_check,
            "epg_enabled": not args.no_epg,
            "generated_at": time.strftime(
                "%Y-%m-%d %H:%M:%S",
                time.localtime()
            )
        }

        save_run_summary(
            summary,
            output_dir
        )

        # ----------------------------------------------------
        # 10. Final report
        # ----------------------------------------------------

        logger.info("=" * 60)
        logger.info("IPTV processing completed")
        logger.info("Elapsed: %.2f seconds", elapsed)

        logger.info(
            "CCTV: %d",
            category_counts["中国大陆 · 央视"]
        )

        logger.info(
            "Mainland satellite: %d",
            category_counts["中国大陆 · 卫视"]
        )

        logger.info(
            "Hong Kong/Macao/Taiwan: %d",
            category_counts["港澳台"]
        )

        logger.info(
            "Total published: %d",
            len(sorted_channels)
        )

        logger.info(
            "Output directory: %s",
            output_dir
        )

        logger.info("=" * 60)

    except Exception:

        logger.exception(
            "IPTV processing failed"
        )

        sys.exit(1)


if __name__ == "__main__":
    main()
