#!/usr/bin/env python3
"""Apply reviewed notice corrections before publishing the public snapshot.

This is a small allowlist of user-confirmed rules, not a heuristic cleanup
pass. Run after scrape/enrich and before publishing data.

2026-11-04 擴充：除咗分類，仲可以
  * 還原被 PDF 假標題改壞嘅通告名（cache.json + enrich.json 同步）；
  * 補「歲數／支部或以上」推出嘅 audience／branch_tags；
  * 為永遠唔會被 enrich.py 處理嘅「網頁型通告」（例如將軍澳區
    /notice/?nid=209）補一條只含標題分類嘅 enrich entry，等前端唔使
    一律兜底做「公布」。
2026-11-07 再加：還原被區會信頭地址（「香港青衣長康邨康美樓 C301 室」）
寫壞嘅兩張青衣區「取錄通知」標題；cache 兩份副本＋enrich 同步。
2026-11-16 再加：元朗西區喺 WordPress 區塊將 `/circular/activity12/13/15-2026.pdf`
誤植做 `.pdf.pdf`（404），將 cache 兩份副本同 enrich 統一搬返去真單一 `.pdf`
網址（保留原本入庫日、清走舊 404 錯誤記錄，並為已過 7 日增量窗嘅舊檔補齊欄位）。
2026-11-28 再加：還原今日（2026-11-29 快照）兩張寫錯標題嘅通告——港島南區主通告
被同區塊附件「家長同意書 及 報名表」偷咗標題（core.py 已修唔偷隔壁連結）；
深水埗東區正確列表標題被 PDF 信頭口號取代（enrich.py 已修逐字加倍比對＋口號擋）。
2026-12-30 再加：scout.org.hk 防火牆收緊，CI 由 2026-12-12 起抽唔到總會通告；
官網 2026 年 12 月列表有、cache 冇嘅 8 條（6 張 PDF ＋ 2 張 xlsx 附件）由 agent 線
逐條開過真檔核實後離線補返（`MISSING_HQ_BACKFILLS`），一律帶 `backfilled_at` ＋
`suppress_notifications=True`，冪等。
所有修正都係冪等（每日跑一次都唔會重複寫／重複算）。
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from enrich import ENRICH_VERSION  # noqa: E402
from subscription_tagging import extract_subscription_metadata  # noqa: E402

CACHE_PATH = ROOT / "cache.json"
ENRICH_PATH = ROOT / "enrich.json"
# 寫入資料嘅 audit 標記；舊 entry 可能仍帶住舊日期，唔影響規則本身。
REVIEW_LABEL = "apply_notice_corrections 2026-11-28"

# Apply to every mirrored copy sharing these exact titles.
CATEGORY_CORRECTIONS = {
    "童軍訓練班及活動專用特惠菜式",
    "新東毅行.越嶺同行",
    # 2026-11-04 用戶確認：呢張係聖誕聯誼活動，唔係行政公布。
    "冬日弦音 • 聖誕燒烤派對",
    # 2026-11-04 用戶確認：獎學金／傑出服務獎係獎項公布，唔係招募義工。
    "葛量洪青少年制服團隊傑出服務奬2026-2027",
    # 2026-11-05：一般大會操仍係活動，但明確列出步操／隊列／升旗賽果要係比賽。
    "2026年香港童軍大會操步操比賽、隊列比賽及升旗比賽成績公布",
    # 2026-11-05：集訓及建造班兩張通告都係訓練；標題規則更新後要重寫舊 enrich 標籤。
    "童軍田徑會第35期會員集訓(P116/2026)",
    "帆布獨木舟建造班",
    "第 22屆初級航空活動章訓練班暨第6屆童軍風箏章(興趣組)訓練班",
    # 2026-11-06 用戶確認：學生隊員制服資助計劃＝公布（同津貼計劃同組嘅
    # 行政資助計劃）；「資助計劃」亦已加入三份分類規則，重寫舊 enrich 標籤。
    "學生隊員制服資助計劃",
    # 2026-11-16：元朗西區木章助學金計劃標題還原後重算分類＝公布（助學金計劃）。
    "鄧永昌主席領袖木章助學金計劃(25-26年度)",
    "鄧永昌主席領袖木章助學金計劃(2026-27年度)",
    "鄧永昌主席領袖木章助學金計劃(修訂)",
    # 2026-11-28：深水埗東區 D/04/2026 標題還原後重算分類＝活動（露營）；
    # 舊標題（信頭口號）曾經連內文「簡介會」被判成訓練。
    "深東童軍夥伴一帶一玩上山去露營 D/04/2026",
}

# 2026-11-04：標題被 `--apply-title-fixes` 寫壞嘅通告，還原做列表頁原名。
# key = PDF URL（同 enrich.json / cache.json 一致），value = 正確通告名。
TITLE_CORRECTIONS = {
    "https://scout.org.hk/uploads/tc/circulars/26576/CPA202607_Grantham_Chi_2026.pdf":
        "葛量洪青少年制服團隊傑出服務奬2026-2027",
    # 2026-11-07 用戶報告：青衣區兩張「取錄通知」被 PDF 信頭地址
    # 「香港青衣長康邨康美樓 C301 室」當成標題。列表頁原名先係權威；
    # enrich.py 3.10 已擋地址行，呢兩條負責清走舊 snapshot 入面已寫壞嘅紀錄
    # （兩份 cache 副本＋enrich 都要還原，否則改完下一次 run 又會蓋返）。
    "https://tyd.scout-ntr.org.hk/dist_cir/notice_train/d260701-1.pdf":
        "取錄通知",
    "https://tyd.scout-ntr.org.hk/dist_cir/notice_train/sc260901-1.pdf":
        "取錄通知",
    # 2026-11-16：元朗西區兩張木章助學金計劃被 PDF 內文斷行子句
    # 「舉辦之本地「領袖木章訓練」課程;」覆寫標題；enrich.py 3.12 已擋分號子句。
    "https://www.ylw-scout.org.hk/circular/special01-2025.pdf":
        "鄧永昌主席領袖木章助學金計劃(25-26年度)",
    "https://www.ylw-scout.org.hk/circular/special02-2026.pdf":
        "鄧永昌主席領袖木章助學金計劃(2026-27年度)",
    # 2026-11-28 用戶報告：今日 3 張通告有 2 張標題錯。
    # (1) 港島南區「漫遊孫中山史蹟徑」主通告（通告編號 HKS_2026_05_C）被同區塊
    #     附件連結「家長同意書 及 報名表」偷咗標題——Google Sites 一個區塊有
    #     「通告下載」主通告 + 「家長同意書 及 報名表」附件兩條 Drive 連結，
    #     core.infer_listing_title 曾經用 container.select(title_selector) 揀晒
    #     兩條，generic 標題被濾走之後跌落用附件名。core.py 已修唔偷隔壁連結，
    #     呢條負責清走已入庫嘅舊 snapshot 記錄（cache 兩份副本＋enrich 同步）。
    #     注意：附件嗰條（1x5mb…）本身就叫「家長同意書 及 報名表」，唔好改。
    "https://drive.google.com/file/d/1wY_k_x5plcUnIWgzhHZ8fG-6teNhHcjB/view":
        "漫遊孫中山史蹟徑",
    # (2) 深水埗東區 D/04/2026 正確列表標題「深東童軍夥伴一帶一玩上山去露營
    #     D/04/2026」被 PDF 信頭口號「盡所能為國懷香港 守規律助人惠社群」取代：
    #     PDF 逐字加倍排版令 substring 對唔上 + 口號排喺欄位之前。enrich.py
    #     已修逐字加倍比對同口號擋，呢條負責還原已寫壞嘅紀錄。
    "https://drive.google.com/file/d/1kJb_gzEws_VnvdKL1BLLgqwMLbiqum6w/view":
        "深東童軍夥伴一帶一玩上山去露營 D/04/2026",
}

# 2026-11-04 用戶規則：內文「2.1 11至26歲…的童軍、深資童軍或樂行童軍支部
# 成員」係申請資格，唔係通告名。由歲數對照表還原嘅適用支部（見
# subscription_tagging.branches_from_min_age），順手寫返做 labelled audience。
AUDIENCE_CORRECTIONS = {
    "https://scout.org.hk/uploads/tc/circulars/26576/CPA202607_Grantham_Chi_2026.pdf":
        "童軍、深資童軍、樂行童軍",
}

# 網頁型通告（URL 唔係 .pdf，enrich.py 永遠唔會落載）嘅標題分類。
# 分類／支部都交返畀權威規則 extract_subscription_metadata() 計，唔人手釘 ID。
UNENRICHED_NOTICE_URLS = {
    # 「11-2026 小童軍支部 - 「小草」賀新春—小童軍親子利是封設計比賽」＝比賽
    "https://hkscout-tko.org/notice/?nid=209": "competition",
}

# 2026-11-16：元朗西區 WordPress 文章將 `/circular/*.pdf` 連結誤寫做 `.pdf.pdf`（404），
# 真檔位於同路徑單一 `.pdf`。除下列已發生嘅三張外，`_canonical_notice_url()` 亦會自動
# 收斂 `ylw-scout.org.hk/circular/*.pdf.pdf`，同 `core.normalize_known_double_pdf_url` 一致。
URL_CORRECTIONS = {
    "https://www.ylw-scout.org.hk/circular/activity12-2026.pdf.pdf":
        "https://www.ylw-scout.org.hk/circular/activity12-2026.pdf",
    "https://www.ylw-scout.org.hk/circular/activity13-2026.pdf.pdf":
        "https://www.ylw-scout.org.hk/circular/activity13-2026.pdf",
    "https://www.ylw-scout.org.hk/circular/activity15-2026.pdf.pdf":
        "https://www.ylw-scout.org.hk/circular/activity15-2026.pdf",
}

# 元朗西區三份因 `.pdf.pdf` 404 而漏抽嘅真 PDF 核實內容（activity12/13 已過 7 日增量窗，
# activity15 若只跑 apply_notice_corrections 亦可即時補齊；若 enrich.py 已成功實抽則不覆寫）。
REPAIRED_PDF_BACKFILLS = {
    "https://www.ylw-scout.org.hk/circular/activity12-2026.pdf": {
        "source": "元朗西區",
        "title": "元朗西區50週年紀念填色比賽 - activity12-2026",
        "deadline": "2026-09-20",
        "audience": "小童軍、幼童軍",
        "audience_evidence": "本區已宣誓之小、幼童軍成員。",
        "fee": "全免",
    },
    "https://www.ylw-scout.org.hk/circular/activity13-2026.pdf": {
        "source": "元朗西區",
        "title": "元朗西區慶祝50週年小童軍競技比賽 - activity13-2026",
        "deadline": "2026-10-15",
        "audience": "小童軍",
        "audience_evidence": "已宣誓之小童軍成員，參賽隊員必須在賽事舉行當日年滿4歲及不足8歲。",
        "fee": "HK$200",
    },
    "https://www.ylw-scout.org.hk/circular/activity15-2026.pdf": {
        "source": "元朗西區",
        "title": "元朗西區50周年幼童軍主席盾比賽 - activity15-2026",
        "deadline": "2026-11-21",
        "audience": "幼童軍",
        "audience_evidence": "本區已宣誓及持有效幼童軍記錄冊之幼童軍成員。(比賽當日之成員必須年滿七歲半及未滿十二歲)",
        "fee": "HK$200.00",
    },
}

# 2026-11-16 用戶報告：run 43777689610 因 wordpress_api 誤掃 <object data="...pdf">，
# 將元朗西區 14 份 2024–2026 年初嘅舊 WordPress 通告首次入庫並蓋上今日日期
# （2026-11-16），令舊通告排上區會頂部及今日更新。按「記錄只增不減」同壁峰區先例，
# 全部還原做 ylw-scout.org.hk WordPress API 官方文章發佈日，並標記
# backfilled_at + suppress_notifications=True（唔入今日更新、唔發推播、唔上 Story；
# core.merge_reviewed_backfills 會跨 run 保留）。真正今日新通告 activity15-2026.pdf
# 維持 2026-11-16 不變。
HISTORICAL_DATE_CORRECTIONS: dict[str, tuple[str, str, str]] = {
    "https://www.ylw-scout.org.hk/circular/activity01-2026.pdf": (
        "2026-01-12", "2026-11-16", "ylw-scout.org.hk WP post #1597 發佈日 2026-01-12",
    ),
    "https://www.ylw-scout.org.hk/circular/special02-2026.pdf": (
        "2026-01-01", "2026-11-16", "ylw-scout.org.hk WP post #1507 發佈日 2026-01-01",
    ),
    "https://www.ylw-scout.org.hk/circular/special01-2026.pdf": (
        "2026-01-01", "2026-11-16", "ylw-scout.org.hk WP post #1510 發佈日 2026-01-01",
    ),
    "https://www.ylw-scout.org.hk/circular/training05-2025.pdf": (
        "2025-08-25", "2026-11-16", "ylw-scout.org.hk WP post #1172 發佈日 2025-08-25",
    ),
    "https://www.ylw-scout.org.hk/circular/training03-2025.pdf": (
        "2025-06-09", "2026-11-16", "ylw-scout.org.hk WP post #1071 發佈日 2025-06-09",
    ),
    "https://www.ylw-scout.org.hk/circular/activity03-2025.pdf": (
        "2025-05-15", "2026-11-16", "ylw-scout.org.hk WP post #1062 發佈日 2025-05-15",
    ),
    "https://www.ylw-scout.org.hk/circular/training02-2025.pdf": (
        "2025-05-15", "2026-11-16", "ylw-scout.org.hk WP post #1056 發佈日 2025-05-15",
    ),
    "https://www.ylw-scout.org.hk/circular/admin01-2025.pdf": (
        "2025-05-01", "2026-11-16", "ylw-scout.org.hk WP post #1042 發佈日 2025-05-01",
    ),
    "https://www.ylw-scout.org.hk/circular/activity02-2025.pdf": (
        "2025-05-01", "2026-11-16", "ylw-scout.org.hk WP post #1045 發佈日 2025-05-01",
    ),
    "https://www.ylw-scout.org.hk/circular/special01-2025.pdf": (
        "2025-04-01", "2026-11-16", "ylw-scout.org.hk WP post #1016 發佈日 2025-04-01",
    ),
    "https://www.ylw-scout.org.hk/circular/special05-2024.pdf": (
        "2024-12-05", "2026-11-16", "ylw-scout.org.hk WP post #972 發佈日 2024-12-05",
    ),
    "https://www.ylw-scout.org.hk/circular/special04-2024.pdf": (
        "2024-12-05", "2026-11-16", "ylw-scout.org.hk WP post #968 發佈日 2024-12-05",
    ),
    "https://www.ylw-scout.org.hk/circular/activity08-2024.pdf": (
        "2024-10-14", "2026-11-16", "ylw-scout.org.hk WP post #872 發佈日 2024-10-14",
    ),
    "https://www.ylw-scout.org.hk/circular/activity07-2024.pdf": (
        "2024-10-08", "2026-11-16", "ylw-scout.org.hk WP post #867 發佈日 2024-10-08",
    ),
}

# 2026-12-30 用戶確認：scout.org.hk 防火牆收緊後，CI 由 2026-12-12 起再抽唔到總會通告。
# 官網 2026 年 12 月列表（6 頁 120 行）逐頁對數，cache 少咗 8 條（6 張 PDF ＋ 2 張
# 附件 xlsx）。呢 8 條全部由 agent 線（fetch_page）逐條開過真檔核實：標題／發出日／
# 截止／對象／分類照官網列表欄位，PDF／xlsx 內容亦已對過（見每條 evidence）。
# 補法跟壁峰區先例：一律帶 backfilled_at ＋ suppress_notifications=True，所以
#   * core.merge_reviewed_backfills 喺 Supabase refresh 之後仍然保留（唔會被沖走）；
#   * notify / story_queue / pdf_story_queue / pdf_post_queue 全部跳過（唔發推送、唔上 Story）；
#   * 日期照官網發出日（唔係今日），前端時間窗照常遞減，記錄只增不減。
# 冪等：cache 已有呢個 URL 就自動略過（例如將來 CI 恢復後真抽返）。
# category 欄：官網列表「分類」欄對應嘅類別（政策／指引、行政 歸 announcement，因為
# taxonomy 冇獨立政策類別）；有填就會蓋過標題規則，冇填就交返 extract_subscription_metadata。
HQ_BACKFILL_DATE = "2026-12-30"
MISSING_HQ_BACKFILLS: dict[str, dict[str, str]] = {
    "https://scout.org.hk/uploads/tc/circulars/27054/%E7%B8%BD%E7%9B%A3%E4%BF%B1%E6%A8%82%E9%83%A82026%E5%B9%B412%E6%9C%88%E8%99%9F%E6%9C%83%E8%A8%8A.pdf": {
        "title": "總監俱樂部2026年12月號會訊",
        "date": "2026-12-22",
        "deadline": "",
        "audience": "成年成員、公眾",
        "audience_evidence": "官網列表「對象」欄：成年成員,公眾（單位：總監俱樂部；分類：公布）",
        "fee": "",
        "evidence": "官網列表 22/12/2026、截止「--」、分類「公布」；PDF 內容＝2026 年 12 月號會訊（白浪園之夜回顧、挑竹籤專欄、大閘蟹餐單、年糕預訂），無截止日期",
    },
    "https://scout.org.hk/uploads/tc/circulars/27040/%E8%B3%BD%E9%A6%AC%E6%9C%83%E9%9D%92%E5%B9%B4%E9%A0%98%E8%A2%96%E7%8D%8E%E7%AB%A0%E8%A8%88%E5%8A%83%E7%AC%AC%E4%BA%8C%E6%9C%9F%EF%BC%9A%E5%95%9F%E5%8B%95%E7%A6%AE%E6%9A%A8%E5%90%8C%E6%A8%82%E6%97%A5.pdf": {
        "title": "賽馬會青年領袖獎章計劃第二期:啟動禮暨同樂日",
        "date": "2026-12-18",
        "deadline": "2026-12-28",
        "audience": "所有成員、公眾",
        "audience_evidence": "官網列表「對象」欄：所有成員,公眾（單位：傳訊及公共事務署）；PDF 寫「青少年制服團體成員及其親屬以及公衆人士」",
        "fee": "",
        "evidence": "官網列表 18/12/2026、截止 28/12/2026、分類「活動／訓練」；PDF 內容：啟動禮 14:00／同樂日 15:30，香港童軍中心胡應湘宴會廳，網上報名日期 2027-01-10",
    },
    "https://scout.org.hk/uploads/tc/circulars/27048/%E3%80%8C%E6%80%A7%E7%BD%AA%E8%A1%8C%E5%AE%9A%E7%BD%AA%E7%B4%80%E9%8C%84%E6%9F%A5%E6%A0%B8%E3%80%8D%E5%B8%B8%E8%A6%8B%E5%95%8F%E9%A1%8C.pdf": {
        "title": "「性罪行定罪紀錄查核」常見問題",
        "date": "2026-12-15",
        "deadline": "",
        "audience": "領袖",
        "audience_evidence": "官網列表「對象」欄：領袖（單位：政策通告；分類：政策／指引）；PDF 第 1 條：所有持有有效委任書的總監、領袖（包括教練員）及總會認為有需要之人士必須進行查核",
        "fee": "",
        "evidence": "官網列表 15/12/2026、截止「--」、分類「政策／指引」；PDF 係政策通告第 02/2026 號配套常見問題（9 條）：2026-04-01 起須查核、有效期 3 年、逾期委任終止",
    },
    "https://scout.org.hk/uploads/tc/circulars/27033/P16-26_Poster.pdf": {
        "title": "香港童軍115周年 幼童軍度假營2026 齊迎2027跨年狂歡(Poster)",
        "date": "2026-12-01",
        "deadline": "",
        "audience": "幼童軍、童軍、深資童軍、樂行童軍、成年成員",
        "audience_evidence": "官網列表「對象」欄：幼童軍,童軍,深資童軍,樂行童軍,成年成員（單位：115周年慶祝活動）",
        "fee": "",
        "category": "activity",
        "category_evidence": "官網列表分類：活動／訓練",
        "evidence": "官網列表 01/12/2026、截止「--」、分類「活動／訓練」；PDF 係「齊迎2027跨年狂歡」宣傳海報（2026-12-31 21:30–翌日 00:15 啟航1331），即 27032 嘅其中一晚節目",
    },
    "https://scout.org.hk/uploads/tc/circulars/27032/P16-26.pdf": {
        "title": "賽馬會青年領袖獎章計劃第二期 香港童軍115周年 幼童軍度假營2026–晚間特別節目",
        "date": "2026-12-01",
        "deadline": "2026-12-22",
        "audience": "幼童軍、童軍、深資童軍、樂行童軍、成年成員",
        "audience_evidence": "官網列表「對象」欄：幼童軍,童軍,深資童軍,樂行童軍,成年成員（單位：115周年慶祝活動）；PDF：8 歲或以上",
        "fee": "全免",
        "category": "activity",
        "category_evidence": "官網列表分類：活動／訓練",
        "evidence": "官網列表 01/12/2026、截止 22/12/2026、分類「活動／訓練」；PDF：幼童軍度假營 2026（2026-12-30 至 2027-01-02 啟航1331）三晚特別節目，每晚 100 人、費用全免",
    },
    "https://scout.org.hk/uploads/tc/circulars/27041/Bulletin_R36i6_L.pdf": {
        "title": "九龍地域雙月刊第36卷第5期",
        "date": "2026-12-01",
        "deadline": "",
        "audience": "所有成員、公眾",
        "audience_evidence": "官網列表「對象」欄：所有成員,公眾（單位：九龍地域；分類：公布）",
        "fee": "",
        "evidence": "官網列表 01/12/2026、截止「--」、分類「公布」；PDF 內頁係「九龍地域雙月刊 第36卷 第6期」（2026年12月1日，檔名 Bulletin_R36i6_L.pdf）。官網列表標題誤寫第5期（同 10 月 26311 撞名），記錄照列表原文，唔改",
    },
    "https://scout.org.hk/uploads/tc/circulars/26854/Spec_cir_31-26_form_v.xlsx": {
        "title": "全港專章考驗日報名表格(修訂)",
        "date": "2026-12-01",
        "deadline": "2026-12-30",
        "audience": "幼童軍、童軍、深資童軍、樂行童軍、領袖",
        "audience_evidence": "官網列表「對象」欄：幼童軍,童軍,深資童軍,樂行童軍,領袖（單位：新界東地域）",
        "fee": "HK$50（參加）／HK$100（考章）",
        "category": "activity",
        "category_evidence": "官網列表分類：活動／訓練",
        "evidence": "官網列表 01/12/2026、截止 30/12/2026、分類「活動／訓練」；xlsx 內容＝新界東地域「全港專章考驗日報名表格」（參加者 $50、考章者 $100，電郵 nterase@scout.org.hk）",
    },
    "https://scout.org.hk/uploads/tc/circulars/26970/Adm34-form.xlsx": {
        "title": "2027年旅團獎勵計劃評分報告及評分表",
        "date": "2026-12-01",
        "deadline": "",
        "audience": "領袖",
        "audience_evidence": "官網列表「對象」欄：領袖（單位：東九龍地域；分類：行政）",
        "fee": "",
        "evidence": "官網列表 01/12/2026、截止「--」、分類「行政」；xlsx 內容＝東九龍地域「旅團獎勵計劃 評分報告 2027」（評選期 2026-01-01 至 2026-12-31）",
    },
}

_DOUBLE_PDF_RE = re.compile(r"(?:\.pdf){2,}$", re.IGNORECASE)


def _canonical_notice_url(url: str) -> str:
    """回傳已知錯位連結嘅正確 URL；無需修正則回原字串。"""
    if not url:
        return ""
    if url in URL_CORRECTIONS:
        return URL_CORRECTIONS[url]
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    if host in {"ylw-scout.org.hk", "www.ylw-scout.org.hk"} and (parts.path or "").lower().startswith("/circular/"):
        if _DOUBLE_PDF_RE.search(parts.path or ""):
            new_path = _DOUBLE_PDF_RE.sub(".pdf", parts.path)
            return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))
    return url


def _migrate_cache_urls(cache: dict, enrich: dict) -> int:
    """把 cache（data + notices）同 enrich 入面嘅錯位 `.pdf.pdf` 網址搬去真單一 `.pdf`，
    同時保留最早 captured_date 並清走舊 404 錯誤記錄。回傳實際改動筆數。
    """
    changed = 0
    arrays: list[tuple[str, list]] = []
    for source_name, arr in (cache.get("data") or {}).items():
        if isinstance(arr, list):
            arrays.append((source_name, arr))
    if isinstance(cache.get("notices"), list):
        arrays.append(("", cache["notices"]))

    for default_source, arr in arrays:
        deduped: list[dict] = []
        by_key: dict[tuple[str, str], dict] = {}
        list_modified = False
        for item in arr:
            if not isinstance(item, dict):
                deduped.append(item)
                continue
            raw_pdf = str(item.get("pdf_url") or "")
            raw_url = str(item.get("url") or "")
            new_pdf = _canonical_notice_url(raw_pdf) if raw_pdf else ""
            new_url = _canonical_notice_url(raw_url) if raw_url else ""
            if new_pdf != raw_pdf:
                item["pdf_url"] = new_pdf
                list_modified = True
                changed += 1
            if raw_url and new_url != raw_url:
                item["url"] = new_url
                list_modified = True
            eff_url = str(item.get("pdf_url") or item.get("url") or "")
            src = str(item.get("source_site") or default_source or "")
            key = (src, eff_url)
            if eff_url and key in by_key:
                # 同一來源同時有舊 .pdf.pdf 同新 .pdf 兩條記錄時，合併並保留最早入庫日
                keeper = by_key[key]
                for date_field in ("captured_date", "date"):
                    old_d = str(keeper.get(date_field) or "")
                    cur_d = str(item.get(date_field) or "")
                    if cur_d and (not old_d or cur_d < old_d):
                        keeper[date_field] = cur_d
                list_modified = True
                changed += 1
                continue
            if eff_url:
                by_key[key] = item
            deduped.append(item)
        if list_modified and len(deduped) != len(arr):
            arr[:] = deduped

    for old_url in list(enrich.keys()):
        new_url = _canonical_notice_url(old_url)
        if new_url == old_url:
            continue
        old_entry = enrich.pop(old_url, None)
        changed += 1
        if isinstance(old_entry, dict) and not old_entry.get("error") and new_url not in enrich:
            enrich[new_url] = old_entry

    return changed


def _is_category_tag(tag: Any) -> bool:
    """True for top-level category IDs and branch-scoped all-training IDs."""
    value = str(tag or "")
    return value.startswith(("category:", "activity:", "training:"))


def _category_ids(categories: list[dict]) -> set[str]:
    ids = set()
    for category in categories:
        category_id = category.get("id")
        if category_id == "activity":
            ids.add(f"activity:{category.get('subtype', 'other').replace('_', '-')}")
        elif category_id:
            ids.add(f"category:{category_id}")
    return ids


def _cache_item(cache: dict, url: str) -> dict | None:
    """搵返 cache.json 入面呢個 URL 嘅通告（data 分組優先，再睇 notices）。"""
    for arr in (cache.get("data") or {}).values():
        if not isinstance(arr, list):
            continue
        for item in arr:
            if isinstance(item, dict) and (item.get("pdf_url") or item.get("url") or "") == url:
                return item
    for item in cache.get("notices") or []:
        if isinstance(item, dict) and (item.get("pdf_url") or item.get("url") or "") == url:
            return item
    return None


def _set_title_in_cache(cache: dict, url: str, title: str) -> int:
    """cache.json 嘅 data[source] 同 notices 兩份副本都要改，避免 UI／推播唔同步。"""
    changed = 0
    arrays = [a for a in (cache.get("data") or {}).values() if isinstance(a, list)]
    arrays.append(cache.get("notices") or [])
    for arr in arrays:
        for item in arr:
            if not isinstance(item, dict):
                continue
            if (item.get("pdf_url") or item.get("url") or "") != url:
                continue
            if item.get("title") != title:
                item["title"] = title
                changed += 1
    return changed


def _apply_historical_date_corrections(cache: dict, enrich: dict) -> int:
    """還原被誤蓋今日入庫日嘅舊通告日期（data + notices + enrich 同步，重排並修正 daily_new）。

    冪等：已對齊嘅記錄唔會重寫，第二次執行回傳 0。
    """
    redated_urls: set[str] = set()
    redated_from_run_date: set[str] = set()
    touched_sources: set[str] = set()
    notices_touched = False

    last_run = (cache.get("_meta") or {}).get("last_run")
    run_date = str(last_run.get("updated_at") or "")[:10] if isinstance(last_run, dict) else ""

    for source_name, arr in (cache.get("data") or {}).items():
        if not isinstance(arr, list):
            continue
        for item in arr:
            if not isinstance(item, dict):
                continue
            url = str(item.get("pdf_url") or item.get("url") or "")
            spec = HISTORICAL_DATE_CORRECTIONS.get(url)
            if not spec:
                continue
            hist_date, backfill_date, _evidence = spec
            old_cap = str(item.get("captured_date") or item.get("date") or "")
            needs_change = (
                item.get("date") != hist_date
                or item.get("captured_date") != hist_date
                or item.get("published_date") != hist_date
                or item.get("backfilled_at") != backfill_date
                or item.get("suppress_notifications") is not True
            )
            if needs_change:
                if run_date and old_cap == run_date and hist_date != run_date:
                    redated_from_run_date.add(url)
                item["date"] = hist_date
                item["captured_date"] = hist_date
                item["published_date"] = hist_date
                item["backfilled_at"] = backfill_date
                item["suppress_notifications"] = True
                redated_urls.add(url)
                touched_sources.add(source_name)

    notices = cache.get("notices")
    if isinstance(notices, list):
        for item in notices:
            if not isinstance(item, dict):
                continue
            url = str(item.get("pdf_url") or item.get("url") or "")
            spec = HISTORICAL_DATE_CORRECTIONS.get(url)
            if not spec:
                continue
            hist_date, backfill_date, _evidence = spec
            old_cap = str(item.get("captured_date") or "")
            needs_change = (
                item.get("captured_date") != hist_date
                or item.get("published_date") != hist_date
                or item.get("backfilled_at") != backfill_date
                or item.get("suppress_notifications") is not True
                or ("date" in item and item.get("date") != hist_date)
            )
            if needs_change:
                if run_date and old_cap == run_date and hist_date != run_date:
                    redated_from_run_date.add(url)
                if "date" in item:
                    item["date"] = hist_date
                item["captured_date"] = hist_date
                item["published_date"] = hist_date
                item["backfilled_at"] = backfill_date
                item["suppress_notifications"] = True
                redated_urls.add(url)
                notices_touched = True

    for source_name in touched_sources:
        arr = cache["data"][source_name]
        arr.sort(
            key=lambda x: (
                (x.get("date") or x.get("captured_date") or "") if isinstance(x, dict) else "",
                (x.get("title") or "") if isinstance(x, dict) else "",
            ),
            reverse=True,
        )

    if notices_touched and isinstance(notices, list):
        notices.sort(
            key=lambda x: (
                (x.get("captured_date") or "") if isinstance(x, dict) else "",
                (x.get("source_site") or "") if isinstance(x, dict) else "",
                (x.get("title") or "") if isinstance(x, dict) else "",
            ),
            reverse=True,
        )

    if redated_urls and isinstance(last_run, dict) and run_date:
        if isinstance(notices, list):
            # 同 core.py 一致：daily_new 反數所有來源（含 data["Scout System"]）嘅今日入庫數
            seen_today: set[tuple[str, str]] = set()
            for src_name, arr in (cache.get("data") or {}).items():
                if not isinstance(arr, list):
                    continue
                for r in arr:
                    if isinstance(r, dict) and (r.get("captured_date") or r.get("date") or "") == run_date:
                        u = str(r.get("pdf_url") or r.get("url") or "")
                        if u:
                            seen_today.add((src_name, u))
            for r in notices:
                if isinstance(r, dict) and (r.get("captured_date") or "") == run_date:
                    u = str(r.get("pdf_url") or r.get("url") or "")
                    s = str(r.get("source_site") or "")
                    if u:
                        seen_today.add((s, u))
            last_run["daily_new"] = len(seen_today)
        if redated_from_run_date and isinstance(last_run.get("new"), int):
            last_run["new"] = max(0, last_run["new"] - len(redated_from_run_date))

    for url, (hist_date, backfill_date, evidence) in HISTORICAL_DATE_CORRECTIONS.items():
        if _cache_item(cache, url) is None:
            continue
        entry = enrich.get(url)
        if not isinstance(entry, dict):
            continue
        if (
            entry.get("published_date") != hist_date
            or entry.get("reviewed_at") != backfill_date
            or entry.get("date_evidence") != evidence
        ):
            entry["published_date"] = hist_date
            entry["reviewed_at"] = backfill_date
            entry["date_evidence"] = evidence
            redated_urls.add(url)

    return len(redated_urls)


def _rewrite_category_metadata(record: dict) -> None:
    """用現行規則重算分類／訂閱標籤，保留獨立嘅課程 topic 標籤。"""
    source = record.get("source", record.get("source_site", ""))
    metadata = extract_subscription_metadata(
        record.get("title", ""),
        "",  # 標題先決；唔好再餵 PDF 內文（2026-10-09 用戶規則）
        record.get("audience", ""),
        source=source,
    )
    new_categories = metadata["categories"]
    new_category_ids = _category_ids(new_categories)

    old_tags = record.get("subscription_tags") or []
    record["subscription_tags"] = sorted(
        {str(tag) for tag in old_tags if not _is_category_tag(tag)} | new_category_ids
    )
    old_details = record.get("subscription_tag_details") or []
    kept_details = [
        detail for detail in old_details
        if isinstance(detail, dict) and not _is_category_tag(detail.get("id"))
    ]
    replacement_details = [
        detail for detail in metadata["subscription_tag_details"]
        if detail.get("id") in new_category_ids
    ]
    detail_by_id = {detail["id"]: detail for detail in kept_details + replacement_details}
    record["subscription_tag_details"] = [detail_by_id[key] for key in sorted(detail_by_id)]
    record["categories"] = new_categories
    record["branch_tags"] = metadata["branch_tags"]
    record["subscription_catalog_version"] = metadata["catalog_version"]


# 類別 ID → 中文標籤（subscription_tagging.CATEGORY_LABELS 嘅同一套對照）。
_CATEGORY_LABELS = {
    "training": "訓練",
    "service": "服務",
    "activity": "活動",
    "competition": "比賽",
    "announcement": "公布",
}


def _inject_missing_hq_backfills(cache: dict, enrich: dict) -> int:
    """補回官網有、cache 冇嘅總會通告（2026-12-30 離線核實，冪等）。

    兩份 cache 副本（`data["總會"]` ＋ `notices`）同一條 enrich entry 一齊寫，
    欄位形狀照 `core.build_grouped_cache`；有改動就跟住重排 + 更新
    `meta.total_notices`。冪等：cache 已有該 URL 就略過。
    """
    source = "總會"
    data = cache.get("data")
    if not isinstance(data, dict):
        data = cache["data"] = {}
    grouped = data.get(source)
    if not isinstance(grouped, list):
        grouped = data[source] = []
    notices = cache.get("notices")
    if not isinstance(notices, list):
        notices = cache["notices"] = []

    injected = 0
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for url, spec in MISSING_HQ_BACKFILLS.items():
        if _cache_item(cache, url):
            continue
        issue_date = spec["date"]
        title = spec["title"]
        audience = spec["audience"]
        metadata = extract_subscription_metadata(title, "", audience, source=source)

        # 官網列表「分類」欄明確寫咗類別就照用（標題規則估錯嘅時候以官網為準）
        forced = (spec.get("category") or "").strip()
        if forced and not any(c.get("id") == forced for c in metadata["categories"]):
            evidence = [spec.get("category_evidence") or f"官網列表分類：{forced}"]
            category = {"id": forced, "label": _CATEGORY_LABELS.get(forced, "公布"),
                        "score": 3.0, "evidence": evidence}
            if forced == "activity":
                category["subtype"] = "other"
            metadata["categories"] = [category]
            tag_id = "activity:other" if forced == "activity" else f"category:{forced}"
            kept_tags = {t for t in metadata["subscription_tags"] if not _is_category_tag(t)}
            kept_details = {
                d["id"]: d for d in metadata["subscription_tag_details"]
                if isinstance(d, dict) and not _is_category_tag(d.get("id"))
            }
            kept_tags.add(tag_id)
            kept_details[tag_id] = {
                "id": tag_id,
                "label": "其他活動" if forced == "activity" else f"所有{_CATEGORY_LABELS.get(forced, '公布')}",
                "group": "活動" if forced == "activity" else _CATEGORY_LABELS.get(forced, "公布"),
                "kind": "activity" if forced == "activity" else "category",
                "evidence": evidence,
            }
            metadata["subscription_tags"] = sorted(kept_tags)
            metadata["subscription_tag_details"] = [kept_details[k] for k in sorted(kept_details)]

        grouped.append({
            "title": title,
            "url": url,
            "pdf_url": url,
            "date": issue_date,
            "captured_date": issue_date,
            "source_site": source,
            "region": source,
            "published_date": issue_date,
            "backfilled_at": HQ_BACKFILL_DATE,
            "suppress_notifications": True,
        })
        notices.append({
            "source_site": source,
            "region": source,
            "pdf_url": url,
            "title": title,
            "captured_date": issue_date,
            "published_date": issue_date,
            "backfilled_at": HQ_BACKFILL_DATE,
            "suppress_notifications": True,
        })
        enrich[url] = {
            "source": source,
            "title": title,
            "deadline": spec["deadline"],
            "audience": audience,
            "audience_evidence": spec["audience_evidence"],
            "fee": spec["fee"],
            "categories": metadata["categories"],
            "branch_tags": metadata["branch_tags"],
            "subscription_tags": metadata["subscription_tags"],
            "subscription_tag_details": metadata["subscription_tag_details"],
            "subscription_catalog_version": metadata["catalog_version"],
            "method": "site-listing",
            "error": "",
            "title_check": "verified",
            "published_date": issue_date,
            "reviewed_at": HQ_BACKFILL_DATE,
            "date_evidence": spec["evidence"],
            "evidence_url": url,
            "enriched_at": now,
            "enrich_version": ENRICH_VERSION,
            "notice_correction": REVIEW_LABEL,
        }
        injected += 1

    if injected:
        grouped.sort(
            key=lambda x: ((x.get("date") or x.get("captured_date") or ""), x.get("title") or ""),
            reverse=True,
        )
        notices.sort(
            key=lambda x: ((x.get("captured_date") or ""), x.get("source_site") or "", x.get("title") or ""),
            reverse=True,
        )
        meta = cache.get("meta")
        if isinstance(meta, dict) and "total_notices" in meta:
            meta["total_notices"] = len(notices)
    return injected


def apply_corrections(enrich: dict, cache: dict | None = None) -> dict[str, int]:
    """Mutate notice metadata in place; leave notice inventory intact.

    ``cache`` is optional so the original unit tests can exercise category
    corrections in isolation. Title/inventory corrections need the cache.
    """
    corrected = 0
    restored_titles = 0
    injected = 0
    migrated_urls = 0
    repaired_pdfs = 0
    redated_notices = 0
    backfilled_hq = 0

    # 0) 修正錯位 `.pdf.pdf` 連結（cache 兩份副本 + enrich 同步，保留原入庫日）
    if cache:
        migrated_urls = _migrate_cache_urls(cache, enrich)

    # 1) 還原寫壞咗嘅通告名（cache + enrich 同步，唔會再被 reapply 蓋走）
    if cache:
        for url, title in TITLE_CORRECTIONS.items():
            entry = enrich.get(url)
            if not isinstance(entry, dict) or _cache_item(cache, url) is None:
                continue
            if _set_title_in_cache(cache, url, title):
                restored_titles += 1
            if entry.get("title") != title or entry.get("title_check") != "verified":
                entry["title"] = title
                entry["title_check"] = "verified"
                entry["title_restored_by"] = REVIEW_LABEL
            # 舊嘅假標題曾經被當成 PDF 標題寫入；留低 audit 但唔再生效。
            if entry.get("listing_title") == entry.get("title"):
                entry.pop("listing_title", None)

        # 1.5) 還原被誤蓋今日入庫日嘅歷史舊通告（喺標題還原後執行，確保排序用正確標題）
        redated_notices = _apply_historical_date_corrections(cache, enrich)

    # 2) 補歲數／「支部或以上」抽出嘅 labelled audience
    for url, audience in AUDIENCE_CORRECTIONS.items():
        entry = enrich.get(url)
        if isinstance(entry, dict) and entry.get("audience") != audience:
            entry["audience"] = audience

    # 3) 用戶確認嘅分類修正（標題為準，套用到所有鏡像副本）
    for record in enrich.values():
        if not isinstance(record, dict) or record.get("title") not in CATEGORY_CORRECTIONS:
            continue
        _rewrite_category_metadata(record)
        corrected += 1

    # 4) 網頁型通告：enrich.py 唔會處理，幫佢補一條標題分類 entry
    if cache:
        for url, expected_category in UNENRICHED_NOTICE_URLS.items():
            item = _cache_item(cache, url)
            if not item:
                continue
            title = str(item.get("title") or "")
            if not title:
                continue
            record = enrich.get(url)
            current_ids = [c.get("id") for c in (record or {}).get("categories", []) if isinstance(c, dict)]
            if record and current_ids == [expected_category] and record.get("enrich_version") == ENRICH_VERSION:
                continue
            source = str(item.get("source_site") or item.get("region") or "")
            metadata = extract_subscription_metadata(title, "", "", source=source)
            categories = metadata["categories"]
            # 用戶已裁定嘅類別優先用；其餘情況照權威規則。
            if not any(c.get("id") == expected_category for c in categories):
                categories = [{"id": expected_category,
                               "label": {"competition": "比賽", "activity": "活動",
                                         "service": "服務", "training": "訓練",
                                         "announcement": "公布"}.get(expected_category, "公布"),
                               "score": 3.0, "evidence": ["用戶確認 2026-11-04"]}]
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            # 將軍澳區標題自帶「(截止: YYYY-MM-DD)」，順手填返前端顯示用嘅截止日。
            deadline_match = re.search(r"\(截止[:：]\s*(\d{4}-\d{2}-\d{2})\)", title)
            enrich[url] = {
                "source": source,
                "title": title,
                "deadline": deadline_match.group(1) if deadline_match else "",
                "audience": "",
                "audience_evidence": "",
                "fee": "",
                "categories": categories,
                "branch_tags": metadata["branch_tags"],
                "subscription_tags": sorted(
                    set(metadata["subscription_tags"])
                    | {f"category:{expected_category}"}
                ),
                "subscription_tag_details": metadata["subscription_tag_details"],
                "subscription_catalog_version": metadata["catalog_version"],
                "method": "site-listing",
                "error": "",
                "title_check": "verified",
                "enriched_at": now,
                "enrich_version": ENRICH_VERSION,
                "notice_correction": REVIEW_LABEL,
            }
            injected += 1

        # 5) 補齊因 `.pdf.pdf` 404 而漏抽嘅真 PDF 核實欄位（若 enrich.py 已成功實抽則不覆寫）
        for url, spec in REPAIRED_PDF_BACKFILLS.items():
            item = _cache_item(cache, url)
            if not item:
                continue
            existing = enrich.get(url)
            if isinstance(existing, dict) and not existing.get("error") and existing.get("deadline") and existing.get("audience"):
                continue
            title = str(item.get("title") or spec["title"])
            source = str(item.get("source_site") or spec["source"])
            audience = spec["audience"]
            metadata = extract_subscription_metadata(title, "", audience, source=source)
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            enrich[url] = {
                "source": source,
                "title": title,
                "deadline": spec["deadline"],
                "audience": audience,
                "audience_evidence": spec["audience_evidence"],
                "fee": spec["fee"],
                "categories": metadata["categories"],
                "branch_tags": metadata["branch_tags"],
                "subscription_tags": metadata["subscription_tags"],
                "subscription_tag_details": metadata["subscription_tag_details"],
                "subscription_catalog_version": metadata["catalog_version"],
                "method": "text",
                "error": "",
                "title_check": "verified",
                "enriched_at": now,
                "enrich_version": ENRICH_VERSION,
                "notice_correction": REVIEW_LABEL,
            }
            repaired_pdfs += 1

        # 6) 補回 2026-12 月官網有、cache 冇嘅總會通告（2026-12-30 離線核實，共 8 條）
        backfilled_hq = _inject_missing_hq_backfills(cache, enrich)

    summary = {"corrected_categories": corrected}
    if restored_titles:
        summary["restored_titles"] = restored_titles
    if injected:
        summary["injected_entries"] = injected
    if migrated_urls:
        summary["migrated_urls"] = migrated_urls
    if repaired_pdfs:
        summary["repaired_pdfs"] = repaired_pdfs
    if redated_notices:
        summary["redated_notices"] = redated_notices
    if backfilled_hq:
        summary["backfilled_missing_hq"] = backfilled_hq
    return summary


def main() -> None:
    enrich = json.loads(ENRICH_PATH.read_text(encoding="utf-8"))
    cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    summary = apply_corrections(enrich, cache)
    ENRICH_PATH.write_text(json.dumps(enrich, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Reviewed notice corrections: " + ", ".join(f"{key}={value}" for key, value in summary.items()))


if __name__ == "__main__":
    main()
