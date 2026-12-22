import re
import unicodedata
from datetime import date
from sqlite3 import Connection
from statistics import mean, median
from uuid import uuid4

from ..db import find_kit, now, transaction
from ..schemas import Listing
from .fx_service import rate_for
from .settings_service import read_settings

GRADES = re.compile(
    r"(?<![a-z])(metal\s*build|robot魂|gffmc|mgsd|mgex|pgu|rg|mg|pg|hg|sd|fm|eg|bb|mb)(?![a-z])"
)
WTB_PATTERN = re.compile(
    r"(?:"
    r"求购|求收|诚心收|诚收|高价收|低价收|(?<!确认)收货|回收|长期收|急收|想收|寻购|"
    r"蹲一个|蹲一台|蹲盒|蹲全新|只换不卖|只换不出|换物|置换|互换|"
    r"仅展示|纯展示|非卖品|不卖|不出售|不出卖|(?:自留|展示|仅看|收藏)不出|自留展示|晒图|鉴赏|挂着玩|拼团|拼车|代拍|意向金|"
    r"收(?:一个|一台|一盒|一只|一套|个|台|盒|只|套|全新|未拼)|"
    r"(?:^|[\s【\[（(《/·,，!！])收(?![藏纳])|"
    r"\d+(?:\.\d+)?\s*(?:元|左右|以内|以下|上下)?\s*收(?![藏纳])"
    r")"
)
NEW_CONDITION_PATTERN = re.compile(r"全新|未拼|未拆|未组|新品|新盒|未开封")
REGULAR_LIMITED_TOKENS = (
    "基地限定",
    "高达基地",
    "gundam base",
    "pb限定",
    "网限",
    "魂限",
    "一番赏",
    "彩色透明",
    "彩透",
    "机械透明",
    "透明版",
    "钛合金",
    "电镀",
    "环保黑",
    "循环色",
    "中国配色",
)
PLATFORMS = ("xianyu", "pdd")


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def suan(price: float, msrp: int) -> float:
    return round(price / msrp * 100, 2)


def buy_signal(value: float | None, kit: dict, settings: dict, fx: float) -> str:
    if value is None:
        return "NO_DATA"
    default = settings["global_target_suan"] if settings["buy_threshold_mode"] == "custom" else fx
    target = kit.get("target_suan") or default
    if value <= target:
        return "BUY_NOW"
    return "WATCH" if value <= target + 0.5 else "HIGH"


def match_key(text: str) -> str:
    return re.sub(r"[\s·・_‐‑–—/\-\[\]【】()]+", "", normalize(text))


def title_error(kit: dict, title: str, text: str) -> str:
    grades = GRADES.findall(normalize(title))
    if grades and kit["grade"].lower() not in [
        {"mgex": "mg", "pgu": "pg"}.get(g, g) for g in grades
    ]:
        return f"比例/系列不符: {grades[0]}"
    compact = match_key(text)
    for token in kit["exclude_tokens"]:
        if token in ("mgex", "pgu"):
            matched = token in grades
        else:
            matched = match_key(token) and match_key(token) in compact
        if matched:
            return f"命中排除词: {token}"
    groups = kit["match_tokens"]
    if groups and isinstance(groups[0], str):
        groups = [groups]
    for group in groups:
        aliases = {"00七剑G": ("00七剑", "007剑"), "00大剑装": ("00xn", "xn00"),
                   "惊异红战士": ("红战士",), "量子型00": ("00量子", "量子00")}
        tokens = [v for t in group for v in (t, *aliases.get(t, ()))]
        if not any(match_key(t) and match_key(t) in compact for t in tokens):
            return "标题未匹配目标模型"
    return ""


def reject(row: dict, kit: dict, settings: dict) -> str:
    price = row["price_cny"]
    if price <= 0:
        return "价格无效"
    text = normalize(row["title"] + " " + row["condition_tag"])
    wtb = WTB_PATTERN.search(text)
    if wtb:
        return f"疑似求购/收货/展示贴(非出售): {wtb.group(0).strip()}"
    for word in settings["blacklist_keywords"]:
        if word and normalize(word) in text:
            return f"命中黑名单: {word}"
    if (
        row.get("platform") == "xianyu"
        and row.get("source_method") in ("edge_playwright", "extension", "third_party_api")
        and not NEW_CONDITION_PATTERN.search(text)
    ):
        return "闲鱼未标明全新/未拼/未拆(疑似二手/配件/占位)"
    # Reserve a batch prefix to preserve explicit manual verification on replay.
    if not (
        row["source_method"] in ("manual", "paste", "import")
        and row["batch_id"].startswith("verified:")
    ):
        if kit.get("edition_type") == "regular":
            compact = "".join(text.split())
            kit_name = "".join(
                normalize(kit.get("name_zh", "") + " " + kit.get("name_en", "")).split()
            )
            for marker in REGULAR_LIMITED_TOKENS:
                key = "".join(normalize(marker).split())
                if key in compact and key not in kit_name:
                    return f"非通贩限定/特殊版本: {marker}"
        reason = title_error(kit, row["title"], text)
        if reason:
            return reason
    low, high = (2.5, 12.0) if kit["edition_type"] == "regular" else (2.5, 25.0)
    low = kit["min_valid_suan"] or low
    high = kit["max_valid_suan"] or high
    value = price / kit["msrp_jpy"] * 100
    if value < low:
        return f"低于合理算力下限 ({low}算，疑似定金/非万代/配件)"
    if value > high:
        return f"高于合理算力上限 (>{high}算，疑似占位/溢价异常)"
    return ""


