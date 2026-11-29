#!/usr/bin/env python3
"""
回歸測試 2026-11-28：今日 3 張通告有 2 張標題錯
================================================
用戶報告（2026-11-29 快照，captured_date=2026-11-29 嗰 3 張）：
  1. 港島南區主通告 PDF（Drive 1wY_k…）標題變成「家長同意書 及 報名表」
     —— 同區塊附件連結偷咗標題（core.infer_listing_title 用
     container.select(title_selector) 揀晒成個區塊嘅 Drive 連結）。
  2. 深水埗東區 D/04/2026 正確列表標題被 PDF 信頭口號
     「盡所能為國懷香港 守規律助人惠社群」取代
     —— PDF 逐字加倍排版令 substring 對唔上 + 口號排喺欄位之前。
  3. 港島南區附件（Drive 1x5mb…）本身就叫「家長同意書 及 報名表」，唔好改。

全部用合成資料，唔連外網。
執行：  python test_titles_2026_11_28.py
"""
from __future__ import annotations

import copy
import sys

sys.path.insert(0, ".")

import core
from bs4 import BeautifulSoup
from enrich import (
    _collapse_doubled_runs,
    extract_pdf_heading,
    heading_looks_like_title,
    listing_supported_by_pdf,
    reconcile_listing_title,
    title_variants,
)
from tools.apply_notice_corrections import apply_corrections

failures: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("✅ " if cond else "❌ ") + msg)
    if not cond:
        failures.append(msg)


# ── 1. core：唔偷隔壁連結嘅標題（港島南區 Google Sites 一個區塊兩條 Drive 連結）──
HKS_HTML = """
<html><body><div role="main">
<div>
  <h4>區會活動</h4>
  <p>活動名稱：漫遊孫中山史蹟徑<br>活動日期：2026年12月19日 (星期六)<br>
     截止日期：2026年12月11日（星期五）</p>
  <p><a href="https://drive.google.com/file/d/1wY_k_x5plcUnIWgzhHZ8fG-6teNhHcjB/view?usp=sharing">通告下載</a></p>
  <p><a href="https://drive.google.com/file/d/1x5mbIrg-RNlB_AyFwKGcX6n_M6pD3_KL/view?usp=sharing">家長同意書 及 報名表</a></p>
</div>
</div></body></html>
"""
HKS_CONFIG = {
    "title_selector": 'a[href*="drive.google.com"], a[href$=".pdf"]',
    "link_selector": 'a[href*="drive.google.com"], a[href$=".pdf"]',
}
soup = BeautifulSoup(HKS_HTML, "html.parser")
anchors = soup.select('a[href*="drive.google.com"]')
check(len(anchors) == 2, "合成頁有兩條 Drive 連結")
titles = {a.get("href"): core.infer_listing_title(a, soup, HKS_CONFIG) for a in anchors}
check(
    titles.get("https://drive.google.com/file/d/1wY_k_x5plcUnIWgzhHZ8fG-6teNhHcjB/view?usp=sharing")
    == "漫遊孫中山史蹟徑",
    "主通告（通告下載）抽返「活動名稱」欄位，唔偷附件標題："
    + repr(titles.get("https://drive.google.com/file/d/1wY_k_x5plcUnIWgzhHZ8fG-6teNhHcjB/view?usp=sharing")),
)
check(
    titles.get("https://drive.google.com/file/d/1x5mbIrg-RNlB_AyFwKGcX6n_M6pD3_KL/view?usp=sharing")
    == "家長同意書 及 報名表",
    "附件本身就叫「家長同意書 及 報名表」，維持不變",
)

# ── 2. enrich：逐字加倍 PDF + 信頭口號（深水埗東區 D/04/2026）──
SSPE_PDF_TEXT = """Scout Association of Hong Kong Sham Shui Po East District
香港童軍總會深水埗東區
盡所能為國懷香港 守規律助人惠社群
致 ： 本區轄下各童軍團 / 深水埗區內學校
由 ： 區總監
知會： 區務委員會各委員、各級區幹部職員
更新版
日期： 二○二六年十月廿五日
【【深深東東童童軍軍夥夥伴伴一一帶帶一一玩玩上上山山去去露露營營】】編號：D/04/2026
本區將於二○二七年一月舉辨上述露營活動，讓童軍成員以一帶一伙伴形式體驗露營生活。詳情如下。
(一) 時間：2027年01月23日
(二) 對象 : 10歲-24歲青少年
(三) 名額 : 150人
(四) 費用 : 每位HK$100元正
(五) 截止日期 : 2026年12月21日
"""
SSPE_LISTING = "深東童軍夥伴一帶一玩上山去露營 D/04/2026"

