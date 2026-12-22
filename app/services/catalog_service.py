import json
from functools import lru_cache
from collections import defaultdict
from datetime import date, timedelta
from sqlite3 import Connection
from urllib.parse import quote

from ..db import KIT_TOKEN_FIELDS, SEED_PATH, find_kit, now, transaction, unpack_kit
from ..schemas import Kit
from .fx_service import rate_for
from .pricing_engine import buy_signal, low_cluster, normalize, rebuild, suan, title_error
from .settings_service import read_settings

COLUMNS = tuple(k + "_json" if k in KIT_TOKEN_FIELDS else k for k in Kit.model_fields)
INSERT_SQL = (
    "INSERT INTO kits ("
    + ",".join(COLUMNS)
    + ",created_at,updated_at) VALUES ("
    + ",".join("?" for _ in range(len(COLUMNS) + 2))
    + ")"
)
UPDATE_SQL = "UPDATE kits SET " + ",".join(k + "=?" for k in COLUMNS) + ",updated_at=? WHERE id=?"


def _kit_values(kit: Kit) -> tuple:
    return tuple(
        json.dumps(v, ensure_ascii=False) if k in KIT_TOKEN_FIELDS else v
        for k, v in kit.model_dump().items()
    )


def _insert_kit(db: Connection, kit: Kit) -> int:
    stamp = now()
    return db.execute(INSERT_SQL, (*_kit_values(kit), stamp, stamp)).lastrowid


@lru_cache(maxsize=1)
def _defaults():
    return {k["slug"]: k for k in json.loads(SEED_PATH.read_text(encoding="utf8"))}


def search_term(kit: dict, platform: str) -> str:
    field = "search_keyword_" + platform
    term = kit[field]
    if _defaults().get(kit["slug"], {}).get(field) != term:
        return term
    names = {"mg-00-qan-t": "00Q", "mg-00-seven-sword-g": "00七剑",
             "mg-00-xn-raiser": "00 XN", "mg-amazing-red-warrior": "红战士",
             "mg-freedom-2-0": "自由2.0", "rg-hi-nu": "海牛"}
    if kit["slug"] in names:
        return ("万代 " if platform == "pdd" else "") + kit["grade"] + " " + names[kit["slug"]]
    if term.endswith("高达") and len(term.split()[-1]) >= 5:
        return term[:-2]
    return term


def build_xianyu_url(keyword: str, kit_id: int) -> str:
    return f"https://www.goofish.com/search?q={quote(keyword, safe='')}#gunpla_kit_id={kit_id}"


def build_pdd_url(keyword: str, kit_id: int) -> str:
    query = quote(keyword, safe="")
    return f"https://mobile.yangkeduo.com/search_result.html?search_key={query}#gunpla_kit_id={kit_id}"


def seed_catalog_if_needed() -> int:
    entries = json.loads(SEED_PATH.read_text(encoding="utf8"))
    with transaction() as db:
        existing = {row[0] for row in db.execute("SELECT slug FROM kits")}
        added = 0
        for item in entries:
            if item["slug"] not in existing:
                _insert_kit(db, Kit.model_validate(item))
                added += 1
        return added


def create_kit(data: Kit | dict) -> dict:
    with transaction() as db:
        return find_kit(db, _insert_kit(db, Kit.model_validate(data)))


def update_kit(kit_id: int, changes: dict) -> dict:
    with transaction() as db:
        old = find_kit(db, kit_id)
        kit = Kit.model_validate({k: old[k] for k in Kit.model_fields} | changes)
        db.execute(UPDATE_SQL, (*_kit_values(kit), now(), kit_id))
        result = find_kit(db, kit_id)
        if changes.keys() - {"is_watchlist", "notes", "msrp_note"}:
            rebuild(db, result, read_settings(db))
        return result


def delete_kit(kit_id: int) -> bool:
    with transaction() as db:
        return bool(db.execute("DELETE FROM kits WHERE id=?", (kit_id,)).rowcount)


def match_kit_by_query(query: str) -> dict | None:
    key = normalize(query).strip()
    if not key:
        return None
    candidates = []
    with transaction(write=False) as db:
        for row in db.execute("SELECT * FROM kits"):
            kit = unpack_kit(row)
            if any(
                key == normalize(kit[k])
                for k in (
                    "code",
                    "slug",
                    "name_zh",
                    "name_en",
                    "search_keyword_xianyu",
                    "search_keyword_pdd",
                )
            ):
                return kit
            if kit["match_tokens"] and not title_error(kit, key, key):
                candidates.append(kit)
    return candidates[0] if len(candidates) == 1 else None