def clean(rows: list[dict], kit: dict, settings: dict) -> list[dict]:
    seen = set()
    valid = []
    for row in rows:
        reason = reject(row, kit, settings)
        key = normalize(row["title"])[:40], round(row["price_cny"], 2), row["seller_name"]
        if not reason and key in seen:
            reason = "同日重复商品去重"
        row.update(
            status="filtered" if reason else "valid",
            filter_reason=reason or "有效报价",
            in_low_cluster=0,
        )
        if not reason:
            seen.add(key)
            valid.append(row)
    valid.sort(key=lambda r: r["price_cny"])
    ratio = settings["bait_ratio"]
    if (
        settings["bait_guard_enabled"]
        and len(valid) >= 3
        and valid[0]["price_cny"] < ratio * valid[1]["price_cny"]
    ):
        valid.pop(0).update(
            status="suspicious_low",
            filter_reason=f"疑似单条引流低价(较次低价低超过{(1 - ratio) * 100:g}%)",
        )
    return valid


def low_cluster(prices: list[float], settings: dict) -> list[float]:
    """Select the bottom cluster from ascending valid prices."""
    if not prices:
        return []
    cutoff = prices[0] * (1 + settings["low_cluster_band_pct"] / 100)
    return [p for p in prices[: settings["low_cluster_max_k"]] if p <= cutoff]


