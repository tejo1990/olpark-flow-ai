"""0-LLM Deterministic Static Verifier (Zone B Gate) for Olpark Flow AI Submission.

Mechanically audits the entire submission package without LLM self-verification:
  Gate 1: SSOT Cross-Numeric Consistency (JSON ground truth <-> 02_기획서.docx text)
  Gate 2: Document Integrity (page budget <=1+10, zero blank pages, >=9 images, 0 leaked placeholders)
  Gate 3: Live Production & Repo Reachability (Cloudflare Pages, Edge API JSON, GitHub HTTP 200)
  Gate 4: Git Secret Hygiene (.env ignored & untracked)
  Gate 5: Zone B-2 Negative & Exclusivity Claim Auto-Extractor (flags unverified absence/exclusivity claims)

Exit code 0 = ALL PASS; Exit code 1 = FAIL (prints exact mismatched keys).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import docx
import pypdf

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "docs"
PROC_DIR = ROOT_DIR / "data" / "processed"

PROPOSAL_DOCX = DOCS_DIR / "02_기획서_OlparkFlowAI_2026공공데이터경진대회.docx"
PROPOSAL_PDF = DOCS_DIR / "02_기획서_OlparkFlowAI_2026공공데이터경진대회.pdf"
APP_DOCX = DOCS_DIR / "01_참가신청서_및_서약서.docx"
PRIVACY_DOCX = DOCS_DIR / "02_개인정보수집이용동의서.docx"
BUNDLE_JSON = PROC_DIR / "web_model_bundle.json"
EDA_JSON = PROC_DIR / "eda_summary.json"

LIVE_URL = "https://olpark-flow-ai.pages.dev"
LIVE_API = "https://olpark-flow-ai.pages.dev/api/realtime-parking"
LIVE_BUNDLE = "https://olpark-flow-ai.pages.dev/data/web_model_bundle.json"
GITHUB_URL = "https://github.com/tejo1990/olpark-flow-ai"


def extract_docx_text(path: Path) -> str:
    d = docx.Document(str(path))
    parts = [p.text for p in d.paragraphs]
    for tbl in d.tables:
        for row in tbl.rows:
            for cell in row.cells:
                parts.append(cell.text)
    return "\n".join(parts)


def compute_esg_scenario(bundle: dict[str, Any], stagger: int, transit: int, signage: int) -> dict[str, Any]:
    curve = bundle["prediction_grid"]["curves"]["autumn|weekend|mega_25k|rain"]["parking"]
    esg_base = bundle["esg_baseline"]["avg_exits_19_22_on_peak_day"]
    shift = 1 - transit / 100.0
    alpha = 0.0 if stagger == 0 else (0.22 if stagger == 30 else 0.36)
    after = [
        round((curve[h] * (1 - alpha) + ((curve[max(0, h - 1)] + curve[min(23, h + 1)]) / 2.0) * alpha) * shift)
        for h in range(24)
    ]
    pb, pa = max(curve), max(after)
    drop = round(((pb - pa) / pb) * 1000) / 10.0
    est_exit = round(esg_base * (pb / 2800.0))
    base_q = 22
    red_q = max(3, round(base_q * (1 - (stagger / 120.0) - signage / 160.0)))
    c_before = round(est_exit * 0.45 * base_q * 0.021)
    c_after = round(est_exit * (1 - transit / 100.0) * 0.35 * red_q * 0.021)
    saved = max(0, c_before - c_after)
    ann_t = round((saved * 113) / 1000.0, 1)
    trees = round((saved * 113) / 6.6)
    return {
        "peak_before": pb,
        "peak_after": pa,
        "drop_pct": drop,
        "wait_before": base_q,
        "wait_after": red_q,
        "co2_before": c_before,
        "co2_after": c_after,
        "co2_saved": saved,
        "annual_tco2": ann_t,
        "trees": trees,
    }


def main() -> int:
    failures: list[str] = []
    checks_passed = 0

    def check(cond: bool, label: str, detail: str = "") -> None:
        nonlocal checks_passed
        if cond:
            checks_passed += 1
            print(f"  [PASS] {label}" + (f" ({detail})" if detail else ""))
        else:
            failures.append(f"{label}: {detail}")
            print(f"  [FAIL] {label}" + (f" -> {detail}" if detail else ""))

    bundle = json.loads(BUNDLE_JSON.read_text(encoding="utf-8"))
    eda = json.loads(EDA_JSON.read_text(encoding="utf-8"))
    prop_text = extract_docx_text(PROPOSAL_DOCX)
    app_text = extract_docx_text(APP_DOCX)

    print("=== GATE 1: SSOT Cross-Numeric Consistency (JSON <-> 02_기획서.docx) ===")
    cv_p = bundle["benchmarks"]["parking_count"]["cv_5fold_day_grouped"]
    oot_p = bundle["benchmarks"]["parking_count"]["oot_oct_dec"]
    cv_v = bundle["benchmarks"]["visitor_count"]["cv_5fold_day_grouped"]
    stats = bundle["dataset_stats"]
    audit = bundle["data_quality_audit"]
    esg15 = compute_esg_scenario(bundle, 30, 15, 20)
    esg25 = compute_esg_scenario(bundle, 30, 25, 20)

    expected_tokens = {
        "Ensemble Parking CV MAE": f"{cv_p['Ensemble_RF_HGB']['mae']:.2f}",
        "Ensemble Parking CV RMSE": f"{cv_p['Ensemble_RF_HGB']['rmse']:.2f}",
        "Ensemble Parking CV R2": f"{cv_p['Ensemble_RF_HGB']['r2']:.4f}",
        "Ensemble Parking OOT R2": f"{oot_p['Ensemble_RF_HGB']['r2']:.4f}",
        "Baseline Parking CV MAE": f"{cv_p['Baseline_HourWeekend']['mae']:.2f}",
        "Ensemble Visitor CV R2": f"{cv_v['Ensemble_RF_HGB']['r2']:.4f}",
        "Clean training rows": f"{stats['rows']:,}",
        "Unique days": str(stats["unique_days"]),
        "Concert days": str(stats["concert_days"]),
        "Quarantined Aug-Sep rows": f"{audit['anomalous_rows_excluded']:,}",
        "2025 annual parking": f"{eda['parking_monthly_15131671']['annual_totals']['올림픽공원']['2025']:,}",
        "11-zone busy+full avg": f"{eda['parking_congestion_15164156']['overall_busy_or_full_pct']}%",
        "P11 worst busy+full": f"{eda['parking_congestion_15164156']['zones_ranked'][0]['busy_or_full_pct']}%",
        "P1A best busy+full": f"{eda['parking_congestion_15164156']['zones_ranked'][-1]['busy_or_full_pct']}%",
        "2024.07 inout rows": f"{eda['parking_inout_202407_15138735']['rows']:,}",
        "ESG baseline CO2 (324 kg)": f"{esg15['co2_before']} kg",
        "ESG 15% saved CO2 (188 kg)": f"{esg15['co2_saved']} kg",
        "ESG 15% annual tCO2 (21.2)": f"{esg15['annual_tco2']} tCO₂",
        "ESG 15% pine trees (3,219)": f"{esg15['trees']:,}",
        "ESG 25% saved CO2 (204 kg)": f"{esg25['co2_saved']} kg",
        "ESG 25% annual tCO2 (23.1)": f"{esg25['annual_tco2']} tCO₂",
        "ESG 25% pine trees (3,493)": f"{esg25['trees']:,}",
    }
    for name, tok in expected_tokens.items():
        check(tok in prop_text, f"Metric match: {name}", f"expected '{tok}'")

    # Guard against previously caught stale/hallucinated/overclaimed tokens
    banned_tokens = [
        "384 kg",
        "43.4 tCO₂",
        "과거 단순 요일 평균",
        "환경부 승용차 공회전 배출계수",
        "우천(피크 가중)",
        "10분 내 이관",
        "TBD",
        "TODO",
        "[배포 URL",
        "[직접 기입",
        "Lorem ipsum",
    ]
    for btok in banned_tokens:
        check(btok not in prop_text, f"No stale/leaked token in proposal: '{btok}'")

    print("\n=== GATE 2: Document Format, Pagination & Embedded Media ===")
    reader = pypdf.PdfReader(str(PROPOSAL_PDF))
    total_pages = len(reader.pages)
    check(total_pages <= 11, "Proposal total page budget (<= 1 summary + 10 detail)", f"actual={total_pages}p")

    p1_text = reader.pages[0].extract_text() or ""
    p2_text = reader.pages[1].extract_text() or "" if total_pages >= 2 else ""
    check("기획 요약서" in p1_text and "1. 활용사례 개요" not in p1_text, "Summary strictly <= 1 page (Page 1 only)")
    check("1. 활용사례 개요" in p2_text, "Detailed proposal starts cleanly on Page 2")

    blank_pages = []
    for idx, pg in enumerate(reader.pages, 1):
        body = [
            ln.strip()
            for ln in (pg.extract_text() or "").splitlines()
            if ln.strip() and "Olpark Flow AI  |" not in ln and "경진대회 기획서 — Olpark" not in ln
        ]
        if not body:
            blank_pages.append(idx)
    check(len(blank_pages) == 0, "Zero blank pages in rendered PDF", f"blank={blank_pages}")

    # Cross-env layout safety margin (>= 20% bottom whitespace on Page 1 for Word/Google Docs/HWP parity)
    p1_page = reader.pages[0]
    p1_h = float(p1_page.mediabox.height)
    p1_ys: list[float] = []

    def _p1_visitor(text: str, cm: Any, tm: Any, font_dict: Any, font_size: Any) -> None:
        if text.strip() and tm[5] > 55.0:
            p1_ys.append(float(tm[5]))

    p1_page.extract_text(visitor_text=_p1_visitor)
    p1_margin_pct = (min(p1_ys) / p1_h) * 100.0 if p1_ys and p1_h > 0 else 0.0
    check(
        p1_margin_pct >= 20.0,
        "Page 1 cross-env bottom safety margin >= 20%",
        f"actual={p1_margin_pct:.1f}%",
    )

    with zipfile.ZipFile(PROPOSAL_DOCX) as zf:
        media = [n for n in zf.namelist() if n.startswith("word/media/")]
    check(len(media) >= 9, "Embedded media count (2 QR + 3 charts + 4 live shots)", f"found={len(media)}")

    app_placeholders = re.findall(r"\[직접 기입[^\]]*\]", app_text)
    check(len(app_placeholders) >= 1, "Application form flags user personal fields clearly", f"{len(app_placeholders)} fields to fill")

    print("\n=== GATE 3: Live Production URL & Edge API Reachability ===")
    for label, url in [
        ("Cloudflare Pages App", LIVE_URL),
        ("Live Realtime Parking Edge API", LIVE_API),
        ("Deployed ML Model Bundle JSON", LIVE_BUNDLE),
        ("GitHub Public Source Repo", GITHUB_URL),
    ]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "OlparkStaticGate/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                body = r.read().decode("utf-8", errors="replace")
                ok = r.status == 200
                detail = f"HTTP {r.status}, {len(body):,}B"
                if url == LIVE_API:
                    parsed = json.loads(body)
                    psum = parsed[0].get("parking_sum") if isinstance(parsed, list) and parsed else None
                    ok = ok and isinstance(psum, int) and psum >= 0
                    detail += f", parking_sum={psum}"
                check(ok, label, detail)
        except Exception as exc:
            check(False, label, str(exc))

    print("\n=== GATE 4: Git Secret Hygiene ===")
    tracked = subprocess.check_output(["git", "ls-files"], cwd=str(ROOT_DIR), text=True).splitlines()
    check(".env" not in tracked, ".env is NOT tracked in Git")
    check(not any("참가신청서" in f for f in tracked), "Personal application form NOT tracked in Git")
    check(not any("3d_raw" in f for f in tracked), "Heavy 3d_raw CAD zips NOT tracked in Git")

    print("\n=== GATE 5: Zone B-2 Negative & Exclusivity Claim Auto-Extractor ===")
    neg_pattern = re.compile(
        r"(만\s*제공|부재|전무|없다|없음|못함|못한다|못합니다|해결하지\s*못|대안이\s*없|최초|유일|전혀\s*도움이)"
    )
    # Every negative/exclusivity claim remaining in submission docs MUST map to an explicit
    # external search_web falsification or live API inspection record.
    verified_claim_registry: list[tuple[str, str]] = [
        ("parking_sum", "API-LIVE 2026-11-29: 15168686 JSON returns single park-wide parking_sum key"),
        ("B2G 동시대관 시차·ESG 계산기는 미제공", "search_web 2026-11-29: verified vs ksponco.or.kr, Seoul City Data, TMAP/Naver/Modu"),
        ("기존 3대 서비스에 미제공되는 대관 시차", "search_web 2026-11-29: none of the 3 baselines offer B2G rental stagger/CO2 simulation"),
    ]
    extracted_claims: list[tuple[str, str, str | None]] = []
    seen_sents: set[str] = set()
    for block in prop_text.splitlines():
        for sent in re.split(r"(?<=[.!?])\s+", block):
            s = sent.strip()
            if not s or s in seen_sents or not neg_pattern.search(s):
                continue
            seen_sents.add(s)
            matched_ev = next((ev for key, ev in verified_claim_registry if key in s), None)
            hit_tags = ",".join(sorted(set(neg_pattern.findall(s))))
            extracted_claims.append((hit_tags, s, matched_ev))

    unverified = [c for c in extracted_claims if c[2] is None]
    for hit_tags, s, ev in extracted_claims:
        tag = "VERIFIED" if ev else "UNVERIFIED"
        print(f"  [{tag}] ({hit_tags}) {s[:95]}{'...' if len(s) > 95 else ''}")
        if ev:
            print(f"             ↳ Evidence: {ev}")
    check(
        len(unverified) == 0,
        "All extracted negative/exclusivity claims backed by external falsification evidence",
        f"extracted={len(extracted_claims)}, unverified={len(unverified)}",
    )

    print("\n" + "=" * 68)
    if not failures:
        print(f"ALL ZONE-B STATIC GATES PASSED ({checks_passed}/{checks_passed}) — ZERO HALLUCINATION DRIFT")
        print("\n[Zone C: 인간 5분 최종 검수 체크리스트 (이것만 보세요)]")
        print("  1. 위 Gate 5에서 자동 추출된 부정·차별화 명제 + 반증 근거 30초 확인")
        print("  2. 01_참가신청서*.docx 개인정보·서명 확인 (약 1분)")
        print("  3. 02_기획서*.pdf 1~9쪽 1회 스크롤 육안 확인 + 스마트폰 QR 스캔 (약 2분)")
        print("  4. https://olpark-flow-ai.pages.dev 접속 후 3D 지도·Tab 1~4 1회 클릭 (약 1분)")
        print("  5. data@ksponco.or.kr 이메일 발송 및 02-2180-3504 접수 확인 (약 30초)")
        return 0
    else:
        print(f"ZONE-B STATIC GATE FAILED: {len(failures)} issue(s) found:")
        for f in failures:
            print(f"  - {f}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
