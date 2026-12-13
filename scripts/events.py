#!/usr/bin/env python3
"""무신사 메인에 걸린 지금 진행 중인 큰 세일(무진장·결산 빅세일 등) 공개 행사 페이지를 헤드리스 브라우저로 열고,
페이지가 스스로 불러오는 행사 구성 파일(쿠폰·브랜드데이·라이브 일정·이벤트)을 기록해 data/events.json 에 저장.
행사 페이지 주소는 무신사 메인 배너·메뉴에서 매번 새로 찾고, 없으면 config.json 의 event_url 을 씀.
실패하거나 아무것도 못 읽으면 기존 파일을 유지. (Playwright 필요)
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "events.json"
C = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
HOME = "https://www.musinsa.com/main/musinsa/recommend"
FALLBACK = C.get("event_url") or "https://www.musinsa.com/campaign/mujinjangsale/teasing"


KST = timezone(timedelta(hours=9))
WEEK = "월화수목금토일"
SALE_WORDS = ("세일", "무진장", "블랙프라이데이", "블프", "시즌오프", "페스타", "위크")


def pick_campaign(links):
    """메인에 걸린 캠페인 링크 중 '지금 진행 중인 큰 행사'를 고름.
    브랜드별 하위 페이지(/brand/x/campaign/같은행사)가 많이 걸려 있을수록, 세일·종료까지 같은 말이 있을수록 점수가 높음."""
    score = {}
    for href, text in links:
        m = re.search(r"musinsa\.com/(?:brand/[^/]+/)?campaign/([^/?#]+)", href)
        if not m or m.group(1) in ("list", "payevent", "index"):
            continue
        slug = m.group(1)
        sc = 1 + (2 if "/brand/" in href else 0)
        if "종료까지" in text or "남음" in text:
            sc += 4
        if any(w in text for w in SALE_WORDS):
            sc += 2
        if "/brand/" not in href and len(text) <= 12 and "세일" in text:
            sc += 3  # 상단 메뉴 탭 (예: '결산 빅세일')
        score[slug] = score.get(slug, 0) + sc
    if not score:
        return None, None
    slug = max(score, key=score.get)
    print(f"[events] 메인 행사 후보: {sorted(score.items(), key=lambda x: -x[1])[:4]}")
    # 메인 배너의 '종료까지 N일 HH:MM:SS 남음' → 행사 끝나는 시각
    end = None
    for href, text in links:
        m = re.search(r"종료까지\s*(?:(\d+)일\s*)?(\d{1,2}):(\d{2}):(\d{2})", text)
        if m and f"/campaign/{slug}" in href:
            d, h, mi, se = (int(x or 0) for x in m.groups())
            end = datetime.now(KST) + timedelta(days=d, hours=h, minutes=mi, seconds=se)
            break
    return f"https://www.musinsa.com/campaign/{slug}", end


def tt(m):
    t = (m.get("content") or {}).get("titleTimer") or {}
    return (t.get("title") or "").strip(), (t.get("subTitle") or "").strip()


def parse(modules):
    coupons, brand_days, lives, benefits = [], [], [], []
    for m in sorted(modules, key=lambda m: m.get("seq") or 0):
        kind, c = m.get("moduleType"), m.get("content") or {}
        title, sub = tt(m)
        base = {"start": m.get("displayStartDt"), "end": m.get("displayEndDt")}
        if kind == "KR_COUPON":
            coupons.append({**base, "title": title or c.get("couponName") or "", "name": c.get("couponName") or "", "sub": sub})
        elif kind == "CONTENTS_LIST":
            tabs = []
            for tab in c.get("moduleTabList") or []:
                brands = [
                    {"name": (x.get("title") or "").strip(), "desc": (x.get("subTitle") or "").strip(),
                     "label": (x.get("label") or "").strip(), "image": x.get("imageUrl") or ""}
                    for x in tab.get("contentsList") or [] if x.get("title")
                ]
                if brands:
                    tabs.append({"name": (tab.get("tabName") or "").strip(), "brands": brands})
            if tabs:
                brand_days.append({**base, "title": title or m.get("anchorTitle") or "브랜드데이", "tabs": tabs})
        elif kind == "LIVECOMMERCE":
            for x in c.get("chartList") or []:
                raw = (x.get("title") or "").strip()
                parts = re.split(r"\s*[|ㅣ]\s*", raw, maxsplit=1)
                brand, desc = (parts[0], parts[1]) if len(parts) == 2 else (raw, "")
                link = x.get("link") or ""
                if link.startswith("/"):
                    link = "https://www.musinsa.com" + link
                lives.append({
                    "brand": brand.strip(), "desc": (desc or x.get("subTitle") or "").strip(),
                    "date": x.get("onAirDateText") or "", "time": (x.get("onAirTimeText") or "").strip(),
                    "label": x.get("labelType") or "", "image": x.get("thumbnail") or "", "link": link,
                })
        elif title and kind in ("IMAGE", "IMAGEGOODS", "LIMITED_SALE", "BRAND_TOGGLE"):
            benefits.append({**base, "title": title, "sub": sub, "tag": m.get("anchorTitle") or ""})
    seen, uniq = set(), []
    for l in lives:
        k = (l["brand"], l["date"], l["time"])
        if k not in seen:
            seen.add(k)
            uniq.append(l)
    return coupons, brand_days, uniq, benefits


def main():
    from playwright.sync_api import sync_playwright

    modules = {}

    def on_response(r):
        if "campaign_service/rcb/cpcms" not in r.url or "module_" not in r.url:
            return
        try:
            j = r.json()
        except Exception:
            return
        if isinstance(j, dict) and j.get("uuid"):
            modules[j["uuid"]] = j

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome" if "--chrome" in sys.argv else None, headless=True)
        page = browser.new_page(locale="ko-KR", viewport={"width": 1280, "height": 2400})
        url, end = FALLBACK, None
        try:
            page.goto(HOME, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(4000)
            links = page.eval_on_selector_all(
                "a[href*='/campaign/']",
                "els => els.map(e => [e.href.split('?')[0], (e.innerText || e.getAttribute('aria-label') || '').trim()])")
            print(f"[events] 메인 열림: {page.url} · 캠페인 링크 {len(links)}개")
            found, end = pick_campaign(links)
            url = found or url
        except Exception as exc:
            print(f"[events] 메인 열기 실패: {exc}", file=sys.stderr)
        page.on("response", on_response)
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(5000)
        for _ in range(25):
            page.evaluate("window.scrollBy(0, 1800)")
            page.wait_for_timeout(500)
        page.wait_for_timeout(1500)
        name = page.title().split("|")[0].strip()
        text = page.inner_text("body")
        browser.close()

    coupons, brand_days, lives, benefits = parse(modules.values())
    if not (coupons or brand_days or lives):
        print(f"[events] {url} 에서 행사 정보를 못 읽음 → 기존 데이터 유지", file=sys.stderr)
        return
    # 페이지에 기간이 여러 개 적혀 있으면(1차·2차 등) 가장 넓은 전체 기간으로
    spans = re.findall(r"(\d{1,2})\.(\d{1,2})\(([^)])\)\s*-\s*(\d{1,2})\.(\d{1,2})\(([^)])\)", text)
    period = ""
    if spans:
        a = min(spans, key=lambda x: (int(x[0]), int(x[1])))
        b = max(spans, key=lambda x: (int(x[3]), int(x[4])))
        period = f"{int(a[0]):02d}.{int(a[1]):02d}({a[2]}) - {int(b[3]):02d}.{int(b[4]):02d}({b[5]})"
        print(f"[events] 기간 후보 {len(spans)}개 → {period}")
    if end:  # 메인 카운트다운이 더 정확 (페이지 속 기간은 1차·2차처럼 나뉘어 있을 때가 많음)
        period = f"~ {end.month:02d}.{end.day:02d}({WEEK[end.weekday()]}) 까지"
        print(f"[events] 종료 카운트다운 → {period}")
    data = {
        "name": name, "url": url, "period": period,
        "fetched": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "end": end.isoformat(timespec="minutes") if end else "",
        "coupons": coupons, "brand_days": brand_days, "lives": lives, "benefits": benefits,
    }
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[events] {name}: 쿠폰 {len(coupons)}, 브랜드데이 {sum(len(t['brands']) for b in brand_days for t in b['tabs'])}, 라이브 {len(lives)}, 이벤트 {len(benefits)}")


if __name__ == "__main__":
    main()
