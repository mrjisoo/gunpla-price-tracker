import re
import unicodedata
from collections import Counter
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
    return re.sub(r"[\s·・_‐‑–—/\-\[\]【】()（）+&\u201c\u201d\"'’]+", "", normalize(text))


GENERIC_STEMS = {
    "全装甲", "重装甲", "超级", "陆战", "强化", "限定", "特别",
    "透明", "电镀", "彩色", "再生", "环保", "金属",
}
TOKEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "叙事高达c装备": ("叙述高达c装备", "叙述c装备", "叙事c装备", "nt高达c装备"),
    "age1泰坦型": ("age1勇将型", "age1泰坦", "age1titus"),
    "00七剑g": ("00七剑g", "00七剑", "007剑"),
    "00大剑装": ("00大剑装", "00xn", "xn00", "xnraiser"),
    "惊异红战士": ("惊异红战士", "红战士"),
    "量子型00": ("量子型00", "00q", "00量子", "量子00"),
    "电镀特别": ("电镀特别", "特别电镀", "特殊涂层", "特殊涂装", "电镀"),
    "电镀特别版": ("电镀特别", "特别电镀", "特殊涂层", "特殊涂装", "电镀"),
    "特别电镀": ("电镀特别", "特别电镀", "特殊涂层", "特殊涂装", "电镀"),
    "钛合金电镀": ("钛合金电镀", "钛合金", "钛版", "钛电镀"),
    "钛合金电镀版": ("钛合金电镀", "钛合金", "钛版", "钛电镀"),
    "电镀版": ("电镀", "特殊涂层", "特殊涂装"),
    "彩透": ("彩透", "彩色透明", "透明色", "透明版"),
    "彩色透明": ("彩透", "彩色透明", "透明色", "透明版"),
    "机械透明": ("机械透明", "机透"),
    "真实配色": ("真实配色", "真色", "realtype"),
    "真实配色版": ("真实配色", "真色", "realtype"),
    "白色版": ("白色", "blanche"),
    "全装备": ("全装备", "fullpackage"),
    "全刃式": ("全刃", "fullsaber"),
    "指挥型": ("指挥型", "指挥官"),
    "宇宙型": ("宇宙型", "宇宙战", "宇宙"),
    "叙事版": ("叙事", "nt版", "narrative"),
    "神意高达": ("神意高达", "神意", "天帝高达", "天帝"),
    "重炮手": ("重炮手", "重装"),
    "进阶": ("进阶", "advanced"),
}
# Compound modifiers where every term must appear in the title.
COMPOUND_SYNONYMS: dict[str, tuple[str, ...]] = {
    "高达mkii提坦斯": ("黑兔", "1.0"),
    "环保霓虹": ("环保", "霓虹"),
}
_NOISE_PARTS = {
    "高达", "gundam", "the", "for", "of", "in", "with", "and", "ver", "ver.",
    "limited", "edition", "next", "future", "base", "gundambase",
    "限定", "限定版", "版", "适用", "基地限定", "高达基地", "pb限定", "模型",
}
_MODIFIER_SPLIT_WORDS = (
    "高达 next future 限定版", "电镀特别版", "特别电镀版", "钛合金电镀版", "钛合金电镀",
    "电镀特别", "电镀版", "真实配色版", "真实配色", "环保霓虹", "全装备", "全刃式",
    "白色版", "进阶", "宇宙型", "指挥型", "叙事版", "彩透", "彩色透明", "机械透明",
    "基地限定", "pb限定",
)
_SUB_SPLIT_RE = re.compile(r"[\s/+&()（）\[\]【】,，·・]+")
_HAS_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ROMAN_SUFFIX_RE = re.compile(r"[\u4e00-\u9fff](?:i{1,3}|iv|v|vi{0,2})$")
_ASCII_SHORT_RE = re.compile(r"^[a-z0-9]{1,2}$")
_VARIANT_PREFIX_RE = re.compile(r"^[a-z]{1,4}\d{2,3}[a-z]+$")
_OPTIONAL_MOD_RE = re.compile(r"(高达|勇士|魔蟹|扎古|吉姆|大魔|海兹尔)")
_INLINE_FILLER_RE = re.compile(r"高达|gundam|专用机|专用|型")


