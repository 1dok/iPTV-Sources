
import tempfile
import unittest
from pathlib import Path

from main import (
    parse_m3u_file,
    _merge_valid_records,
    publish_playlists,
)


class PipelineTests(unittest.TestCase):

    def test_raw_records_are_not_merged_before_policy(self):
        """同一个 tvg-id 下，不同原始频道名必须先分别执行白名单判断。"""

        lines = [
            "#EXTM3U",
            '#EXTINF:-1 tvg-id="same" tvg-name="CCTV-1",CCTV-1 综合',
            "https://example.test/a.m3u8",
            '#EXTINF:-1 tvg-id="same",深圳都市频道',
            "https://example.test/b.m3u8",
        ]

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.m3u"

            # 必须使用真正的换行符
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

            records = parse_m3u_file(p)

            self.assertEqual(
                len(records),
                2,
                "M3U 应解析出两条独立的原始记录",
            )

            channels = _merge_valid_records(records, {})

            self.assertEqual(
                len(channels),
                1,
                "白名单过滤后只能保留 CCTV-1",
            )

            self.assertEqual(
                channels["CCTV-1"]["urls"],
                ["https://example.test/a.m3u8"],
            )

    def test_four_playlists_and_shenzhen(self):
        """验证深圳卫视进入大陆卫视列表及全部频道列表。"""

        checked = {
            "sz": {
                "info": {
                    "title": "深圳卫视",
                    "group-title": "中国大陆 · 卫视",
                },
                "sources": [
                    ("https://example.test/live.m3u8", True, 0.2)
                ],
            }
        }

        with tempfile.TemporaryDirectory() as d:
            counts = publish_playlists(checked, d)

            self.assertEqual(
                counts["mainland-satellite.m3u"],
                1,
            )

            playlist_names = [
                "cctv.m3u",
                "mainland-satellite.m3u",
                "hk-macau-taiwan.m3u",
                "all.m3u",
            ]

            for name in playlist_names:
                self.assertTrue(
                    (Path(d) / name).exists(),
                    f"缺少播放列表：{name}",
                )

            mainland = (
                Path(d) / "mainland-satellite.m3u"
            ).read_text(encoding="utf-8")

            all_channels = (
                Path(d) / "all.m3u"
            ).read_text(encoding="utf-8")

            self.assertIn("深圳卫视", mainland)
            self.assertIn("深圳卫视", all_channels)


if __name__ == "__main__":
    unittest.main()
