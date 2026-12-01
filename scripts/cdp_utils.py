# -*- coding: utf-8 -*-
"""不依赖第三方库的 CDP 页面选择与搜索页导航工具。"""
import time
import urllib.parse


DEFAULT_CITY_CODE = "101010100"
DEFAULT_KEYWORD = "数据开发"


def build_search_url(keyword=DEFAULT_KEYWORD, city_code=DEFAULT_CITY_CODE):
    encoded_keyword = urllib.parse.quote(keyword or "")
    return (
        "https://www.zhipin.com/web/geek/jobs"
        f"?query={encoded_keyword}&city={city_code}&industry=&position="
    )


def pick_cdp_page(pages):
    if not pages:
        return None
    for page in pages:
        if page.get("type") == "page" and "zhipin.com" in str(page.get("url") or ""):
            return page
    for page in pages:
        if page.get("type") == "page":
            return page
    return pages[0]


def ensure_zhipin_page(
    cdp,
    city_code=DEFAULT_CITY_CODE,
    keyword=DEFAULT_KEYWORD,
    wait_seconds=5.0,
    sleep=time.sleep,
):
    current = cdp.eval("window.location.href") or ""
    if "zhipin.com" in current:
        return current

    target = build_search_url(keyword, city_code)
    cdp.eval(f"window.location.href='{target}'")
    sleep(wait_seconds)
    return target