def _strip_gundam_safe(key: str) -> str:
    stripped = re.sub(r"高达|gundam|专用机|专用", "", key)
    if stripped in GENERIC_STEMS:
        return key
    cjk_count = len(_HAS_CJK_RE.findall(stripped))
    if len(stripped) >= 3 and (cjk_count >= 3 or (cjk_count >= 2 and re.search(r"[a-z0-9]", stripped))):
        return stripped
    return key


def _contains_bounded(key: str, norm_text: str, compact: str, compact_nf: str) -> bool:
    if _ASCII_SHORT_RE.match(key):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", norm_text))
    if _ROMAN_SUFFIX_RE.search(key):
        return bool(re.search(rf"{re.escape(key)}(?![ivxa-z0-9])", compact))
    if key in compact:
        return True
    safe = _strip_gundam_safe(key)
    if safe != key and safe in compact_nf:
        return True
    if len(key) >= 3 and _HAS_CJK_RE.search(key) and re.search(r"[a-z0-9]", key) and key in compact_nf:
        return True
    return False


def _part_matches(part: str, norm_text: str, compact: str, compact_nf: str) -> bool:
    if part in COMPOUND_SYNONYMS:
        return all(term in compact for term in COMPOUND_SYNONYMS[part])
    alts = TOKEN_SYNONYMS.get(part, (part,))
    return any(_contains_bounded(a, norm_text, compact, compact_nf) for a in alts)


def _token_parts(raw_token: str) -> list[str]:
    t = normalize(raw_token).strip()
    for mod in _MODIFIER_SPLIT_WORDS:
        if mod in t and t != mod:
            t = t.replace(mod, f" {mod} ")
    t = re.sub(r"^(夏亚|阿姆罗)", r"\1 ", t)
    t = re.sub(r"(ew|ver\.?\d(?:\.\d)?|ver\.?ka|\d\.\d|改|x\d)$", r" \1", t)
    t = re.sub(r"^(高达|gundam)\s*", "", t)
    parts: list[str] = []
    for raw_part in _SUB_SPLIT_RE.split(t):
        k = match_key(raw_part)
        if not k or k in _NOISE_PARTS:
            continue
        if k not in parts:
            parts.append(k)
    return parts


def _token_matches(raw_token: str, norm_text: str, compact: str, compact_nf: str) -> bool:
    k = match_key(raw_token)
    if not k:
        return False
    # Roman-numeral suffix guard (e.g. 扎古I must not match 扎古II).
    if _ROMAN_SUFFIX_RE.search(k):
        if re.search(rf"{re.escape(k)}(?![ivxa-z0-9])", compact):
            return True
    elif k in compact:
        return True
    if k == "age1titus" and re.search(r"(?<![a-z0-9])titus(?![a-z0-9])", norm_text):
        return True
    if k in COMPOUND_SYNONYMS and all(term in compact for term in COMPOUND_SYNONYMS[k]):
        return True
    if k in TOKEN_SYNONYMS and any(
        _contains_bounded(a, norm_text, compact, compact_nf) for a in TOKEN_SYNONYMS[k]
    ):
        return True
    # Safe filler-stripped match (e.g. 惊异能天使高达 -> 惊异能天使, 海盗X1 -> 海盗高达X1).
    safe = _strip_gundam_safe(k)
    if safe != k and safe in compact_nf:
        return True
    if len(k) >= 3 and _HAS_CJK_RE.search(k) and re.search(r"[a-z0-9]", k) and k in compact_nf:
        return True
    # Allow optional 型/专用/红 before common MS nouns (e.g. 陆战高达 -> 陆战型高达, 夏亚勇士 -> 夏亚专用红勇士).
    if len(k) >= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", k):
        pat = _OPTIONAL_MOD_RE.sub(r"(?:型|专用|红)?\1", k)
        if pat != k and re.search(pat, compact):
            return True
    # Standalone variant model code prefix (e.g. 'F90N 高达F90 N型' -> word-bounded 'f90n').
    words = raw_token.strip().split()
    if len(words) >= 2:
        fw_key = match_key(words[0])
        if _VARIANT_PREFIX_RE.match(fw_key) and len(fw_key) >= 4:
            if re.search(rf"(?<![a-z0-9]){re.escape(fw_key)}(?![a-z0-9])", norm_text):
                return True
    # Order-insensitive multi-part match for CJK compound tokens.
    if _HAS_CJK_RE.search(raw_token):
        parts = _token_parts(raw_token)
        if len(parts) >= 2 and all(
            _part_matches(p, norm_text, compact, compact_nf) for p in parts
        ):
            return True
    return False


