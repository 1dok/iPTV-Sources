
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
IPTV source checker.

Compatibility:
    check() returns:
    {
        channel_id: {
            "info": {...},
            "sources": [
                (url, is_valid, latency)
            ]
        }
    }

Fail-closed policy:
    Probe errors, timeouts, malformed output and static-check errors
    are rejected instead of being treated as successful streams.
"""

import json
import logging
import math
import os
import subprocess
import time

from concurrent.futures import ThreadPoolExecutor, as_completed

from tqdm import tqdm


logger = logging.getLogger("IPTV-Checker")


class IPTVSourceChecker:

    def __init__(self, config):

        self.config = config
        self.results = {}

        self.max_workers = max(
            1,
            int(config.get("max_workers", 8))
        )

        self.check_timeout = max(
            1,
            int(config.get("check_timeout", 15))
        )

        self.static_timeout = max(
            1,
            int(config.get("static_check_timeout", 20))
        )

        self.static_duration = max(
            5,
            int(config.get("static_check_duration", 8))
        )

        self.freeze_duration = max(
            2,
            int(config.get("freeze_duration", 4))
        )

        self.ffprobe_path = config.get(
            "ffprobe_path",
            "ffprobe"
        )

        self.ffmpeg_path = config.get(
            "ffmpeg_path",
            "ffmpeg"
        )

    # --------------------------------------------------------
    # Main checking workflow
    # --------------------------------------------------------

    def check(self, channels):
        """
        Check all URLs concurrently.

        The returned tuple format remains compatible with main.py:
            (url, is_valid, latency)
        """

        self.results = {}

        logger.info(
            "开始检查 %d 个频道的直播源",
            len(channels)
        )

        check_tasks = []

        for channel_id, channel_data in channels.items():

            try:
                info, urls = channel_data
            except (TypeError, ValueError):

                logger.warning(
                    "频道数据格式错误，跳过: %s",
                    channel_id
                )

                continue

            for url in urls:

                url = str(url or "").strip()

                if not url:
                    continue

                check_tasks.append(
                    (channel_id, info, url)
                )

        logger.info(
            "共 %d 个直播源需要检查",
            len(check_tasks)
        )

        if not check_tasks:
            logger.warning("没有可检测的直播源")
            return self.results

        for channel_id, info, url in check_tasks:

            if channel_id not in self.results:

                self.results[channel_id] = {
                    "info": dict(info),
                    "sources": []
                }

        with ThreadPoolExecutor(
            max_workers=self.max_workers
        ) as executor:

            futures = {
                executor.submit(
                    self._check_source,
                    task[2]
                ): task
                for task in check_tasks
            }

            with tqdm(
                total=len(futures),
                desc="检查直播源"
            ) as pbar:

                for future in as_completed(futures):

                    channel_id, info, url = futures[future]

                    try:

                        is_valid, latency = future.result()

                    except Exception:

                        logger.exception(
                            "检测任务发生未处理异常: %s",
                            url
                        )

                        is_valid = False
                        latency = float("inf")

                    self.results[channel_id]["sources"].append(
                        (url, is_valid, latency)
                    )

                    pbar.update(1)

        self._log_statistics()

        return self.results

    # --------------------------------------------------------
    # FFprobe
    # --------------------------------------------------------

    def _probe_stream(self, url):
        """
        Probe stream metadata.

        Returns:
            (True, elapsed, stream_info) on success.
            (False, inf, None) on failure.

        The elapsed time is the FFprobe process duration,
        not actual player startup latency.
        """

        cmd = [
            self.ffprobe_path,
            "-v", "error",
            "-rw_timeout", str(self.check_timeout * 1000000),
            "-print_format", "json",
            "-show_streams",
            "-show_format",
            "-i", url
        ]

        start_time = time.monotonic()

        try:

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.check_timeout,
                check=False
            )

            elapsed = time.monotonic() - start_time

            if result.returncode != 0:

                logger.debug(
                    "FFprobe失败: %s, returncode=%s",
                    url,
                    result.returncode
                )

                return False, float("inf"), None

            try:

                output = result.stdout.decode(
                    "utf-8",
                    errors="replace"
                )

                stream_info = json.loads(output)

            except (UnicodeDecodeError, json.JSONDecodeError):

                logger.warning(
                    "FFprobe JSON解析失败: %s",
                    url
                )

                return False, float("inf"), None

            streams = stream_info.get("streams", [])

            if not isinstance(streams, list):

                logger.warning(
                    "FFprobe返回的streams格式错误: %s",
                    url
                )

                return False, float("inf"), None

            has_video = any(
                isinstance(stream, dict)
                and stream.get("codec_type") == "video"
                for stream in streams
            )

            if not has_video:

                logger.debug(
                    "没有视频流: %s",
                    url
                )

                return False, float("inf"), None

            return True, elapsed, stream_info

        except subprocess.TimeoutExpired:

            logger.warning(
                "FFprobe检测超时: %s",
                url
            )

            return False, float("inf"), None

        except FileNotFoundError:

            logger.error(
                "找不到FFprobe程序，请检查FFmpeg是否安装: %s",
                self.ffprobe_path
            )

            return False, float("inf"), None

        except Exception:

            logger.exception(
                "FFprobe检测异常: %s",
                url
            )

            return False, float("inf"), None

    # --------------------------------------------------------
    # Static frame detection
    # --------------------------------------------------------

    def _is_static_stream(self, url):
        """
        Detect prolonged frozen video frames.

        Returns:
            True  = freeze detected.
            False = test completed without freeze detection.
            None  = test failed or result is unknown.

        Unknown results are rejected by _check_source().
        """

        cmd = [
            self.ffmpeg_path,
            "-nostdin",
            "-hide_banner",
            "-v", "info",
            "-rw_timeout", str(self.static_timeout * 1000000),
            "-i", url,
            "-t", str(self.static_duration),
            "-map", "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            "freezedetect="
            "n=0.001:"
            f"d={self.freeze_duration}",
            "-f", "null",
            "-"
        ]

        try:

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.static_timeout,
                text=True,
                errors="replace",
                check=False
            )

            if result.returncode != 0:

                logger.warning(
                    "静止画面检测执行失败: %s, returncode=%s",
                    url,
                    result.returncode
                )

                return None

            stderr = result.stderr or ""

            if "freeze_start" in stderr:

                logger.info(
                    "检测到持续静止画面: %s",
                    url
                )

                return True

            # FFmpeg must have decoded at least one frame.
            if "frame=" not in stderr:

                logger.warning(
                    "静止画面检测没有有效帧输出: %s",
                    url
                )

                return None

            return False

        except subprocess.TimeoutExpired:

            logger.warning(
                "静止画面检测超时: %s",
                url
            )

            return None

        except FileNotFoundError:

            logger.error(
                "找不到FFmpeg程序: %s",
                self.ffmpeg_path
            )

            return None

        except Exception:

            logger.exception(
                "静止画面检测异常: %s",
                url
            )

            return None

    # --------------------------------------------------------
    # Single source check
    # --------------------------------------------------------

    def _check_source(self, url):
        """
        Check one source.

        Returns:
            (True, latency) if all checks pass.
            (False, inf) otherwise.
        """

        logger.debug(
            "开始检测: %s",
            url
        )

        # Step 1: FFprobe.
        probe_ok, latency, stream_info = self._probe_stream(url)

        if not probe_ok:

            logger.debug(
                "直播源未通过FFprobe: %s",
                url
            )

            return False, float("inf")

        # Step 2: Static frame detection.
        static_result = self._is_static_stream(url)

        if static_result is True:

            logger.info(
                "直播源因静止画面被拒绝: %s",
                url
            )

            return False, float("inf")

        if static_result is None:

            logger.warning(
                "静止画面检测结果未知，拒绝发布: %s",
                url
            )

            return False, float("inf")

        logger.debug(
            "直播源检测通过: %s, FFprobe耗时 %.2f秒",
            url,
            latency
        )

        return True, latency

    # --------------------------------------------------------
    # Statistics
    # --------------------------------------------------------

    def _log_statistics(self):

        total_channels = len(self.results)

        valid_channels = sum(
            1
            for result in self.results.values()
            if any(
                is_valid
                for _, is_valid, _ in result["sources"]
            )
        )

        total_sources = sum(
            len(result["sources"])
            for result in self.results.values()
        )

        valid_sources = sum(
            1
            for result in self.results.values()
            for _, is_valid, _ in result["sources"]
            if is_valid
        )

        failed_sources = total_sources - valid_sources

        logger.info("=" * 50)

        logger.info("直播源检查完成")

        logger.info(
            "频道统计: %d/%d 个频道至少有一条有效线路",
            valid_channels,
            total_channels
        )

        logger.info(
            "线路统计: %d/%d 条线路通过检测",
            valid_sources,
            total_sources
        )

        logger.info(
            "未通过线路: %d",
            failed_sources
        )

        logger.info("=" * 50)