def _percentile(sorted_vals: list[float], p: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def mainstream_price(prices: list[float]) -> float | None:
    """Compute a robust mainstream price using IQR filtering and trimmed mean."""
    if not prices:
        return None
    n = len(prices)
    if n <= 2:
        return round(mean(prices), 2)
    if n <= 4:
        return round(median(prices), 2)
    q1 = _percentile(prices, 0.25)
    q3 = _percentile(prices, 0.75)
    iqr = q3 - q1
    if iqr > 0:
        filtered = [p for p in prices if q1 - 1.5 * iqr <= p <= q3 + 1.5 * iqr]
        if not filtered:
            filtered = prices
    else:
        filtered = prices
    k = max(1, int(len(filtered) * 0.15))
    if len(filtered) - 2 * k >= 1:
        return round(mean(filtered[k:-k]), 2)
    return round(median(filtered), 2)


def snapshot(
    db: Connection,
    kit: dict,
    day: str,
    platform: str,
    valid: list[dict],
    total: int,
    settings: dict,
    fx: float,
) -> dict:
    prices = [r["price_cny"] for r in valid]
    metrics = {
        "kit_id": kit["id"],
        "snapshot_date": day,
        "platform": platform,
        "valid_count": len(valid),
        "filtered_count": total - len(valid),
        "fx_suan": fx,
        "min_price_cny": None,
        "low_cluster_avg_cny": None,
        "mainstream_price_cny": None,
        "top3_avg_cny": None,
        "median_price_cny": None,
        "min_suan": None,
        "low_cluster_suan": None,
        "mainstream_suan": None,
    }
    if prices:
        cluster = low_cluster(prices, settings)
        if platform != "all":
            for row in valid[: len(cluster)]:
                row["in_low_cluster"] = 1
        avg = round(mean(cluster), 2)
        ms = mainstream_price(prices)
        metrics.update(
            min_price_cny=prices[0],
            low_cluster_avg_cny=avg,
            mainstream_price_cny=ms,
            top3_avg_cny=round(mean(prices[:3]), 2),
            median_price_cny=round(median(prices), 2),
            min_suan=suan(prices[0], kit["msrp_jpy"]),
            low_cluster_suan=suan(avg, kit["msrp_jpy"]),
            mainstream_suan=suan(ms, kit["msrp_jpy"]) if ms is not None else None,
        )
    value = metrics[settings["default_metric"] + "_suan"]
    metrics.update(buy_signal=buy_signal(value, kit, settings, fx), updated_at=now())
    db.execute(
        """
        INSERT INTO daily_price_snapshots
        (kit_id,snapshot_date,platform,min_price_cny,low_cluster_avg_cny,mainstream_price_cny,top3_avg_cny,
         median_price_cny,valid_count,filtered_count,fx_suan,min_suan,low_cluster_suan,mainstream_suan,buy_signal,updated_at)
        VALUES (:kit_id,:snapshot_date,:platform,:min_price_cny,:low_cluster_avg_cny,:mainstream_price_cny,:top3_avg_cny,
         :median_price_cny,:valid_count,:filtered_count,:fx_suan,:min_suan,:low_cluster_suan,:mainstream_suan,:buy_signal,:updated_at)
        ON CONFLICT(kit_id,snapshot_date,platform) DO UPDATE SET
        min_price_cny=:min_price_cny, low_cluster_avg_cny=:low_cluster_avg_cny,
        mainstream_price_cny=:mainstream_price_cny, top3_avg_cny=:top3_avg_cny,
        median_price_cny=:median_price_cny, valid_count=:valid_count,
        filtered_count=:filtered_count, fx_suan=:fx_suan, min_suan=:min_suan,
        low_cluster_suan=:low_cluster_suan, mainstream_suan=:mainstream_suan,
        buy_signal=:buy_signal, updated_at=:updated_at
    """,
        metrics,
    )
    return metrics


def aggregate_day(db: Connection, kit: dict, day: str, settings: dict) -> dict:
    rows = [
        dict(r)
        for r in db.execute(
            """
        SELECT * FROM raw_listings WHERE kit_id=? AND capture_date=? ORDER BY captured_at,id
    """,
            (kit["id"], day),
        )
    ]
    fx = rate_for(db, day, settings)["suan_rate"]
    pooled = []
    results = {}
    for platform in PLATFORMS:
        samples = [r for r in rows if r["platform"] == platform]
        if not samples:
            db.execute(
                "DELETE FROM daily_price_snapshots WHERE kit_id=? AND snapshot_date=? AND platform=?",
                (kit["id"], day, platform),
            )
            continue
        valid = clean(samples, kit, settings)
        pooled.extend(valid)
        results[platform] = snapshot(db, kit, day, platform, valid, len(samples), settings, fx)
    if rows:
        pooled.sort(key=lambda r: r["price_cny"])
        results["all"] = snapshot(db, kit, day, "all", pooled, len(rows), settings, fx)
        db.executemany(
            """UPDATE raw_listings SET status=:status,filter_reason=:filter_reason,
                          in_low_cluster=:in_low_cluster WHERE id=:id""",
            rows,
        )
    else:
        db.execute(
            "DELETE FROM daily_price_snapshots WHERE kit_id=? AND snapshot_date=?", (kit["id"], day)
        )
    return results


def append_rows(
    db: Connection,
    kit_id: int,
    platform: str,
    listings: list,
    source: str,
    day: str,
    verified: bool = False,
) -> str:
    batch = ("verified:" if verified else "") + uuid4().hex
    stamp = day + now()[10:]
    for item in listings:
        row = Listing.model_validate(item)
        db.execute(
            """
            INSERT INTO raw_listings(kit_id,platform,capture_date,captured_at,source_method,title,
                price_cny,seller_name,item_url,condition_tag,status,batch_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,'valid',?)
        """,
            (
                kit_id,
                platform,
                day,
                stamp,
                source,
                row.title,
                row.price_cny or 0,
                row.seller_name or "",
                row.item_url or "",
                row.condition_tag or "",
                batch,
            ),
        )
    return batch


def ingest_listings(
    kit_id: int,
    platform: str,
    listings: list[dict | Listing],
    source_method: str = "manual",
    capture_date: str | date | None = None,
    skip_title_match: bool = False,
) -> dict:
    if platform not in PLATFORMS or source_method not in (
        "extension",
        "edge_playwright",
        "pdd_ddk",
        "third_party_api",
        "manual",
        "paste",
        "import",
        "demo",
    ):
        raise ValueError("未知平台或来源")
    day = date.fromisoformat(str(capture_date or date.today())).isoformat()
    with transaction() as db:
        kit = find_kit(db, kit_id)
        verified = bool(skip_title_match) and source_method in ("manual", "paste", "import")
        batch = append_rows(
            db,
            kit_id,
            platform,
            listings,
            source_method,
            day,
            verified,
        )
        results = aggregate_day(db, kit, day, read_settings(db))
        raw, valid = db.execute(
            """SELECT count(*), count(CASE WHEN status='valid' THEN 1 END)
               FROM raw_listings WHERE kit_id=? AND platform=? AND capture_date=? AND batch_id=?""",
            (kit_id, platform, day, batch),
        ).fetchone()
        stats = dict(raw=raw, valid=valid, filtered=raw-valid)
        return results.get(platform, {}) | {"snapshots": results, "matched_kit": kit, "batch_stats": stats}


def rebuild(db: Connection, kit: dict, settings: dict) -> None:
    for (day,) in db.execute(
        "SELECT DISTINCT capture_date FROM raw_listings WHERE kit_id=?", (kit["id"],)
    ).fetchall():
        aggregate_day(db, kit, day, settings)


def reaggregate_kit(kit_id: int) -> None:
    with transaction() as db:
        rebuild(db, find_kit(db, kit_id), read_settings(db))


def reaggregate_all() -> None:
    with transaction() as db:
        settings = read_settings(db)
        for (kit_id,) in db.execute("SELECT DISTINCT kit_id FROM raw_listings").fetchall():
            rebuild(db, find_kit(db, kit_id), settings)
