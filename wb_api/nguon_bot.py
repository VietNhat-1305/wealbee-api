"""Đối chiếu nguồn dữ liệu: bot giọng nói Wealbee cần những loại dữ liệu nào, Wealbee Data API đã có gì, còn thiếu gì,
và chất lượng phần API đã có. Dựng mục "Dữ liệu bot giọng nói cần" trên trang báo cáo (docs/bao-cao, mã hoá).

Danh mục nhu cầu (tên dữ liệu, nguồn bot đang dùng, đề xuất cho đội dev…) nằm ở repo riêng của bot:
VOICE_BOT_DIR/nguon_ngoai.json. Repo này công khai nên code ở đây chỉ có logic chung; máy không có bot (GitHub Actions) thì bỏ qua,
báo cáo dùng kết quả máy Mac đã đẩy lên (data/do/may-vn/nguon_bot.enc, mã hoá).

Tự cập nhật khi API đổi (không gõ tay trạng thái):
- Mỗi lượt quét (chay.py) đọc /v1/openapi.json + /v1/me. Mã băm danh sách đường + sản phẩm khác lần trước, hoặc lần đo đầy đủ
  đã quá DO_LAI_GIO giờ -> đo lại toàn bộ.
- Trạng thái từng nhu cầu suy ra từ danh sách đường + dữ liệu thật: Wealbee thêm đường khớp mẫu của nhu cầu thì nhu cầu tự chuyển
  sang "Có" / "Một phần" và bộ đo gọi thử đường đó. Đường mới không khớp nhu cầu nào hiện ở "đường chưa đối chiếu".
- thay_doi.py ghi Nhật ký thay đổi khi có đường mới / bị bỏ, nhu cầu đổi trạng thái, xếp hạng chất lượng đổi.
- Đối chiếu số API với số bot đang dùng (cùng kỳ) để chấm "khớp nguồn"; dò nguồn ngoài mới trong mã bot để nhắc cập nhật danh mục.

Kiểu nhu cầu (`kieu` trong danh mục): duong (đường khớp mẫu `mau`), co_san (đường có là đủ, chấm ở phần khác của báo cáo), quy,
quy_ky_truoc, tu_doanh, chi_tieu (chỉ tiêu /v1/macro theo tên), bctc_lich_su, kqkd_chi_tiet.
"""
from __future__ import annotations

import ast
import glob
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import ma_hoa

ROOT = Path(__file__).resolve().parent.parent
DO = ROOT / "data" / "do"
TEN_FILE = "nguon_bot.enc"
BASE = "https://data.wealbee.com/v1"
UA = "wealbee-api-monitor/1.0 (+https://github.com/VietNhat-1305/wealbee-api)"
DO_LAI_GIO = 3                     # đo đầy đủ ít nhất mỗi ngần này giờ dù API không đổi (dữ liệu có thể đổi)
DOI_CHIEU_CU_GIO = 72              # kết quả đối chiếu cũ hơn thì không dùng để chấm
BOT = Path(os.environ.get("VOICE_BOT_DIR") or Path.home() / "wealbee-du-an" / "voice-bot")
BOT_HTTP = os.environ.get("VOICE_BOT_URL") or "http://127.0.0.1:8772"
VN = timezone(timedelta(hours=7))
MA_MAU = ("FPT", "HPG", "VCB")     # mã mẫu để đo độ sâu lịch sử BCTC

TRONG_SO = {"cao": 3, "trung_binh": 2, "thap": 1}
DIEM_TT = {"co": 1.0, "mot_phan": 0.5, "app": 0.25, "chua": 0.0}
TEN_TT = {"co": "Có", "mot_phan": "Một phần", "app": "Chỉ app wealbee.com có", "chua": "Chưa có"}
# Đường Data API đã biết, không thuộc nhu cầu nào của bot (không cần báo "chưa đối chiếu")
DUONG_BIET = [r"^/v1/(health|me|filings|events|sources|webhook_endpoints)(/|$)", r"^/v1/market$", r"^/v1/companies(/\{ticker\})?$",
              r"^/v1/companies/\{ticker\}/statements/latest$"]

# Chấm chất lượng phần dữ liệu ĐÃ CÓ: (khoá trong so_lieu, tên, Đạt, Khá, lớn hơn là tốt, đơn vị).
# Phần chỉ thiếu độ phủ (thiếu kỳ, thiếu chỉ tiêu, thiếu dòng) không chấm ở đây: đã tính ở mức đáp ứng.
TIEU_CHI = {
    "quy": [("so_quy", "Số quỹ", 50, 30, True, "quỹ"),
            ("nap_cach_ngay", "Lần nạp dữ liệu gần nhất cách nay", 7, 31, False, "ngày"),
            ("tuoi_danh_muc", "Tuổi danh mục (trung vị ngày số liệu của quỹ)", 31, 62, False, "ngày"),
            ("pt_toan_bo", "Quỹ có toàn bộ danh mục (không chỉ top 10)", 50, 25, True, "%"),
            ("pt_hop_le", "Quỹ có tổng tỷ trọng hợp lệ (0–100,5%)", 100, 95, True, "%")],
    "tu_doanh": [("so_ctck", "Số công ty chứng khoán", 40, 30, True, "công ty"),
                 ("quy_tre", "Số quý chậm so với BCTC đã phải công bố", 0, 1, False, "quý"),
                 ("pt_co_ma", "Công ty có danh mục theo mã", 80, 50, True, "%"),
                 ("pt_cong_khop", "Tổng khớp cộng 3 nhóm FVTPL, AFS, HTM", 100, 95, True, "%")],
    "chi_tieu": [("ky_lich_su", "Số kỳ lịch sử mỗi chỉ tiêu (trung vị)", 24, 12, True, "kỳ"),
                 ("pt_moi", "Chỉ tiêu có kỳ mới nhất đúng hạn", 90, 70, True, "%"),
                 ("cap_nhat_cach_ngay", "Lần cập nhật gần nhất cách nay", 7, 31, False, "ngày")],
}
TC_KHOP = ("pt_khop", "Khớp với nguồn bot đang dùng (cùng kỳ)", 98, 90, True, "%")
NHOM_KQKD = {"Doanh thu, chi phí tài chính": r"financ|interest", "Chi phí bán hàng": r"selling|sales_exp",
             "Chi phí quản lý": r"admin|general_and", "Công ty liên doanh, liên kết": r"associate|joint",
             "Lợi nhuận trước thuế": r"before_tax|pretax|pre_tax", "Thuế thu nhập doanh nghiệp": r"income_tax|tax_expense|corporate_tax"}


