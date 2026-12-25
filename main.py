# -*- coding: utf-8 -*-
"""Whitelist-first playlist pipeline."""
import argparse, gzip, json, logging, os, re, tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse
import requests
from channel_policy import classify_allowed_channel, CCTV_CATEGORY, SATELLITE_CATEGORY, HMT_CATEGORY
from collector import IPTVSourceCollector
from checker import IPTVSourceChecker

BASE = Path(__file__).resolve().parent
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("IPTV-Main")
SCHEMES = {"http", "https", "rtmp", "rtmps", "rtsp", "rtsps", "udp", "rtp", "mms"}

def load_config():
    config = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("sources", []), list):
        raise ValueError("config.json 格式错误")
    return config

def clean_url(value):
    value = str(value or "").strip()
    if not value or any(c in value for c in "\r\n\0"):
        return ""
    return value if urlparse(value).scheme.lower() in SCHEMES else ""

def parse_extinf(line):
    attrs = {}
    pattern = re.compile(r"""([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
    for m in pattern.finditer(line):
        attrs[m.group(1).lower()] = m.group(2) if m.group(2) is not None else m.group(3)
    attrs["title"] = line.rsplit(",", 1)[-1].strip() if "," in line else ""
    return attrs

def parse_m3u_file(filepath):
    """Preserve each raw EXTINF record; no tvg-id/name merging here."""
    records, info = [], None
    for raw in Path(filepath).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("#EXTINF:"):
            info = parse_extinf(line)
        elif line and not line.startswith("#") and info is not None:
            url = clean_url(line)
            if url:
                item = dict(info)
                item["url"] = url
                records.append(item)
            info = None
    return records

def _excluded_url(url, config):
    host = (urlparse(url).hostname or "").lower()
    return any(host == d.lower() or host.endswith("." + d.lower())
               for d in config.get("excluded_sources", []))

def _merge_valid_records(records, config):
    channels = {}
    for record in records:
        raw_title = str(record.get("title") or "").strip()
        decision = classify_allowed_channel(raw_title, info=record)
        if not decision:
            continue
        url = clean_url(record.get("url"))
        if not url or _excluded_url(url, config):
            continue
        key = decision["canonical_id"]
        if key not in channels:
            channels[key] = {"info": {
                "title": decision["display_name"], "raw-title": raw_title,
                "tvg-id": record.get("tvg-id", ""), "tvg-name": record.get("tvg-name", ""),
                "tvg-logo": record.get("tvg-logo", ""), "group-title": decision["category"],
                "_policy-region": decision["region"], "_policy-kind": decision["kind"]
            }, "urls": []}
        if url not in channels[key]["urls"]:
            channels[key]["urls"].append(url)
        if not channels[key]["info"].get("tvg-logo") and record.get("tvg-logo"):
            channels[key]["info"]["tvg-logo"] = record["tvg-logo"]
    return channels

def download_and_parse_epg(config):
    data = {}
    for url in config.get("epg_urls", []):
        try:
            r = requests.get(url, timeout=(10, 60))
            r.raise_for_status()
            content = r.content
            if content.startswith(b"\x1f\x8b") or url.lower().split("?", 1)[0].endswith(".gz"):
                content = gzip.decompress(content)
            root = ET.fromstring(content)
            for node in root.findall(".//channel"):
                cid = (node.get("id") or "").strip()
                names = [n.text.strip() for n in node.findall("display-name") if n.text and n.text.strip()]
                icon = node.find("icon")
                if cid and names:
                    data.setdefault(cid, {"names": names, "icon": icon.get("src", "") if icon is not None else ""})
        except Exception:
            log.exception("EPG 处理失败：%s", url)
    return data

def enrich_epg(channels, epg):
    for channel in channels.values():
        info = channel["info"]
        candidate = epg.get(str(info.get("tvg-id") or "").strip())
        if not candidate:
            continue
        expected = info["group-title"]
        if any((d := classify_allowed_channel(name)) and d["category"] == expected for name in candidate["names"]):
            if candidate.get("icon") and not info.get("tvg-logo"):
                info["tvg-logo"] = candidate["icon"]

def unpack_checked_source(source):
    if isinstance(source, (tuple, list)) and len(source) >= 3:
        return source[0], bool(source[1]), source[2]
    return "", False, float("inf")

def _safe(value):
    return str(value or "").replace("&", "&amp;").replace('"', "&quot;").replace("\r", " ").replace("\n", " ")

def _extinf(info):
    attrs = []
    for key in ("tvg-id", "tvg-name", "tvg-logo"):
        if info.get(key):
            attrs.append(f'{key}="{_safe(info[key])}"')
    attrs.append(f'group-title="{_safe(info.get("group-title"))}"')
    return f'#EXTINF:-1 {" ".join(attrs)},{_safe(info.get("title"))}'

def render_playlist(items):
    lines = ["#EXTM3U"]
    for _, item in items:
        for index, url in enumerate(item["urls"]):
            lines.append(_extinf(item["info"]) if index == 0 else "#EXTINF:-1," + _safe(item["info"]["title"]))
            lines.append(url)
    return "\n".join(lines) + "\n"

def validate_playlist(path):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError(f"无效 M3U：{path}")
    if sum(x.startswith("#EXTINF") for x in lines) != sum(bool(x) and not x.startswith("#") for x in lines):
        raise ValueError(f"EXTINF/URL 数量不一致：{path}")

def publish_playlists(checked, output_dir):
    accepted = {}
    for key, result in checked.items():
        urls = []
        for source in result.get("sources", []):
            url, valid, _ = unpack_checked_source(source)
            if valid and clean_url(url) and url not in urls:
                urls.append(url)
        if urls:
            accepted[key] = {"info": result.get("info", {}), "urls": urls}
    order = {CCTV_CATEGORY: 0, SATELLITE_CATEGORY: 1, HMT_CATEGORY: 2}
    ordered = sorted(accepted.items(), key=lambda p: (order.get(p[1]["info"].get("group-title"), 9),
                                                       p[1]["info"].get("title", "").casefold()))
    lists = {
        "cctv.m3u": [x for x in ordered if x[1]["info"].get("group-title") == CCTV_CATEGORY],
        "mainland-satellite.m3u": [x for x in ordered if x[1]["info"].get("group-title") == SATELLITE_CATEGORY],
        "hk-macau-taiwan.m3u": [x for x in ordered if x[1]["info"].get("group-title") == HMT_CATEGORY],
        "all.m3u": ordered
    }
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".publish-", dir=str(out)))
    try:
        for name, items in lists.items():
            p = stage / name
            p.write_text(render_playlist(items), encoding="utf-8")
            validate_playlist(p)
        for name in lists:
            os.replace(stage / name, out / name)
    finally:
        for p in stage.glob("*"):
            p.unlink(missing_ok=True)
        stage.rmdir()
    return {name: len(items) for name, items in lists.items()}

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="仅采集及白名单筛选，不检测、不发布")
    parser.add_argument("--no-check", action="store_true", help="仅兼容旧参数；必须配合 --dry-run")
    args = parser.parse_args(argv)
    if args.no_check and not args.dry_run:
        parser.error("--no-check 不允许发布未经检测的线路；请同时使用 --dry-run")
    config = load_config()
    downloaded = IPTVSourceCollector(config).collect()
    raw = []
    for path in downloaded:
        try:
            raw.extend(parse_m3u_file(path))
        except Exception:
            log.exception("解析文件失败：%s", path)
    channels = _merge_valid_records(raw, config)
    log.info("本轮下载文件 %d 个，原始频道记录 %d 条，白名单频道 %d 个",
             len(downloaded), len(raw), len(channels))
    if args.dry_run:
        log.info("dry-run：未运行线路检测，未生成播放列表")
        return 0
    enrich_epg(channels, download_and_parse_epg(config))
    check_input = {k: (v["info"], v["urls"]) for k, v in channels.items()}
    checked = IPTVSourceChecker(config).check(check_input)
    counts = publish_playlists(checked, BASE / config.get("output_dir", "data/output"))
    log.info("发布完成：%s", json.dumps(counts, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
