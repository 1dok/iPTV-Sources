import tempfile, unittest
from pathlib import Path
from main import parse_m3u_file, _merge_valid_records, publish_playlists

class PipelineTests(unittest.TestCase):
    def test_raw_records_are_not_merged_before_policy(self):
        lines = [
            "#EXTM3U",
            '#EXTINF:-1 tvg-id="same" tvg-name="CCTV-1",CCTV-1 综合',
            "https://example.test/a.m3u8",
            '#EXTINF:-1 tvg-id="same",深圳都市频道',
            "https://example.test/b.m3u8",
        ]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.m3u"
            p.write_text("\\n".join(lines), encoding="utf-8")
            records = parse_m3u_file(p)
            self.assertEqual(len(records), 2)
            channels = _merge_valid_records(records, {})
            self.assertEqual(len(channels), 1)
            self.assertEqual(channels["CCTV-1"]["urls"], ["https://example.test/a.m3u8"])

    def test_four_playlists_and_shenzhen(self):
        checked = {"sz": {"info": {"title": "深圳卫视", "group-title": "中国大陆 · 卫视"},
                           "sources": [("https://example.test/live.m3u8", True, 0.2)]}}
        with tempfile.TemporaryDirectory() as d:
            counts = publish_playlists(checked, d)
            self.assertEqual(counts["mainland-satellite.m3u"], 1)
            for name in ["cctv.m3u", "mainland-satellite.m3u", "hk-macau-taiwan.m3u", "all.m3u"]:
                self.assertTrue((Path(d) / name).exists())
            self.assertIn("深圳卫视", (Path(d) / "mainland-satellite.m3u").read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main()