def list_kits(
    grade: str = "all",
    edition_type: str = "all",
    platform: str = "all",
    metric: str | None = None,
    buy_only: bool = False,
    watchlist_only: bool = False,
    priced_only: bool = False,
    q: str = "",
    sort: str = "suan_asc",
    kit_id: int | None = None,
) -> list[dict]:
    today = date.today()
    week = [(today - timedelta(days=i)).isoformat() for i in range(7, -1, -1)]
    latest = defaultdict(dict)
    history = defaultdict(dict)
    with transaction(write=False) as db:
        settings = read_settings(db)
        fx = rate_for(db, week[-1], settings)["suan_rate"]
        metric = metric or settings["default_metric"]
        price_key = {
            "min": "min_price_cny",
            "low_cluster": "low_cluster_avg_cny",
            "mainstream": "mainstream_price_cny",
        }[metric]
        kits = [
            unpack_kit(r)
            for r in db.execute(
                """
            SELECT * FROM kits WHERE (? IS NULL OR id=?) AND (?='all' OR grade=?)
            AND (?='all' OR edition_type=?) AND (?=0 OR is_watchlist=1)
        """,
                (kit_id, kit_id, grade, grade, edition_type, edition_type, watchlist_only),
            )
        ]
        for row in db.execute(
            """
            WITH recent AS (
                SELECT *, row_number() OVER (PARTITION BY kit_id,platform ORDER BY snapshot_date DESC) AS rn
                FROM daily_price_snapshots WHERE (? IS NULL OR kit_id=?) AND snapshot_date<=?
            ) SELECT * FROM recent WHERE rn=1 OR (platform=? AND snapshot_date>=?)
        """,
            (kit_id, kit_id, week[-1], platform, week[0]),
        ):
            snap = dict(row)
            if snap.pop("rn") == 1:
                latest[row["kit_id"]][row["platform"]] = snap
            if row["platform"] == platform:
                history[row["kit_id"]][row["snapshot_date"]] = row[price_key]
        top_links: dict[tuple[int, str], list[dict]] = defaultdict(list)
        for row in db.execute(
            """
            WITH latest_day AS (
                SELECT kit_id, platform, max(snapshot_date) AS snap_day
                FROM daily_price_snapshots
                WHERE (? IS NULL OR kit_id=?) AND platform IN ('xianyu','pdd') AND valid_count > 0
                GROUP BY kit_id, platform
            )
            SELECT r.kit_id, r.platform, r.price_cny, r.title, r.item_url, r.in_low_cluster
            FROM raw_listings r
            JOIN latest_day d
              ON r.kit_id = d.kit_id AND r.platform = d.platform AND r.capture_date = d.snap_day
            WHERE r.status = 'valid' AND r.item_url != ''
            ORDER BY r.kit_id, r.platform, r.in_low_cluster DESC, r.price_cny ASC, r.id ASC
        """,
            (kit_id, kit_id),
        ):
            bucket = top_links[row["kit_id"], row["platform"]]
            if len(bucket) < 3:
                bucket.append(
                    {
                        "price_cny": row["price_cny"],
                        "title": row["title"],
                        "item_url": row["item_url"],
                        "in_low_cluster": bool(row["in_low_cluster"]),
                    }
                )
    results = []
    for kit in kits:
        if q and not any(
            normalize(q) in normalize(kit[key])
            for key in ("name_zh", "name_en", "code", "series", "slug", "search_keyword_xianyu")
        ):
            continue
        key = kit["id"]
        snaps = latest[key]
        chosen = snaps.get(platform, {})
        value = chosen.get(metric + "_suan")
        signal = buy_signal(value, kit, settings, fx)
        if (buy_only and signal != "BUY_NOW") or (priced_only and value is None):
            continue
        prices = [history[key].get(day) for day in week]
        non_none = [price for price in prices if price is not None]
        delta = round(non_none[-1] - non_none[0], 2) if len(non_none) >= 2 else None
        xy_snap = snaps.get("xianyu") or {}
        kit.update(
            xianyu=snaps.get("xianyu"),
            pdd=snaps.get("pdd"),
            all=snaps.get("all"),
            xianyu_min_price_cny=xy_snap.get("min_price_cny"),
            xianyu_min_suan=xy_snap.get("min_suan"),
            xianyu_mainstream_price_cny=xy_snap.get("mainstream_price_cny"),
            xianyu_mainstream_suan=xy_snap.get("mainstream_suan"),
            xianyu_links=top_links.get((key, "xianyu"), []),
            pdd_links=top_links.get((key, "pdd"), []),
            price_cny=chosen.get(price_key),
            suan=value,
            fx_suan=fx,
            suan_delta=round(value - fx, 2) if value is not None else None,
            buy_signal=signal,
            sparkline=prices[1:],
            price_delta_7d=delta,
            xianyu_url=build_xianyu_url(search_term(kit, "xianyu"), key),
            pdd_url=build_pdd_url(search_term(kit, "pdd"), key),
        )
        results.append(kit)
    field = {
        "suan_asc": "suan",
        "suan_delta_asc": "suan_delta",
        "price_asc": "price_cny",
        "drop_7d_desc": "price_delta_7d",
        "msrp_desc": "msrp_jpy",
        "code_asc": "code",
    }[sort]
    return sorted(
        results,
        key=lambda k: (k[field] is None, -k[field] if field == "msrp_jpy" else k[field], k["code"]),
    )


