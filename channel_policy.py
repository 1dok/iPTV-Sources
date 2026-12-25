
# -*- coding: utf-8 -*-
"""Strict whitelist for the IPTV-Sources publication scope."""

import re
import unicodedata

_CCTV = re.compile(
    r"^(?:cctv|中央电视台|央视)[\s._-]*(?:0?[1-9]|1[0-7]|5\+)(?:\b|\s|$)",
    re.IGNORECASE,
)

_SATELLITES = {
    "北京卫视": ("北京卫视", "BRTV北京卫视", "BTV卫视", "BTV-1"),
    "东方卫视": ("东方卫视", "上海东方卫视", "上海卫视"),
    "天津卫视": ("天津卫视",),
    "重庆卫视": ("重庆卫视",),
    "河北卫视": ("河北卫视",),
    "山西卫视": ("山西卫视",),
    "内蒙古卫视": ("内蒙古卫视",),
    "辽宁卫视": ("辽宁卫视", "辽视"),
    "吉林卫视": ("吉林卫视", "吉视"),
    "黑龙江卫视": ("黑龙江卫视", "龙视卫视"),
    "江苏卫视": ("江苏卫视", "荔枝台"),
    "浙江卫视": ("浙江卫视",),
    "安徽卫视": ("安徽卫视",),
    "东南卫视": ("东南卫视", "福建东南卫视"),
    "江西卫视": ("江西卫视",),
    "山东卫视": ("山东卫视",),
    "河南卫视": ("河南卫视",),
    "湖北卫视": ("湖北卫视",),
    "湖南卫视": ("湖南卫视",),
    "广东卫视": ("广东卫视",),
    "广西卫视": ("广西卫视",),
    "海南卫视": ("海南卫视", "旅游卫视"),
    "四川卫视": ("四川卫视",),
    "贵州卫视": ("贵州卫视",),
    "云南卫视": ("云南卫视",),
    "西藏卫视": ("西藏卫视",),
    "陕西卫视": ("陕西卫视",),
    "甘肃卫视": ("甘肃卫视",),
    "青海卫视": ("青海卫视",),
    "宁夏卫视": ("宁夏卫视",),
    "新疆卫视": ("新疆卫视",),
}

_HK = (
    "翡翠台", "明珠台", "无线新闻台", "TVB", "ViuTV",
    "香港电台", "港台电视", "RTHK", "HOY TV",
    "有线新闻", "有线财经", "凤凰中文台", "凤凰资讯台",
    "凤凰卫视", "香港卫视",
)

_MACAO = (
    "澳门电视台", "澳视", "澳门资讯", "澳门综艺",
    "澳门体育", "TDM", "澳广视",
)

_TAIWAN = (
    "台视", "台湾电视公司", "中视", "中国电视公司",
    "华视", "中华电视公司", "民视", "公视",
    "客家电视台", "原视", "大爱电视", "TVBS",
    "东森", "中天", "三立", "年代", "纬来",
    "八大", "非凡", "镜电视",
)


def _normalize(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s._·・—–-]+", "", value)


def classify_allowed_channel(name, group="", info=None):
    """
    Return one of:
      - 中国大陆 · 央视
      - 中国大陆 · 卫视
      - 港澳台
    Return None for all channels outside the publication scope.
    """
    info = info or {}

    title = str(
        name or info.get("title") or info.get("tvg-name") or ""
    ).strip()

    tvg_id = str(info.get("tvg-id") or "").strip()

    normalized_title = _normalize(title)
    combined = _normalize(title + " " + tvg_id)

    # Explicit exclusions.
    if any(term in combined for term in (
        "深圳卫视", "sztv", "兵团卫视", "星空卫视", "cgtn"
    )):
        return None

    # CCTV numbered channels only.
    if _CCTV.match(title) or _CCTV.match(tvg_id):
        return "中国大陆 · 央视"

    # Exact provincial satellite identities and conservative aliases.
    for aliases in _SATELLITES.values():
        if any(_normalize(alias) in normalized_title for alias in aliases):
            return "中国大陆 · 卫视"

    # Hong Kong, Macao and Taiwan.
    if any(
        _normalize(term) in combined
        for term in _HK + _MACAO + _TAIWAN
    ):
        return "港澳台"

    # Unknown channels are rejected, not guessed from group-title.
    return None
