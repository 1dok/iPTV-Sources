# -*- coding: utf-8 -*-
"""FFprobe-based fail-closed stream validation; freeze check is opt-in."""
import json, logging, subprocess, time
from concurrent.futures import ThreadPoolExecutor, as_completed
log = logging.getLogger("IPTV-Checker")

class IPTVSourceChecker:
    def __init__(self, config):
        self.config = config
        self.workers = max(1, int(config.get("max_workers", 8)))
        self.timeout = max(2, int(config.get("check_timeout", 12)))
        self.ffprobe = config.get("ffprobe_path", "ffprobe")
        self.ffmpeg = config.get("ffmpeg_path", "ffmpeg")
        self.static_enabled = bool(config.get("static_check_enabled", False))
        self.static_timeout = max(3, int(config.get("static_check_timeout", 15)))
        self.static_duration = max(5, int(config.get("static_check_duration", 10)))
        self.freeze_duration = max(2, int(config.get("freeze_duration", 6)))

    def check(self, channels):
        results, tasks = {}, []
        for cid, data in channels.items():
            if not isinstance(data, (tuple, list)) or len(data) != 2:
                continue
            info, urls = data
            if not isinstance(info, dict):
                continue
            results[cid] = {"info": dict(info), "sources": []}
            for url in dict.fromkeys(str(u).strip() for u in (urls or []) if str(u).strip()):
                tasks.append((cid, url))
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self._check_source, url): (cid, url) for cid, url in tasks}
            for future in as_completed(futures):
                cid, url = futures[future]
                try:
                    valid, elapsed = future.result()
                except Exception:
                    log.exception("检测异常：%s", url)
                    valid, elapsed = False, float("inf")
                results[cid]["sources"].append((url, valid, elapsed))
        return results

    def _probe_stream(self, url):
        cmd = [self.ffprobe, "-v", "error", "-rw_timeout", str(self.timeout * 1000000),
               "-print_format", "json", "-show_streams", "-show_format",
               "-read_intervals", "%+3", "-i", url]
        start = time.monotonic()
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=self.timeout, check=False)
            elapsed = time.monotonic() - start
            if p.returncode:
                return False, float("inf"), None
            data = json.loads(p.stdout.decode("utf-8", "replace"))
            streams = data.get("streams", [])
            if not isinstance(streams, list) or not any(isinstance(s, dict) and s.get("codec_type") == "video" for s in streams):
                return False, float("inf"), None
            return True, elapsed, data
        except (subprocess.TimeoutExpired, FileNotFoundError, ValueError, OSError):
            log.warning("FFprobe失败或超时：%s", url)
            return False, float("inf"), None

    def _static_check(self, url):
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-v", "info",
               "-rw_timeout", str(self.static_timeout * 1000000), "-i", url,
               "-t", str(self.static_duration), "-map", "0:v:0", "-an", "-sn", "-dn",
               "-vf", f"freezedetect=n=0.001:d={self.freeze_duration}", "-f", "null", "-"]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                               timeout=self.static_timeout, check=False)
            if p.returncode or "frame=" not in (p.stderr or ""):
                return None
            return "freeze_start" not in (p.stderr or "")
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return None

    def _check_source(self, url):
        ok, elapsed, _ = self._probe_stream(url)
        if not ok:
            return False, float("inf")
        if self.static_enabled and self._static_check(url) is not True:
            return False, float("inf")
        return True, elapsed
