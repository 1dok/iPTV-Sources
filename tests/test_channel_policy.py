import unittest
from channel_policy import classify_allowed_channel, CCTV_CATEGORY, SATELLITE_CATEGORY, HMT_CATEGORY

class PolicyTests(unittest.TestCase):
    def test_cctv(self):
        for name in ["CCTV-1 综合", "CCTV-10", "央视17农业农村", "中央电视台5+体育赛事"]:
            self.assertEqual(classify_allowed_channel(name)["category"], CCTV_CATEGORY)

    def test_shenzhen_is_included(self):
        for name in ["深圳卫视", "深圳卫视高清", "SZTV"]:
            result = classify_allowed_channel(name)
            self.assertIsNotNone(result, name)
            self.assertEqual(result["category"], SATELLITE_CATEGORY)
            self.assertEqual(result["display_name"], "深圳卫视")

    def test_satellites(self):
        for name in ["湖南卫视", "江苏卫视", "浙江卫视"]:
            self.assertEqual(classify_allowed_channel(name)["category"], SATELLITE_CATEGORY)

    def test_rejections(self):
        for name in ["深圳都市频道", "广州综合频道", "CGTN俄语", "兵团卫视", "星空卫视"]:
            self.assertIsNone(classify_allowed_channel(name), name)

    def test_hmt(self):
        for name in ["TVB翡翠台", "ViuTV", "澳广视", "TDM澳门", "TVBS新闻台", "东森新闻台"]:
            self.assertEqual(classify_allowed_channel(name)["category"], HMT_CATEGORY, name)

    def test_tvg_id_does_not_override_title(self):
        self.assertIsNone(classify_allowed_channel("未知境外频道", info={"tvg-id": "CCTV1"}))

if __name__ == "__main__":
    unittest.main()