# ---------------------------------------------------------------- tiện ích
def _bay_gio() -> datetime:
    return datetime.now(timezone.utc)


def _tg(s) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _ngay(s) -> date | None:
    """'2026-12-07', '07-12-2026', '07/12/2026', '2026-12-07T…' -> date."""
    s = str(s or "").strip()
    for m, (y, mo, d) in ((re.match(r"(\d{4})-(\d{2})-(\d{2})", s), (1, 2, 3)), (re.match(r"(\d{2})[-/](\d{2})[-/](\d{4})$", s), (3, 2, 1))):
        if m:
            try:
                return date(int(m[y]), int(m[mo]), int(m[d]))
            except ValueError:
                return None
    return None


def _cach_ngay(s) -> float | None:
    t = _tg(s)
    if t is None:
        d = _ngay(s)
        if d is None:
            return None
        t = datetime(d.year, d.month, d.day, tzinfo=VN)
    return round((_bay_gio() - t).total_seconds() / 86400, 1)


def _vn(x) -> str:
    """Số kiểu Việt Nam cho câu chữ: 6.5 -> '6,5'."""
    return f"{x:g}".replace(".", ",") if isinstance(x, (int, float)) else str(x)


def _pt(a: int, b: int) -> float | None:
    return round(100 * a / b, 1) if b else None


def _ds(j) -> list:
    if isinstance(j, dict) and isinstance(j.get("data"), list):
        return j["data"]
    return j if isinstance(j, list) else []


def _file(nguon: str) -> Path:
    return DO / nguon / TEN_FILE