def title_error(kit: dict, title: str, text: str) -> str:
    norm_title = normalize(title)
    norm_text = normalize(text)
    grades = GRADES.findall(norm_title)
    if grades and kit["grade"].lower() not in [
        {"mgex": "mg", "pgu": "pg"}.get(g, g) for g in grades
    ]:
        return f"比例/系列不符: {grades[0]}"
    compact = match_key(text)
    compact_nf = _INLINE_FILLER_RE.sub("", compact)
    if kit.get("slug") in ("mg-rx-178-gundam-mk-ii-titans", "mg-rx-178-gundam-mk-ii-a-e-u-g"):
        if re.search(r"(?<![0-9])2[.]0(?![0-9])", compact):
            return "型号版本不符: 2.0"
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
        if not any(_token_matches(t, norm_text, compact, compact_nf) for t in group):
            return "标题未匹配目标模型"
    return ""


def confidence(kit, title):
    reason = title_error(kit, title, title)
    if reason:
        return 0, reason
    key = match_key(title)
    grades = GRADES.findall(normalize(title))
    exact = any(match_key(name) in key for name in (kit["name_zh"],kit["name_en"]) if name)
    score = 45 if kit["match_tokens"] else 10
    clues = ["名称规则通过"] if kit["match_tokens"] else ["未配置匹配词"]
    if grades:
        score += 20
        clues.append("等级一致")
    if exact:
        score += 25
        clues.append("完整名称")
    elif any(len(match_key(t)) >= 3 and match_key(t) in key
             for g in kit["match_tokens"] for t in ([g] if isinstance(g,str) else g)):
        score += 15
        clues.append("别名命中")
    if len(set(grades)) > 1:
        score -= 30
        clues.append("多等级混列")
    if "万代" in title or "bandai" in key:
        score += 5
        clues.append("品牌标注")
    return score, " · ".join(clues)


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


def summarize_filtered_reason(rows: list[dict]) -> str:
    counts = Counter()
    for row in rows:
        if row.get("status") != "valid":
            raw_reason = str(row.get("filter_reason") or "").strip()
            if not raw_reason:
                continue
            label = raw_reason.split("(", 1)[0].strip() if len(raw_reason) > 36 else raw_reason
            counts[label or raw_reason] += 1
    if not counts:
        return ""
    return "、".join(f"{reason}({count})" for reason, count in counts.most_common(2))


def ingest_listings(
    kit_id: int,
    platform: str,
    listings: list[dict | Listing],
    source_method: str = "manual",
    capture_date: str | date | None = None,
    skip_title_match: bool = False,
    checkpoint=None,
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
        top_reason = ""
        if raw > 0 and valid == 0:
            reason_rows = [
                {"status": "filtered", "filter_reason": r[0]}
                for r in db.execute(
                    """SELECT filter_reason FROM raw_listings
                       WHERE kit_id=? AND platform=? AND capture_date=? AND batch_id=? AND status!='valid'""",
                    (kit_id, platform, day, batch),
                ).fetchall()
            ]
            top_reason = summarize_filtered_reason(reason_rows)
        if checkpoint:
            db.execute("INSERT INTO sync_checks VALUES (?,?,?)", checkpoint)
        stats = dict(raw=raw, valid=valid, filtered=raw - valid, top_reason=top_reason)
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
        for (kit_id,) in db.execute("SELECT DISTINCT kit_id FROM raw_listings JOIN kits ON kits.id=kit_id WHERE edition_type IN ('regular','pb_limited')").fetchall():
            rebuild(db, find_kit(db, kit_id), settings)
