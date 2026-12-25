# -*- coding: utf-8 -*-
"""Download only current-run source files into an isolated directory."""
import hashlib, logging, re, tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse
import requests

log = logging.getLogger("IPTV-Collector")

class IPTVSourceCollector:
    def __init__(self, config):
        self.config = config
        self.base_dir = Path(__file__).resolve().parent / "data" / "sources"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=self.base_dir))

    def collect(self):
        urls = self.config.get("sources", [])
        paths = []
        with ThreadPoolExecutor(max_workers=max(1, int(self.config.get("download_workers", 8)))) as pool:
            futures = {pool.submit(self._download_source, u): u for u in urls}
            for future in as_completed(futures):
                try:
                    p = future.result()
                    if p:
                        paths.append(p)
                except Exception:
                    log.exception("下载失败：%s", futures[future])
        return sorted(paths)

    def _download_source(self, url):
        response = requests.get(url, headers={"User-Agent": self.config.get("user_agent", "IPTV-Sources/1.0")},
                                timeout=(10, 45), allow_redirects=True, stream=True)
        response.raise_for_status()
        limit = int(self.config.get("max_source_bytes", 20 * 1024 * 1024))
        chunks, total = [], 0
        for chunk in response.iter_content(65536):
            if chunk:
                total += len(chunk)
                if total > limit:
                    raise ValueError("源文件超过大小限制")
                chunks.append(chunk)
        content = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace").lstrip("\ufeff")
        if not content.strip():
            return None
        if not content.lstrip().startswith("#EXTM3U"):
            content = self._convert_txt_to_m3u(content)
        if not content:
            return None
        parsed = urlparse(url)
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(parsed.path).name or "source")[:80]
        digest = hashlib.sha256(url.encode()).hexdigest()[:12]
        path = self.run_dir / f"{digest}_{stem}.m3u"
        path.write_text(content, encoding="utf-8")
        return str(path)

    @staticmethod
    def _convert_txt_to_m3u(content):
        output = ["#EXTM3U"]
        for raw in content.splitlines():
            line = raw.strip().lstrip("\ufeff")
            if not line or line.startswith("#"):
                continue
            name, url = (line.split(",", 1) + [""])[:2] if "," in line else ("Unknown Channel", line)
            name, url = name.strip(), url.strip()
            if urlparse(url).scheme.lower() in {"http", "https", "rtmp", "rtsp", "udp", "rtp"}:
                output.extend([f"#EXTINF:-1,{name.replace(chr(10), ' ')}", url])
        return "\n".join(output) + ("\n" if len(output) > 1 else "")