def doc(nguon: str) -> dict | None:
    try:
        return ma_hoa.mo_goi(json.loads(_file(nguon).read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 - chưa có / khác mật khẩu
        return None


def danh_muc() -> dict | None:
    try:
        d = json.loads((BOT / "nguon_ngoai.json").read_text(encoding="utf-8"))
        return d if d.get("nhu_cau") else None
    except (OSError, ValueError, AttributeError):
        return None


def _get(c: httpx.Client, url: str, **params):
    for lan in range(3):                                         # 429 (vừa có lượt bắn dồn của bộ đo): chờ Retry-After rồi gọi lại
        r = c.get(url, params=params or None)
        if r.status_code != 429 or lan == 2:
            break
        try:
            time.sleep(min(30, float(r.headers.get("retry-after") or 2)))
        except ValueError:
            time.sleep(2)
    try:
        j = r.json()
    except ValueError:
        j = None
    return r.status_code, j


def _xep(v, dat, kha, lon_hon_tot=True) -> str:
    if v is None:
        return "chua_du"
    if lon_hon_tot:
        return "dat" if v >= dat else "kha" if v >= kha else "chua_dat"
    return "dat" if v <= dat else "kha" if v <= kha else "chua_dat"


def _gia_tri_ast(f: Path, ten: str):
    """Đọc 1 hằng (dict / list) trong file .py của bot mà không import (không chạy mã của bot)."""
    try:
        for n in ast.parse(f.read_text(encoding="utf-8")).body:
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == ten for t in n.targets):
                return ast.literal_eval(n.value)
    except (OSError, SyntaxError, ValueError):
        return None
    return None


def _tieu_de(n: dict) -> list[str]:
    tep, bien = n.get("tieu_de_tu") or [None, None]
    v = _gia_tri_ast(BOT / tep, bien) if tep else None
    ds = list(v) if isinstance(v, (dict, list)) else list(n.get("tieu_de") or [])
    if n.get("chon"):
        ds = [t for t in ds if re.search(n["chon"], t)]
    if n.get("bo"):
        ds = [t for t in ds if not re.search(n["bo"], t)]
    return ds


# ---------------------------------------------------------------- đo Data API
def _ky_dung_han(ky: str, tan_suat: str) -> bool | None:
    """Kỳ mới nhất của chỉ tiêu có đúng hạn không: tháng ≤ 2 tháng trước, quý ≤ 2 quý trước, năm ≤ 2 năm trước."""
    h = datetime.now(VN).date()
    m = re.fullmatch(r"(\d{4})-(\d{2})", ky or "")
    if m and tan_suat == "month":
        return (h.year * 12 + h.month) - (int(m[1]) * 12 + int(m[2])) <= 2
    m = re.fullmatch(r"(\d{4})-Q(\d)", ky or "")
    if m:
        return (h.year * 4 + (h.month - 1) // 3) - (int(m[1]) * 4 + int(m[2]) - 1) <= 2
    m = re.fullmatch(r"(\d{4})", ky or "")
    if m:
        return h.year - int(m[1]) <= 2
    return None


def _quy_phai_co() -> date:
    """Cuối quý gần nhất mà BCTC quý đã quá hạn công bố (45 ngày sau cuối quý)."""
    h = datetime.now(VN).date() - timedelta(days=45)
    return date(h.year, 3 * ((h.month - 1) // 3) + 1, 1) - timedelta(days=1)


def _dien(duong: str, the: dict) -> str | None:
    """Điền tham số đường: {ticker} = FPT, {code} = VNINDEX (chỉ đường chỉ số), {fund_id} = quỹ đầu tiên. Không điền được thì None."""
    p = duong.replace("{ticker}", "FPT")
    if "/indices/" in p:
        p = p.replace("{code}", "VNINDEX")
    if the.get("fund_id"):
        p = p.replace("{fund_id}", the["fund_id"])
    return None if "{" in p else p


def _hang_ngay(j) -> tuple[list, list[date]]:
    hang = _ds(j) or ((j.get("candles") or j.get("items") or []) if isinstance(j, dict) else [])
    ngay = sorted(d for x in hang[:5000] if isinstance(x, dict)
                  for k, v in x.items() if (k in ("t", "time") or "date" in k or k.endswith("_at")) and (d := _ngay(v)))
    return hang, ngay


def _do_duong(c: httpx.Client, duong: str, op: dict, the: dict) -> dict:
    """Gọi thử 1 đường khớp nhu cầu: có dữ liệu không, lịch sử từ bao giờ (gọi từ 2015), số mới nhất cách nay bao lâu."""
    q = {p.get("name") for p in op.get("parameters") or [] if p.get("in") == "query"}
    p = _dien(duong, the)
    if not p:
        return {"duong": duong, "do": False}
    ts = {}
    if "ticker" in q:
        ts["ticker"] = "FPT"
    if "limit" in q:
        ts["limit"] = 500
    moc = next((k for k in ("since", "from", "start", "start_date", "from_date", "date_from") if k in q), None)
    if moc:
        ts[moc] = "2015-01-01"
    try:
        st, j = _get(c, p.removeprefix("/v1"), **ts)
        if st == 400 and "limit" in ts:                         # giới hạn limit nhỏ hơn
            ts["limit"] = 100
            st, j = _get(c, p.removeprefix("/v1"), **ts)
        hang, ngay = _hang_ngay(j) if st == 200 else ([], [])
        if st == 200 and not hang and "ticker" in ts:          # mã mẫu không có dữ liệu (VD không có giao dịch nội bộ): gọi toàn thị trường
            ts.pop("ticker")
            st, j = _get(c, p.removeprefix("/v1"), **ts)
            hang, ngay = _hang_ngay(j) if st == 200 else ([], [])
        moi = ngay[-1] if ngay else None
        if moc and hang:                                         # trang đầu từ 2015 là số cũ nhất; gọi thêm 1 lần để lấy số mới nhất
            st2, j2 = _get(c, p.removeprefix("/v1"), **{**ts, moc: (datetime.now(VN).date() - timedelta(days=20)).isoformat()})
            ng2 = _hang_ngay(j2)[1] if st2 == 200 else []
            moi = max([moi, *ng2[-1:]]) if moi else (ng2[-1] if ng2 else None)
    except httpx.HTTPError as e:
        return {"duong": duong, "do": True, "status": 0, "loi": type(e).__name__}
    hom_nay = datetime.now(VN).date()
    out = {"duong": duong, "do": True, "status": st, "so_dong": len(hang)}
    if ngay:
        out.update(tu=ngay[0].isoformat(), den=moi.isoformat(), so_nam=round((hom_nay - ngay[0]).days / 365.25, 1),
                   cach_ngay=max(0, (hom_nay - moi).days))
    return out


def _trang_thai_duong(n: dict, do: list[dict]) -> tuple[str, str]:
    """Nhu cầu chung: có đường khớp mẫu -> theo kết quả gọi thử. Có `mau_chinh` thì đường chính phải có dữ liệu mới là "Có"."""
    tot = [d for d in do if d.get("status") == 200 and d.get("so_dong")]
    if tot and n.get("mau_chinh") and not any(re.search(n["mau_chinh"], d["duong"]) for d in tot):
        chinh = [d["duong"] for d in do if re.search(n["mau_chinh"], d["duong"])]
        return "mot_phan", (f"Data API có {', '.join(d['duong'] for d in tot)}; "
                            + (f"{chinh[0]} chưa ra dữ liệu" if chinh else "chưa có đường chính cho loại này"))
    if tot:
        nam = max((d.get("so_nam") or 0 for d in tot), default=0)
        if n.get("can_nam") and any(d.get("so_nam") is not None for d in tot) and nam < n["can_nam"]:
            return "mot_phan", f"Data API có {tot[0]['duong']} nhưng lịch sử mới {_vn(nam)} năm, bot cần {n['can_nam']} năm"
        return "co", f"Data API có {', '.join(d['duong'] for d in tot)}"
    if any(d.get("status") == 403 for d in do):
        return "mot_phan", f"Data API có {do[0]['duong']} nhưng gói hiện tại chưa được dùng (403)"
    if do:
        st = do[0].get("status")
        return "mot_phan", f"Data API có {do[0]['duong']} nhưng " + (
            "đang trả 0 dòng (gọi theo mã mẫu và toàn thị trường)" if st == 200 else
            f"gọi thử bị lỗi HTTP {st}" if st else "chưa gọi thử được (đường cần tham số riêng)")
    return "chua", ""


def _do_app(cat: dict) -> dict:
    """API của app wealbee.com (không cần khoá): app đã có những gì Data API chưa có."""
    out = {}
    with httpx.Client(timeout=25, headers={"User-Agent": UA}, follow_redirects=True) as c:
        for k, a in (cat.get("app_kiem") or {}).items():
            try:
                if a.get("khoang"):                                   # nến: thử khoảng dài nhất app cho
                    for rg in a["khoang"]:
                        r = c.get(a["url"].replace("{ma}", "FPT"), params={"range": rg})
                        j = r.json() if r.status_code == 200 else None
                        nen = [x for x in (j.get("candles") or []) if isinstance(x, dict)] if isinstance(j, dict) else []
                        ng = sorted(d for x in nen if (d := _ngay(x.get("t"))))
                        if ng:
                            out[k] = {"co": True, "so": len(nen), "so_nam": round((ng[-1] - ng[0]).days / 365.25, 1),
                                      "chu": f"{a['chu']}: {len(nen)} phiên từ {ng[0]:%d/%m/%Y} (tối đa {rg})"}
                            break
                    continue
                r = c.get(a["url"], params=a.get("tham_so") or None)
                j = r.json() if r.status_code == 200 else None
            except (httpx.HTTPError, ValueError):
                j = None
            n = len(j) if isinstance(j, list) else len(j.get("sessions") or j.get("data") or []) if isinstance(j, dict) else 0
            out[k] = {"co": bool(n), "so": n, "chu": f"{a['chu']} ({n} dòng)" if n else ""}
    return out


def _danh_gia(c: httpx.Client, paths: dict[str, dict], cat: dict) -> tuple[list[dict], list[str], dict]:
    """Đánh giá từng nhu cầu. Trả về (nhu_cau, đường chưa đối chiếu, số liệu thô để đối chiếu)."""
    get = {p: v["get"] for p, v in paths.items() if "get" in v}
    tho: dict = {}

    def lay(ten, url, **ts):
        try:
            st, j = _get(c, url, **ts)
        except httpx.HTTPError as e:
            tho[ten] = {"loi": type(e).__name__}
            return None
        tho[ten] = j if st == 200 else {"loi": f"HTTP {st}"}
        return j if st == 200 else None

    co = lambda mau: [p for p in get if re.search(mau, p)]   # noqa: E731
    app = _do_app(cat)
    funds = _ds(lay("funds", "/funds")) if co(r"^/v1/funds$") else []
    holdings = _ds(lay("holdings", "/holdings")) if co(r"^/v1/holdings$") else []
    prop = _ds(lay("proprietary", "/proprietary")) if co(r"^/v1/proprietary$") else []
    macro = _ds(lay("macro", "/macro/indicators")) if co(r"^/v1/macro/indicators$") else []
    bo = {x.get("path"): x for x in _ds(lay("market", "/market")) if isinstance(x, dict)} if co(r"^/v1/market$") else {}
    the = {"fund_id": funds[0].get("id") if funds else None}
    st_full = lay("bctc_full", "/companies/FPT/statements/latest", view="full") if co(r"/statements/latest$") else None
    ky_bctc: dict[str, list[str]] = {}
    if co(r"^/v1/statements$"):
        for m in MA_MAU:
            ky_bctc[m] = sorted({x.get("period") for x in _ds(lay(f"bctc_{m}", "/statements", ticker=m, limit=100)) if x.get("period")})
    out, da_ghep = [], set()
    for n in cat["nhu_cau"]:
        kieu = n.get("kieu") or "duong"
        duong = co(n["mau"]) if n.get("mau") else []
        sl, tt, ly_do, do = {}, "chua", "", []
        if kieu == "co_san":
            if duong:
                tt, ly_do = "co", f"Data API có {duong[0]}, bot đã dùng"
        elif kieu == "quy" and funds:
            tong = [f for f in funds if (f.get("portfolio") or {}).get("weight_pct_total") is not None]
            tuoi = [x for f in funds if (x := _cach_ngay((f.get("portfolio") or {}).get("as_of"))) is not None]
            sl = {"so_quy": len(funds), "so_dong": len(holdings),
                  "nap_cach_ngay": min((x for f in funds if (x := _cach_ngay((f.get("snapshot") or {}).get("loaded_at"))) is not None), default=None),
                  "tuoi_danh_muc": statistics.median(tuoi) if tuoi else None,
                  "pt_toan_bo": _pt(sum((f.get("portfolio") or {}).get("coverage") == "full" for f in funds), len(funds)),
                  "pt_hop_le": _pt(sum(0 < f["portfolio"]["weight_pct_total"] <= 100.5 for f in tong), len(tong)),
                  "pt_co_so_cp": _pt(sum(h.get("shares") is not None for h in holdings), len(holdings))}
            tt, ly_do = "co", f"/v1/funds có {len(funds)} quỹ, /v1/holdings có {len(holdings)} dòng nắm giữ"
        elif kieu == "quy_ky_truoc" and duong and funds:           # đường riêng "quỹ thay đổi so với kỳ trước"
            co_truoc, dong, hd = 0, 0, {}
            for f in funds:
                st, j = _get(c, _dien(duong[0], {"fund_id": f.get("id")}).removeprefix("/v1"))
                if st != 200 or not isinstance(j, dict):
                    continue
                if j.get("previous"):
                    co_truoc += 1
                for x in j.get("items") or j.get("changes") or []:
                    if isinstance(x, dict) and x.get("action"):
                        dong += 1
                        hd[x["action"]] = hd.get(x["action"], 0) + 1
            sl = {"so_quy": len(funds), "so_quy_co_ky_truoc": co_truoc, "pt_quy_co_ky_truoc": _pt(co_truoc, len(funds)),
                  "so_dong_mua_ban": dong, "hanh_dong": hd}
            tt = "co" if (sl["pt_quy_co_ky_truoc"] or 0) >= 50 and dong else "mot_phan" if co_truoc or dong else "chua"
            ly_do = (f"{duong[0]}: {co_truoc}/{len(funds)} quỹ có kỳ trước để so, {dong} dòng mua bán"
                     + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(hd.items())) + ")" if hd else ""))
        elif kieu == "quy_ky_truoc" and holdings:
            k = sum(h.get("previous") is not None or h.get("change") is not None for h in holdings)
            truoc = sum(bool((f.get("snapshot") or {}).get("previous_as_of")) for f in funds)
            sl = {"pt_co_ky_truoc": _pt(k, len(holdings)), "so_quy_co_ky_truoc": truoc, "so_quy": len(funds)}
            duong = co(r"^/v1/holdings$")
            if (sl["pt_co_ky_truoc"] or 0) >= 50:
                tt, ly_do = "co", f"{_vn(sl['pt_co_ky_truoc'])}% dòng nắm giữ có số kỳ trước"
            elif k:
                tt, ly_do = "mot_phan", (f"Mới {_vn(sl['pt_co_ky_truoc'])}% dòng nắm giữ có số kỳ trước"
                                         f" ({truoc}/{len(funds)} quỹ có snapshot.previous_as_of)")
            else:
                ly_do = "/v1/holdings đã có trường previous, change nhưng đang trống; chưa quỹ nào có snapshot.previous_as_of"
        elif kieu == "tu_doanh" and prop:
            pk = _quy_phai_co()
            moi = max((k for p in prop if (k := _ngay((p.get("periods") or {}).get("current")))), default=None)
            khop = lambda p: abs(sum(((g.get("current") or {}).get("value") or 0) for g in p.get("portfolio") or [])   # noqa: E731
                                 - ((p.get("total") or {}).get("current") or 0)) <= max(1e9, 1e-3 * abs((p.get("total") or {}).get("current") or 0))
            sl = {"so_ctck": len(prop), "ky_moi": moi.isoformat() if moi else None,
                  "quy_tre": None if moi is None else max(0, ((pk.year * 12 + pk.month) - (moi.year * 12 + moi.month)) // 3),
                  "pt_co_ma": _pt(sum(((p.get("disclosure") or {}).get("tickers_current") or 0) > 0 for p in prop), len(prop)),
                  "pt_cong_khop": _pt(sum(map(khop, prop)), len(prop))}
            tt = "co" if (sl["pt_co_ma"] or 0) >= 50 else "mot_phan"
            ly_do = f"/v1/proprietary có {len(prop)} công ty" + (f", kỳ {moi:%d/%m/%Y}" if moi else "")
            if tt == "mot_phan":
                ly_do += f"; mới {_vn(sl['pt_co_ma'])}% công ty có danh mục theo mã"
        elif kieu == "chi_tieu":
            can = _tieu_de(n)
            cua = [x for x in macro if (x.get("source_title") or x.get("name")) in can]
            co_td = {x.get("source_title") or x.get("name") for x in cua}
            dv = n.get("don_vi_dem") or "chỉ tiêu"
            sl = {"pt_phu": _pt(len(cua), len(can)), "so_can": len(can), "so_co": len(cua), "thieu": [t for t in can if t not in co_td]}
            if cua:
                sl.update(ky_lich_su=statistics.median([x.get("observations_count") or 0 for x in cua]),
                          pt_moi=_pt(sum(bool(_ky_dung_han((x.get("latest") or {}).get("period"), x.get("frequency"))) for x in cua), len(cua)),
                          cap_nhat_cach_ngay=min((v for x in cua if (v := _cach_ngay(x.get("updated_at"))) is not None), default=None))
                duong = sorted(set(duong) | set(co(r"^/v1/macro")))
                du = sl["pt_phu"] >= 70 and sl["ky_lich_su"] >= (n.get("can_ky") or 0)
                tt = "co" if du else "mot_phan"
                ly_do = f"/v1/macro có {len(cua)}/{len(can)} {dv} bot cần" + (
                    f"; mỗi {dv} mới {_vn(sl['ky_lich_su'])} kỳ lịch sử, bot cần {n['can_ky']}" if sl["ky_lich_su"] < (n.get("can_ky") or 0) else "")
            elif duong:
                do = [_do_duong(c, p, get[p], the) for p in duong[:3]]
                tt, ly_do = _trang_thai_duong(n, do)
                tot = [d for d in do if d.get("status") == 200 and d.get("so_dong")]
                if tot:
                    sl.update(so_dong=max(d["so_dong"] for d in tot))
            else:
                ly_do = f"/v1/macro chưa có {len(can)} {dv} này"
        elif kieu == "bctc_lich_su":
            ky = sorted({k for ds in ky_bctc.values() for k in ds})
            if ky:
                sl = {"so_quy": max(len(v) for v in ky_bctc.values()), "ky_som_nhat": ky[0], "ky_moi_nhat": ky[-1]}
                tt = "co" if sl["so_quy"] >= (n.get("can_quy") or 12) else "mot_phan"
                duong = co(r"^/v1/statements$")
                ly_do = f"Data API có BCTC từ {ky[0]} đến {ky[-1]} ({sl['so_quy']} quý), bot cần ít nhất {n.get('can_quy') or 12} quý"
        elif kieu == "kqkd_chi_tiet":
            kqkd = (st_full.get("income_statement") or {}) if isinstance(st_full, dict) else {}
            if kqkd:
                co_nhom = [t for t, m in NHOM_KQKD.items() if re.search(m, " ".join(kqkd))]
                sl = {"so_nhom": len(co_nhom), "nhom_co": co_nhom, "dong_hien_co": sorted(kqkd)}
                tt = "co" if len(co_nhom) >= 4 else "mot_phan" if co_nhom else "chua"
                ly_do = (f"income_statement có {len(co_nhom)}/6 nhóm dòng chi tiết" if co_nhom
                         else "income_statement mới có " + ", ".join(sorted(kqkd)))
        elif kieu == "duong":
            do = [_do_duong(c, p, get[p], the) for p in duong[:4]]
            tt, ly_do = _trang_thai_duong(n, do)
            tot = [d for d in do if d.get("status") == 200 and d.get("so_dong")]
            if tot:
                sl = {"so_dong": max(d["so_dong"] for d in tot),
                      "so_nam": max((d["so_nam"] for d in tot if d.get("so_nam") is not None), default=None),
                      "cach_ngay": min((d["cach_ngay"] for d in tot if d.get("cach_ngay") is not None), default=None)}
        da_ghep |= set(duong)
        a = app.get(n.get("app") or "") or {}
        if tt == "chua" and (a.get("co") or n.get("app_tinh")):
            tt, ly_do = "app", a.get("chu") or n["app_tinh"]
        elif tt == "chua" and not ly_do:
            ly_do = "Data API chưa có đường nào cho dữ liệu này"
        out.append({"ma": n["ma"], "kieu": kieu, "nhom": n.get("nhom", ""), "ten": n["ten"], "uu_tien": n.get("uu_tien", "trung_binh"),
                    "bot_dung": n.get("bot_dung", ""), "nguon": n.get("nguon", ""), "module": n.get("module", ""),
                    "de_xuat": n.get("de_xuat", ""), "can_nam": n.get("can_nam"), "tuoi": n.get("tuoi"), "trang_thai": tt, "ly_do": ly_do,
                    "duong": duong, "do": do, "so_lieu": sl, "app": a.get("chu") or n.get("app_tinh") or "",
                    "bo_du_lieu": [{"id": b.get("id"), "cap_nhat": b.get("updated"), "tu": b.get("history_from"), "nguon": b.get("source")}
                                   for p in duong if (b := bo.get(p))]})
    chua_ghep = sorted(p for p in get if p not in da_ghep and not any(re.search(m, p) for m in DUONG_BIET))
    tho["app"] = app
    tho["duong_gia"] = next((p for p in get if re.search(r"/prices?/\{ticker\}$", p)), None)
    tho["duong_chi_so"] = next((p for p in get if re.search(r"/indices/\{code\}/history$", p)), None)
    return out, chua_ghep, tho


# ---------------------------------------------------------------- đối chiếu với số bot đang dùng (máy có bot)
def _ky_bot(s: str) -> str:
    """'Tháng 11/2026' -> '2026-11', 'Quý 3/2026' -> '2026-Q3', 'Năm 2023' -> '2023'."""
    m = re.fullmatch(r"Tháng (\d{1,2})/(\d{4})", s or "")
    if m:
        return f"{m[2]}-{int(m[1]):02d}"
    m = re.fullmatch(r"Quý (\d)/(\d{4})", s or "")
    if m:
        return f"{m[2]}-Q{m[1]}"
    m = re.fullmatch(r"Năm (\d{4})", s or "")
    return m[1] if m else ""


def _dc_chi_tieu(cfg: dict, macro: list[dict], can: list[str]) -> dict | None:
    """Chỉ tiêu /v1/macro so với ảnh chụp bot lưu: {ngày: {chi_so: {khoá: [kỳ, giá trị]}}}, khoá lấy từ hằng của bot."""
    bang = _gia_tri_ast(BOT / cfg["tep"], cfg["bien"]) or {}
    try:
        ls = json.loads((BOT / cfg["anh_chup"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not bang or not ls:
        return None
    ngay = sorted(ls)[-1]
    bot = ls[ngay].get("chi_so") or {}
    n = khop = khac_ky = 0
    lech = []
    for x in macro:
        t = x.get("source_title")
        if t not in can or t not in bang or bang[t][0] not in bot:
            continue
        ky_b, gt_b = bot[bang[t][0]]
        ky_a, gt_a = (x.get("latest") or {}).get("period"), (x.get("latest") or {}).get("value")
        if _ky_bot(ky_b) != ky_a:
            khac_ky += 1
            continue
        if gt_a is None or gt_b is None:
            continue
        n += 1
        if abs(gt_a - gt_b) <= max(0.01, 1e-3 * abs(gt_b)):
            khop += 1
        else:
            lech.append({"ten": t, "ky": ky_a, "api": round(gt_a, 3), "bot": round(gt_b, 3)})
    if not (n or khac_ky):
        return None
    return {"nguon_bot": f"{cfg.get('mo_ta', 'số bot lưu')} ngày {ngay}", "n": n, "khop": khop, "khac_ky": khac_ky,
            "pt_khop": _pt(khop, n), "lech": lech[:8]}


def _dc_tu_doanh(cfg: dict, prop: list[dict]) -> dict | None:
    fs = sorted(glob.glob(str(BOT / cfg["tep"])))
    if not fs or not prop:
        return None
    try:
        d = json.loads(Path(fs[-1]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    cuoi = _ngay(d.get("ky_cuoi"))
    hang = (d.get("tong_hop") or {}).get("hang") or []
    if not cuoi or not hang:
        return None
    cot = f"Tổng T{cuoi.month}"
    bot = {h.get("Mã CTCK"): h.get(cot) for h in hang if h.get("Mã CTCK")}
    n = khop = khac_ky = 0
    lech = []
    for p in prop:
        ma = p.get("ticker") or p.get("id")
        if ma not in bot or bot[ma] is None:
            continue
        if _ngay((p.get("periods") or {}).get("current")) != cuoi:
            khac_ky += 1
            continue
        a = ((p.get("total") or {}).get("current") or 0) / 1e9
        n += 1
        if abs(a - bot[ma]) <= max(0.5, 1e-3 * abs(bot[ma])):
            khop += 1
        else:
            lech.append({"ten": ma, "ky": cuoi.isoformat(), "api": round(a, 1), "bot": round(bot[ma], 1)})
    return {"nguon_bot": f"{cfg.get('mo_ta', Path(fs[-1]).name)} (tỷ đồng, kỳ {cuoi:%d/%m/%Y})", "n": n, "khop": khop, "khac_ky": khac_ky,
            "pt_khop": _pt(khop, n), "lech": lech[:8], "ctck_bot_thieu_api": sorted(set(bot) - {p.get("ticker") or p.get("id") for p in prop})}


def _dc_quy(cfg: dict, funds: list[dict], holdings: list[dict]) -> dict | None:
    try:
        with urllib.request.urlopen(BOT_HTTP + cfg["url"], timeout=120) as r:
            d = json.loads(r.read())
    except Exception:  # noqa: BLE001 - bot không chạy
        return None
    ma_quy = {f.get("id"): str(f.get("code") or "").upper() for f in funds}
    api: dict[tuple, tuple] = {}
    for h in holdings:
        q = ma_quy.get((h.get("holder") or {}).get("id"))
        if q and h.get("weight_pct") is not None:
            api[(q, h.get("ticker"))] = (h["weight_pct"], _ngay(h.get("as_of")))
    quy_bot = {str(q.get("ma") or "").upper(): q for q in d.get("quy") or [] if q.get("ma")}
    n = khop = khac_ky = 0
    lech = []
    for qm, q in quy_bot.items():
        ky = _ngay(q.get("ky"))
        for dg in q.get("dong") or []:
            k = (qm, dg.get("ma"))
            if k not in api or dg.get("tt") is None:
                continue
            w, ky_a = api[k]
            if ky and ky_a and ky != ky_a:
                khac_ky += 1
                continue
            n += 1
            if abs(w - dg["tt"]) <= 0.1:
                khop += 1
            elif len(lech) < 8:
                lech.append({"ten": f"{q['ma']} · {dg['ma']}", "ky": (ky_a or ky).isoformat() if (ky_a or ky) else "",
                             "api": round(w, 2), "bot": round(dg["tt"], 2)})
    return {"nguon_bot": f"{cfg.get('mo_ta', 'số bot dùng')} ({len(quy_bot)} quỹ)", "n": n, "khop": khop, "khac_ky": khac_ky,
            "pt_khop": _pt(khop, n), "lech": lech,
            "quy_bot_thieu_api": sorted(q["ma"] for k, q in quy_bot.items() if k not in set(ma_quy.values()))}


def _dc_gia(cfg: dict, cat: dict, c: httpx.Client, tho: dict) -> dict | None:
    """Giá, chỉ số bot đệm so với Data API (/market/prices, /market/indices/…/history); API chưa có giá thì so với nến của app
    (chỉ tham khảo, không dùng chấm Data API)."""
    thu = [f for f in sorted((BOT / cfg["thu_muc"]).glob("*.json")) if re.fullmatch(r"_?[A-Z0-9]{3,8}", f.stem)]
    ma = [f for f in thu if not f.stem.startswith("_")][:5] + [f for f in thu if f.stem.startswith("_")][:1]
    app_url = ((cat.get("app_kiem") or {}).get("nen") or {}).get("url")
    dung_api = bool(tho.get("duong_gia"))
    if not ma or not (dung_api or app_url):
        return None
    tu = (datetime.now(VN).date() - timedelta(days=400)).isoformat()
    n = khop = 0
    lech, da = [], []
    with httpx.Client(timeout=25, headers={"User-Agent": UA}) as ca:
        for f in ma:
            chi_so = f.stem.startswith("_")
            try:
                rows = json.loads(f.read_text(encoding="utf-8")).get("rows") or []
                bot = {r["ngay"]: r["c"] * (1 if chi_so or not cfg.get("nhan_nghin") else 1000) for r in rows if r.get("c")}
                if dung_api and chi_so and tho.get("duong_chi_so"):
                    p = tho["duong_chi_so"].replace("{code}", f.stem[1:]).removeprefix("/v1")
                elif dung_api and not chi_so:
                    p = tho["duong_gia"].replace("{ticker}", f.stem).removeprefix("/v1")
                else:
                    p = None
                if p:
                    st, j = _get(c, p, since=tu, limit=500)
                    api = {str(x.get("date"))[:10]: x.get("close") for x in _ds(j)} if st == 200 else {}
                elif not chi_so and app_url and not dung_api:
                    j = ca.get(app_url.replace("{ma}", f.stem), params={"range": "1Y"}).json()
                    api = {d.isoformat(): x.get("c") for x in (j or {}).get("candles") or [] if (d := _ngay(x.get("t")))}
                else:
                    continue
            except Exception:  # noqa: BLE001
                continue
            da.append(f.stem.lstrip("_"))
            for d, gia in api.items():
                if d not in bot or not gia:
                    continue
                b = bot[d]
                n += 1
                if abs(gia - b) <= 0.005 * b:
                    khop += 1
                elif len(lech) < 8:
                    lech.append({"ten": f.stem.lstrip("_"), "ky": d, "api": gia, "bot": round(b, 2)})
    if not n:
        return None
    mo = cfg.get("mo_ta_api") if dung_api else cfg.get("mo_ta")
    return {"doi_tuong": "api" if dung_api else "app", "nguon_bot": f"{mo or 'giá bot đệm'} ({', '.join(da)})",
            "n": n, "khop": khop, "pt_khop": _pt(khop, n), "lech": lech}


def _canh_bao_bot(cat: dict) -> list[str]:
    """Mã bot có gọi nguồn ngoài nào chưa nằm trong danh mục không (để thêm nhu cầu mới)."""
    host = set()
    for f in list(BOT.glob("*.py")) + list(BOT.glob("ctck/*.py")) + list(BOT.glob("quy_bctc/*.py")):
        try:
            host |= set(re.findall(r"https?://([a-zA-Z0-9.-]+)", f.read_text(encoding="utf-8")))
        except OSError:
            continue
    la = sorted(h for h in host - set(cat.get("host_biet") or []) if "." in h)
    return ["Bot có nguồn ngoài chưa nằm trong danh mục đối chiếu (nguon_ngoai.json): " + ", ".join(la[:10])] if la else []


def doi_chieu(cat: dict, tho: dict, c: httpx.Client) -> dict:
    cfg = cat.get("doi_chieu") or {}
    out = {"luc": _bay_gio().isoformat(timespec="seconds"), "muc": {}}
    for n0 in cat["nhu_cau"]:
        loai = n0.get("doi_chieu")
        if not loai or loai not in cfg:
            continue
        try:
            if loai == "chi_tieu":
                r = _dc_chi_tieu(cfg[loai], _ds(tho.get("macro")), _tieu_de(n0))
            elif loai == "tu_doanh":
                r = _dc_tu_doanh(cfg[loai], _ds(tho.get("proprietary")))
            elif loai == "quy":
                r = _dc_quy(cfg[loai], _ds(tho.get("funds")), _ds(tho.get("holdings")))
            elif loai == "gia":
                r = _dc_gia(cfg[loai], cat, c, tho)
            else:
                r = None
        except Exception as e:  # noqa: BLE001 - 1 phần lỗi không chặn phần khác
            r = {"loi": f"{type(e).__name__}: {str(e)[:120]}"}
        if r:
            out["muc"][n0["ma"]] = r
    out["canh_bao"] = _canh_bao_bot(cat)
    return out


# ---------------------------------------------------------------- API có đường mới: bot dùng ngay + báo
DEM_MCP = Path(os.environ.get("WEALBEE_MCP_CACHE") or Path.home() / ".cache" / "wealbee-mcp") / "danh_muc.json"


def _bao_api_moi(them: list[str]) -> None:
    """Xoá đệm danh mục của Wealbee MCP (wb_mcp đệm 1 giờ) để lượt hỏi kế tiếp của bot đọc danh mục mới: tool
    wealbee_market_data / wealbee_api_get của bot tự có bộ dữ liệu mới. Trên Mac thì hiện thông báo góc màn hình."""
    try:
        DEM_MCP.unlink(missing_ok=True)
    except OSError:
        pass
    if sys.platform == "darwin":
        chu = (f"Wealbee API thêm {len(them)} đường: " + ", ".join(d.split(" ", 1)[-1] for d in them[:4])
               + ". Bot đã dùng được qua wealbee_market_data / wealbee_api_get.").replace('"', "'")
        try:
            subprocess.run(["osascript", "-e", f'display notification "{chu[:230]}" with title "Wealbee API có dữ liệu mới"'],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


# ---------------------------------------------------------------- chạy 1 lượt
def chay(nguon: str, ep: bool = False) -> dict:
    """Gọi trong mỗi lượt quét. Đo đầy đủ khi API hoặc danh mục đổi, hoặc lần đo trước đã quá DO_LAI_GIO giờ."""
    cat = danh_muc()
    if not cat:
        return {"bo_qua": "máy này không có danh mục nhu cầu của bot (VOICE_BOT_DIR/nguon_ngoai.json)"}
    khoa = os.environ.get("WEALBEE_KEY_DN", "").strip()
    if not khoa:
        return {"bo_qua": "thiếu WEALBEE_KEY_DN"}
    cu = doc(nguon)
    bam_dm = hashlib.sha256(json.dumps(cat, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    with httpx.Client(base_url=BASE, timeout=40, headers={"Authorization": f"Bearer {khoa}", "User-Agent": UA}) as c:
        st, oa = _get(c, "/openapi.json")
        st_me, me = _get(c, "/me")
        if st != 200 or not isinstance(oa, dict) or "paths" not in oa:
            return {"bo_qua": f"không đọc được openapi.json (HTTP {st})"}
        paths = oa["paths"]
        sp = sorted(((me or {}).get("entitlements") or {}).get("products") or []) if st_me == 200 else (cu or {}).get("san_pham", [])
        mo_ta = {p: {m: sorted(str(x.get("name")) for x in (o.get("parameters") or [])) for m, o in v.items()} for p, v in paths.items()}
        bam = hashlib.sha256(json.dumps([mo_ta, sp], sort_keys=True).encode()).hexdigest()[:16]
        if (cu and not ep and cu.get("api", {}).get("bam") == bam and cu.get("bam_danh_muc") == bam_dm
                and _bay_gio() - (_tg(cu.get("luc")) or datetime.min.replace(tzinfo=timezone.utc)) < timedelta(hours=DO_LAI_GIO)):
            return {"bo_qua": "API và danh mục không đổi, lần đo trước còn mới", "bam": bam}
        nhu_cau, chua_ghep, tho = _danh_gia(c, paths, cat)
        dc = doi_chieu(cat, tho, c)
    duong = sorted(f"{m.upper()} {p}" for p, v in paths.items() for m in v)
    kq = {"luc": _bay_gio().isoformat(timespec="seconds"), "nguon": nguon, "san_pham": sp, "bam_danh_muc": bam_dm,
          "data_updated_at": (me or {}).get("data_updated_at"), "ghi_chu_ban_quyen": cat.get("ghi_chu_ban_quyen", ""),
          "api": {"bam": bam, "phien_ban": (oa.get("info") or {}).get("version"), "so_duong": len(duong), "duong": duong},
          "nhu_cau": nhu_cau, "duong_chua_doi_chieu": chua_ghep, "doi_chieu": dc}
    f = _file(nguon)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(ma_hoa.goi(kq), separators=(",", ":")), encoding="utf-8")
    them = sorted(set(duong) - set(((cu or {}).get("api") or {}).get("duong") or duong))
    if them:
        _bao_api_moi(them)
    return {"do": True, "bam": bam, "duong_moi": them, "trang_thai": {n["ma"]: n["trang_thai"] for n in nhu_cau},
            "doi_chieu": sorted(kq["doi_chieu"]["muc"]), "duong_chua_doi_chieu": chua_ghep}


# ---------------------------------------------------------------- trộn cho báo cáo
def cham(n: dict, dc: dict | None) -> dict | None:
    """Chấm chất lượng 1 nhu cầu đã có trên API: mỗi tiêu chí Đạt 100, Khá 60, Chưa đạt 15 (như bảng 11 tiêu chí)."""
    if n["trang_thai"] not in ("co", "mot_phan") or n.get("kieu") == "co_san":
        return None
    sl = dict(n.get("so_lieu") or {})
    tc = list(TIEU_CHI.get(n.get("kieu"), []))
    if n.get("kieu") == "chi_tieu" and not sl.get("so_co"):
        tc = []
    if n.get("kieu") == "duong" and n.get("can_nam") and sl.get("so_nam") is not None:
        tc.append(("so_nam", "Số năm lịch sử (tính tới hôm nay)", 2 * n["can_nam"], n["can_nam"], True, "năm"))
    if n.get("kieu") == "duong" and n.get("tuoi") and sl.get("cach_ngay") is not None:
        tc.append(("cach_ngay", "Số mới nhất cách hôm nay", n["tuoi"][0], n["tuoi"][1], False, "ngày"))
    if dc and dc.get("doi_tuong") != "app" and dc.get("pt_khop") is not None and dc.get("n", 0) >= 5:
        sl["pt_khop"] = dc["pt_khop"]
        tc.append(TC_KHOP)
    if not tc:
        return None
    ds = [{"ma": k, "ten": ten, "gia_tri": sl.get(k), "don_vi": dv, "xep": _xep(sl.get(k), dat, kha, lon),
           "nguong": (f"Đạt ≥ {dat:g} · Khá ≥ {kha:g}" if lon else f"Đạt ≤ {dat:g} · Khá ≤ {kha:g}") + f" {dv}"}
          for k, ten, dat, kha, lon, dv in tc]
    co = [t for t in ds if t["xep"] != "chua_du"]
    if not co:
        return {"diem": None, "xep": "chua_du", "tieu_chi": ds}
    diem = round(sum({"dat": 100, "kha": 60, "chua_dat": 15}[t["xep"]] for t in co) / len(co), 1)
    return {"diem": diem, "xep": "dat" if diem >= 85 else "kha" if diem >= 65 else "chua_dat", "tieu_chi": ds}


def gop() -> dict | None:
    """Bản cho báo cáo: lần đo mới nhất trong các nguồn đo; đối chiếu số lấy bản mới nhất có đối chiếu."""
    ds = [x for x in (doc("may-vn"), doc("github")) if x and x.get("nhu_cau")]
    if not ds:
        return None
    moi = max(ds, key=lambda x: x["luc"])
    dc = (max((x for x in ds if x.get("doi_chieu")), key=lambda x: x["doi_chieu"]["luc"], default=None) or {}).get("doi_chieu")
    dc_moi = bool(dc) and _bay_gio() - (_tg(dc["luc"]) or _bay_gio()) <= timedelta(hours=DOI_CHIEU_CU_GIO)
    nhu_cau = []
    for n in moi["nhu_cau"]:
        n = dict(n)
        d = ((dc or {}).get("muc") or {}).get(n["ma"])
        n["doi_chieu"] = d
        n["chat_luong"] = cham(n, d if dc_moi else None)
        nhu_cau.append(n)
    tong_ts = sum(TRONG_SO.get(n["uu_tien"], 2) for n in nhu_cau)
    diem_cl = [n["chat_luong"]["diem"] for n in nhu_cau if n.get("chat_luong") and n["chat_luong"]["diem"] is not None]
    tb = statistics.fmean(diem_cl) if diem_cl else None
    return {"luc": moi["luc"], "nguon": moi["nguon"], "san_pham": moi.get("san_pham"), "data_updated_at": moi.get("data_updated_at"),
            "ghi_chu_ban_quyen": moi.get("ghi_chu_ban_quyen", ""), "api": moi["api"],
            "duong_chua_doi_chieu": moi.get("duong_chua_doi_chieu") or [], "nhu_cau": nhu_cau,
            "tong": {"dap_ung": round(100 * sum(TRONG_SO.get(n["uu_tien"], 2) * DIEM_TT[n["trang_thai"]] for n in nhu_cau) / tong_ts, 1)
                     if tong_ts else None,
                     "dem": {k: sum(n["trang_thai"] == k for n in nhu_cau) for k in DIEM_TT}, "so": len(nhu_cau),
                     "chat_luong": None if tb is None else round(tb, 1),
                     "xep_chat_luong": None if tb is None else "dat" if tb >= 85 else "kha" if tb >= 65 else "chua_dat",
                     "cao_chua_co": [n["ten"] for n in nhu_cau if n["uu_tien"] == "cao" and n["trang_thai"] in ("chua", "app")]},
            "doi_chieu": None if not dc else {"luc": dc["luc"], "con_moi": dc_moi, "canh_bao": dc.get("canh_bao") or [],
                                              "muc": dc.get("muc") or {}}}


def chup(nb: dict | None) -> dict | None:
    """Ảnh chụp để Nhật ký thay đổi so lần sau (thay_doi.py)."""
    if not nb:
        return None
    return {"duong": nb["api"]["duong"], "san_pham": nb.get("san_pham") or [],
            "nhu_cau": {n["ma"]: [n["ten"], n["trang_thai"], (n.get("chat_luong") or {}).get("xep")] for n in nb["nhu_cau"]}}


if __name__ == "__main__":                                       # python -m wb_api.nguon_bot [nguon] : đo ngay, in tóm tắt
    from .chay import nap_env
    nap_env()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(chay(sys.argv[1] if len(sys.argv) > 1 else "may-vn", ep=True), ensure_ascii=False, indent=1))
    g = gop()
    if g:
        print(json.dumps(g["tong"], ensure_ascii=False))
        for n in g["nhu_cau"]:
            cl = n.get("chat_luong") or {}
            print(f"  {TEN_TT[n['trang_thai']]:<22} {n['ten'][:55]:<55} CL {cl.get('diem')} | {n['ly_do'][:90]}")
