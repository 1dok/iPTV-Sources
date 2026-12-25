
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
IPTV-Sources main program.

Publication scope:
1. Mainland CCTV numbered channels.
2. Mainland provincial-level satellite channels.
3. Hong Kong, Macao and Taiwan channels.

Unknown channels and mainland city/county channels are rejected.

Outputs:
- cctv.m3u
- mainland-satellite.m3u
- hk-macau-taiwan.m3u
- all.m3u
"""

import os
import sys
import re
import json
import gzip
import time
import html
import argparse
import logging
import xml.etree.ElementTree as ET

from collections import defaultdict

import requests

from collector import IPTVSourceCollector
from checker import IPTVSourceChecker
from channel_policy import classify_allowed_channel


# ============================================================
# Logging
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(
            "iptv_update.log",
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

    config_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "config.json"
    )

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)

        logger.info("Configuration loaded: %s", config_path)

        return config

    except Exception:
        logger.exception("Failed to load configuration")
        sys.exit(1)


# ============================================================
# M3U parsing
# ============================================================

def parse_extinf(extinf_line):
    """Parse an EXTINF line."""

    info = {}

    if not extinf_line.startswith("#EXTINF"):
        return info

    parts = extinf_line.split(",", 1)

    if len(parts) > 1:
        info["title"] = parts[1].strip()

    attrs_part = parts[0]

    pattern = r'([\w-]+)\s*=\s*"([^"]*)"'

    for key, value in re.findall(pattern, attrs_part):
        info[key] = value

    return info


def parse_m3u_file(filepath):
    """Parse M3U file and return {channel_id: [info, urls]}."""

    logger.info("Parsing M3U: %s", filepath)

    channels = {}

    try:
        with open(
            filepath,
            "r",
            encoding="utf-8-sig",
            errors="ignore"
        ) as f:
            lines = f.readlines()

    except Exception:
        logger.exception("Failed to read M3U: %s", filepath)
        return channels

    if not lines:
        return channels

    if not lines[0].strip().startswith("#EXTM3U"):
        logger.warning("Invalid M3U file: %s", filepath)
        return channels

    current_info = None

    for raw_line in lines[1:]:

        line = raw_line.strip()

        if not line:
            continue

        if line.startswith("#EXTINF"):

            current_info = parse_extinf(line)

            if not current_info:
                current_info = None

            continue

        if line.startswith("#"):
            continue

        if current_info is None:
            continue

        channel_id = (
            current_info.get("tvg-id")
            or current_info.get("tvg-name")
            or current_info.get("title")
        )

        if not channel_id:
            current_info = None
            continue

        if channel_id not in channels:

            channels[channel_id] = [
                current_info.copy(),
                []
            ]

        channels[channel_id][1].append(line)

        current_info = None

    logger.info(
        "Parsed %d channels from %s",
        len(channels),
        filepath
    )

    return channels


# ============================================================
# Channel name normalization
# ============================================================

def normalize_channel_name(name, config):
    """Normalize channel display names using config mappings."""

    if not name:
        return name

    mapping = config.get("channel_name_map", {})

    name_lower = name.casefold()

    for pattern, normalized_name in mapping.items():

        try:
            if re.search(pattern, name_lower, re.IGNORECASE):
                return normalized_name

        except re.error:
            logger.warning(
                "Invalid channel_name_map regex: %s",
                pattern
            )

    return name


# ============================================================
# EPG
# ============================================================

def download_and_parse_epg(config):
    """Download and parse XMLTV EPG sources."""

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

            if epg_url.lower().endswith(".gz"):

                try:
                    content = gzip.decompress(content)

                except Exception:
                    logger.exception(
                        "EPG gzip decompression failed: %s",
                        epg_url
                    )
                    continue

            root = ET.fromstring(content)

            count = 0

            for channel in root.findall(".//channel"):

                channel_id = channel.get("id")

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
                    icon.get("src", "")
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
                        not epg_data[channel_id]["icon"]
                        and icon_url
                    ):
                        epg_data[channel_id]["icon"] = icon_url

            logger.info(
                "EPG source parsed: %s, %d channels",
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
    """Normalize a name for conservative EPG matching."""

    if not name:
        return ""

    value = name.casefold()

    value = re.sub(
        r"[\s._\-+·・()（）【】\[\]]+",
        "",
        value
    )

    return value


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

        name = simplify_epg_name(data.get("name", ""))

        if name:
            epg_index[name].append(epg_id)

    matched_count = 0

    for channel_id, data in sources_data.items():

        info = data["info"]

        title = info.get("title", "")

        normalized_title = normalize_channel_name(
            title,
            config
        )

        if normalized_title:
            info["title"] = normalized_title

        # Existing exact ID is preferred.
        existing_id = info.get("tvg-id", "")

        if existing_id in epg_data:

            epg_item = epg_data[existing_id]

            if (
                not info.get("tvg-logo")
                and epg_item.get("icon")
            ):
                info["tvg-logo"] = epg_item["icon"]

            matched_count += 1
            continue

        # Exact name match only.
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

        if excluded_source and excluded_source in url:
            return True

    tvg_id = str(info.get("tvg-id", "")).strip()

    if tvg_id.isdigit() and len(tvg_id) < 5:
        return True

    group_title = str(
        info.get("group-title", "")
    )

    suspicious_chars = [
        "å", "é¢", "è§", "é", "¢",
        "§", "è", "æ", "ç", "¾", "â"
    ]

    if any(char in group_title for char in suspicious_chars):
        return True

    return False


# ============================================================
# Channel identity and whitelist
# ============================================================

def get_channel_category(info, fallback_name=""):
    """Determine channel category using channel_policy.py."""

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
# Source aggregation
# ============================================================

def organize_channels(sources_data, config):
    """
    Aggregate sources by normalized channel identity.

    All valid URLs from all source files are merged first.
    URLs are deduplicated and globally sorted by measured latency.
    At most two URLs are retained per channel.
    """

    logger.info("Starting channel aggregation")

    channels_by_name = {}

    for channel_id, data in sources_data.items():

        info = data.get("info", {})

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

        # Normalize group-title.
        info["group-title"] = category

        valid_sources = []

        for source in data.get("sources", []):

            if not isinstance(source, dict):
                continue

            if not source.get("valid", False):
                continue

            url = str(source.get("url", "")).strip()

            if not url:
                continue

            if should_exclude_channel(
                info,
                url,
                config
            ):
                continue

            latency = source.get("latency", float("inf"))

            try:
                latency = float(latency)

            except (TypeError, ValueError):
                latency = float("inf")

            valid_sources.append(
                (url, latency)
            )

        if not valid_sources:
            continue

        # Use normalized title as the aggregation key.
        key = title.casefold()

        if key not in channels_by_name:

            channels_by_name[key] = {
                "info": info.copy(),
                "sources": [],
                "latency": float("inf")
            }

        existing = channels_by_name[key]

        # Keep the first available metadata, but fill missing fields.
        for field, value in info.items():

            if (
                not existing["info"].get(field)
                and value
            ):
                existing["info"][field] = value

        # All sources are merged.
        existing["sources"].extend(valid_sources)

    # Deduplicate and globally rank URLs.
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
            key=lambda item: item[1]
        )

        best_sources = ranked_sources[:2]

        data["sources"] = [
            url for url, latency in best_sources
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
    """Apply whitelist and sort channels by category."""

    result = []

    for channel_name, data in channels.items():

        info = data["info"]

        title = info.get(
            "title",
            channel_name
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
            item[0].casefold()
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

    value = (value or "").strip()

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
    """Build an EXTINF line."""

    attrs = []

    for key, value in info.items():

        if key == "title":
            continue

        if value is None:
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

    if attrs_str:
        return f"#EXTINF:-1 {attrs_str},{title}"

    return f"#EXTINF:-1,{title}"


def generate_m3u(sorted_channels, output_path):
    """Generate one M3U playlist."""

    logger.info(
        "Generating M3U: %s",
        output_path
    )

    os.makedirs(
        os.path.dirname(output_path),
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

            info = data["info"]

            sources = data.get(
                "sources",
                []
            )

            if not sources:
                continue

            # Final safety check.
            category = get_channel_category(
                info,
                channel_name
            )

            if category is None:
                continue

            info["group-title"] = category

            f.write(
                build_extinf(info) + "\n"
            )

            # Primary source.
            f.write(
                sources[0] + "\n"
            )

            # Secondary source.
            if len(sources) > 1:

                f.write(
                    "#EXTBURL:" + sources[1] + "\n"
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

        count = generate_m3u(
            channels,
            output_path
        )

        summary[filename] = count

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

            url, valid, latency = source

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
        help="Skip stream checking"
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

        output_dir = os.path.join(
            os.path.dirname(
                os.path.abspath(__file__)
            ),
            config.get(
                "output_dir",
                "data/output"
            )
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
                        info,
                        list(urls)
                    ]

                else:

                    all_channels[channel_id][1].extend(
                        urls
                    )

            if (
                args.max_channels > 0
                and len(all_channels) >= args.max_channels
            ):

                logger.info(
                    "Reached max channel limit: %d",
                    args.max_channels
                )

                break

        # Deduplicate collected URLs.
        for channel_id, item in all_channels.items():

            item[1] = list(
                dict.fromkeys(item[1])
            )

        logger.info(
            "Parsed %d unique channel IDs",
            len(all_channels)
        )

        if not all_channels:

            raise RuntimeError(
                "No channels were collected"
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
                "Unchecked URLs will be published."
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