check(
    _collapse_doubled_runs("深深東東童童軍軍夥夥伴伴一一帶帶一一玩玩上上山山去去露露營營")
    == "深東童軍夥伴一帶一玩上山去露營",
    "逐字加倍收斂：深深東東… → 深東…",
)
check(
    "深東童軍夥伴一帶一玩上山去露營" in title_variants(SSPE_LISTING),
    "尾段檔號 D/04/2026 剝走做比對變體（顯示標題唔改）",
)
check(
    listing_supported_by_pdf(SSPE_LISTING, SSPE_PDF_TEXT, extract_pdf_heading(SSPE_PDF_TEXT)),
    "逐字加倍 PDF：正確列表標題得到內文支持",
)
result = reconcile_listing_title(SSPE_LISTING, SSPE_PDF_TEXT)
check(
    result["status"] == "verified" and result["title"] == SSPE_LISTING,
    "reconcile 維持正確列表標題（唔再被口號取代）：" + str(result),
)
check(
    extract_pdf_heading(SSPE_PDF_TEXT) != "盡所能為國懷香港 守規律助人惠社群",
    "extract_pdf_heading 唔揀信頭口號做標題",
)
check(
    not heading_looks_like_title("盡所能為國懷香港 守規律助人惠社群"),
    "heading_looks_like_title 擋口號（唔寫返 cache）",
)
# 正常 PDF 唔受收斂比對影響
check(
    listing_supported_by_pdf("幼童軍急救章訓練班", "幼童軍急救章訓練班 荃灣區會幼童軍支部將於2026年12月期間舉辦上述訓練班", ""),
    "正常 PDF 照舊 substring 對得上",
)
check(
    not listing_supported_by_pdf("完全唔存在嘅標題XYZ", "幼童軍急救章訓練班 荃灣區會幼童軍支部將於2026年12月期間舉辦上述訓練班", ""),
    "正常 PDF 唔會因為收斂而誤判支持",
)
check(
    title_variants("第10屆海童軍工作坊") == ["第10屆海童軍工作坊"],
    "尾段檔號規則唔誤傷正常標題（第10屆…）",
)

# ── 3. apply_notice_corrections：還原已入庫嘅兩張錯標題 ──
U_MAIN = "https://drive.google.com/file/d/1wY_k_x5plcUnIWgzhHZ8fG-6teNhHcjB/view"
U_FORM = "https://drive.google.com/file/d/1x5mbIrg-RNlB_AyFwKGcX6n_M6pD3_KL/view"
U_SSPE = "https://drive.google.com/file/d/1kJb_gzEws_VnvdKL1BLLgqwMLbiqum6w/view"


def make_cache_enrich():
    cache = {
        "data": {
            "港島南區": [
                {"title": "家長同意書 及 報名表", "pdf_url": U_MAIN, "url": U_MAIN,
                 "captured_date": "2026-11-29", "source_site": "港島南區"},
                {"title": "家長同意書 及 報名表", "pdf_url": U_FORM, "url": U_FORM,
                 "captured_date": "2026-11-29", "source_site": "港島南區"},
            ],
            "深水埗東區": [
                {"title": "盡所能為國懷香港 守規律助人惠社群", "pdf_url": U_SSPE, "url": U_SSPE,
                 "captured_date": "2026-11-29", "source_site": "深水埗東區"},
            ],
        },
        "notices": [
            {"title": "家長同意書 及 報名表", "pdf_url": U_MAIN, "url": U_MAIN,
             "captured_date": "2026-11-29", "source_site": "港島南區"},
            {"title": "盡所能為國懷香港 守規律助人惠社群", "pdf_url": U_SSPE, "url": U_SSPE,
             "captured_date": "2026-11-29", "source_site": "深水埗東區"},
        ],
    }
    enrich = {
        U_MAIN: {"title": "家長同意書 及 報名表", "title_check": "verified", "source": "港島南區",
                 "categories": [{"id": "announcement", "label": "公布"}],
                 "subscription_tags": ["category:announcement"], "subscription_tag_details": []},
        U_FORM: {"title": "家長同意書 及 報名表", "title_check": "verified", "source": "港島南區",
                 "categories": [{"id": "training", "label": "訓練"}],
                 "subscription_tags": ["category:training"], "subscription_tag_details": []},
        U_SSPE: {"title": "盡所能為國懷香港 守規律助人惠社群", "title_check": "corrected",
                 "listing_title": SSPE_LISTING, "source": "深水埗東區",
                 "categories": [{"id": "training", "label": "訓練"}],
                 "subscription_tags": ["category:training"], "subscription_tag_details": []},
    }
    return cache, enrich


cache, enrich = make_cache_enrich()
summary = apply_corrections(enrich, cache)
check(summary.get("restored_titles") == 2, "還原兩張錯標題：" + str(summary))
check(enrich[U_MAIN]["title"] == "漫遊孫中山史蹟徑", "港島南區主通告還原做「漫遊孫中山史蹟徑」")
check(enrich[U_SSPE]["title"] == SSPE_LISTING, "深水埗東區還原做正確列表標題")
check(enrich[U_FORM]["title"] == "家長同意書 及 報名表", "附件標題唔改（本身就啱）")
check(
    enrich[U_SSPE]["categories"][0]["id"] == "activity",
    "深水埗東區還原後分類重算做活動（露營），唔再係訓練",
)
cache_titles = {
    (it.get("pdf_url") or it.get("url")): it.get("title")
    for arr in cache["data"].values() for it in arr
}
check(cache_titles.get(U_MAIN) == "漫遊孫中山史蹟徑", "cache data 副本同步還原（主通告）")
check(cache_titles.get(U_SSPE) == SSPE_LISTING, "cache data 副本同步還原（深水埗東區）")
check(cache_titles.get(U_FORM) == "家長同意書 及 報名表", "cache 附件唔改")
# 冪等：第二次唔再還原
summary2 = apply_corrections(enrich, cache)
check("restored_titles" not in summary2, "冪等：第二次執行唔再還原")

print(f"\n{'🎉 全部通過' if not failures else f'❌ {len(failures)} 項失敗'}")
sys.exit(1 if failures else 0)