def get_kit(kit_id: int) -> dict | None:
    matches = list_kits(kit_id=kit_id)
    return matches[0] if matches else None


def get_kit_trend(kit_id: int, days: int = 30) -> dict:
    kit = get_kit(kit_id)
    if not kit:
        raise KeyError(kit_id)
    today = date.today()
    with transaction(write=False) as db:
        if not days:
            first = db.execute(
                "SELECT min(snapshot_date) FROM daily_price_snapshots WHERE kit_id=?", (kit_id,)
            ).fetchone()[0]
            days = (today - date.fromisoformat(first)).days + 1 if first else 0
        dates = [(today - timedelta(days=i)).isoformat() for i in reversed(range(days))]
        snaps = {
            (r["platform"], r["snapshot_date"]): dict(r)
            for r in db.execute(
                "SELECT * FROM daily_price_snapshots WHERE kit_id=? AND snapshot_date>=?",
                (kit_id, dates[0] if dates else today.isoformat()),
            )
        }
        settings = read_settings(db)
        fx = [rate_for(db, day, settings)["suan_rate"] for day in dates]
    result = dict(kit=kit, dates=dates, fx_suan=fx, target_suan=kit["target_suan"])
    for platform in ("xianyu", "pdd", "all"):
        rows = [snaps.get((platform, day), {}) for day in dates]
        result[platform] = {
            field.removesuffix("_cny"): [
                row.get(field, 0 if field == "valid_count" else None) for row in rows
            ]
            for field in ("min_price_cny", "low_cluster_avg_cny", "mainstream_price_cny",
                          "min_suan", "low_cluster_suan", "mainstream_suan", "valid_count")
        }
    return result


def get_kit_samples(kit_id: int, capture_date: str | None = None, platform: str = "all") -> dict:
    with transaction(write=False) as db:
        kit = find_kit(db, kit_id)
        dates = [r[0] for r in db.execute(
            """SELECT DISTINCT capture_date FROM raw_listings WHERE kit_id=?
               AND (?='all' OR platform=?) ORDER BY capture_date DESC""",
            (kit_id, platform, platform),
        )]
        day = capture_date or (dates[0] if dates else None)
        valid, filtered = [], []
        for row in db.execute(
            """SELECT * FROM raw_listings WHERE kit_id=? AND capture_date=?
               AND (?='all' OR platform=?) ORDER BY price_cny, platform DESC, captured_at, id""",
            (kit_id, day, platform, platform),
        ):
            item = dict(row)
            item["suan"] = suan(item["price_cny"], kit["msrp_jpy"])
            item["in_low_cluster"] = bool(item["in_low_cluster"])
            (valid if row["status"] == "valid" else filtered).append(item)
        # Stored markers refer to each platform separately. Recreate the pooled cut.
        if platform == "all" and valid:
            cluster = low_cluster([r["price_cny"] for r in valid], read_settings(db))
            for i, item in enumerate(valid):
                item["in_low_cluster"] = i < len(cluster)
    return dict(capture_date=day, available_dates=dates, valid=valid, filtered=filtered)
