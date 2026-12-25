# -*- coding: utf-8 -*-
"""Whitelist policy. Shenzhen TV is an explicit mainland-satellite exception."""
import re
import unicodedata

CCTV_CATEGORY = "中国大陆 · 央视"
SATELLITE_CATEGORY = "中国大陆 · 卫视"
HMT_CATEGORY = "港澳台"

SATELLITES = {
    "北京卫视": ("北京卫视", "BRTV北京卫视", "BTV卫视", "BTV1"),
    "东方卫视": ("东方卫视", "上海东方卫视"),
    "天津卫视": ("天津卫视",), "重庆卫视": ("重庆卫视",),
    "河北卫视": ("河北卫视",), "山西卫视": ("山西卫视",),
    "内蒙古卫视": ("内蒙古卫视",), "辽宁卫视": ("辽宁卫视", "辽视"),
    "吉林卫视": ("吉林卫视", "吉视"),
    "黑龙江卫视": ("黑龙江卫视", "龙视卫视"),
    "江苏卫视": ("江苏卫视", "荔枝台"), "浙江卫视": ("浙江卫视",),
    "安徽卫视": ("安徽卫视",), "东南卫视": ("东南卫视", "福建东南卫视"),
    "江西卫视": ("江西卫视",), "山东卫视": ("山东卫视",),
    "河南卫视": ("河南卫视",), "湖北卫视": ("湖北卫视",),
    "湖南卫视": ("湖南卫视",), "广东卫视": ("广东卫视",),
    # Explicit exception: Shenzhen TV is included despite being a city-level station.
    "深圳卫视": ("深圳卫视", "深圳卫视高清", "SZTV", "SZTV1"),
    "广西卫视": ("广西卫视",), "海南卫视": ("海南卫视", "旅游卫视"),
    "四川卫视": ("四川卫视",), "贵州卫视": ("贵州卫视",),
    "云南卫视": ("云南卫视",), "西藏卫视": ("西藏卫视",),
    "陕西卫视": ("陕西卫视",), "甘肃卫视": ("甘肃卫视",),
    "青海卫视": ("青海卫视",), "宁夏卫视": ("宁夏卫视",),
    "新疆卫视": ("新疆卫视",),
}
HMT = {
    "香港": ("翡翠台", "明珠台", "无线新闻台", "TVB翡翠台", "TVB明珠台",
             "ViuTV", "香港电台", "港台电视", "RTHK", "HOYTV",
             "有线新闻", "有线财经", "凤凰中文台", "凤凰资讯台", "凤凰卫视", "香港卫视"),
    "澳门": ("澳广视", "澳门电视台", "澳门资讯", "澳门综艺", "澳门体育", "TDM", "澳视"),
    "台湾": ("台视", "台湾电视公司", "中视", "中国电视公司", "华视", "中华电视公司",
             "民视", "公视", "客家电视台", "原视", "大爱电视", "TVBS", "东森",
             "中天", "三立", "年代", "纬来", "八大", "非凡", "镜电视"),
}

def normalize(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s._·・—–-]+", "", value)

def _alias_match(text, alias):
    alias_n = normalize(alias)
    if re.fullmatch(r"[a-z0-9+]+", alias_n):
        original = unicodedata.normalize("NFKC", str(text or "")).casefold()
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(alias_n) + r"(?![a-z0-9])", original))
    return alias_n in normalize(text)

def _cctv_number(title):
    title = unicodedata.normalize("NFKC", str(title or "")).strip()
    m = re.match(r"^(?:CCTV|中央电视台|央视)[\s._-]*(5\+|0?[1-9]|1[0-7])(?=$|[\s._\-：:（(【\[]|[\u4e00-\u9fff])",
                 title, re.IGNORECASE)
    if not m:
        return None
    return "5+" if m.group(1) == "5+" else str(int(m.group(1)))

def classify_allowed_channel(name, group="", info=None):
    info = info if isinstance(info, dict) else {}
    title = str(name or info.get("title") or info.get("tvg-name") or "").strip()
    if not title:
        return None
    combined = title + " " + str(info.get("tvg-id") or "")
    if any(x in normalize(combined) for x in ("兵团卫视", "星空卫视", "cgtn")):
        return None
    number = _cctv_number(title)
    if number:
        canonical = "CCTV-" + number
        return {"allowed": True, "category": CCTV_CATEGORY, "region": "中国大陆",
                "kind": "cctv", "canonical_id": canonical, "display_name": canonical}
    for canonical, aliases in SATELLITES.items():
        if any(_alias_match(title, alias) for alias in aliases):
            return {"allowed": True, "category": SATELLITE_CATEGORY, "region": "中国大陆",
                    "kind": "satellite", "canonical_id": "CN-SAT-" + normalize(canonical),
                    "display_name": canonical}
    for region, aliases in HMT.items():
        if any(_alias_match(combined, alias) for alias in aliases):
            return {"allowed": True, "category": HMT_CATEGORY, "region": region,
                    "kind": "hmt", "canonical_id": region + "-" + normalize(title),
                    "display_name": title}
    return None
