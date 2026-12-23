"""Commit incoming samples, daily metrics and the public view in one cloud transaction."""
from .db import now, unpack_kit
from .public_data import ModelPrice, PublicSample, Quote, SampleDeletion
from .publisher import public_item_url
from .schemas import Kit
from .services.catalog_service import _defaults, _insert_kit, _install_wiki, search_term
from .services.fx_service import rate_for, store_rate
from .services.pricing_engine import aggregate_day, append_rows, buy_signal, confidence, low_cluster, mainstream_price, suan
from .services.settings_service import read_settings
from statistics import mean
from datetime import date


def setup(db):
    existing = {r[0] for r in db.execute("SELECT slug FROM kits")}
    for slug, item in _defaults().items():
        if slug not in existing and item.get("edition_type", "regular") in ("regular", "pb_limited"):
            _insert_kit(db, Kit.model_validate(item))
    _install_wiki(db)
    db.execute("CREATE TABLE IF NOT EXISTS cloud_owned(slug TEXT PRIMARY KEY)")

    # Seed all supported model metadata so users can browse them before collection.
    published = {r[0] for r in db.execute("SELECT slug FROM prices")}
    existing_model = db.execute("SELECT payload FROM prices LIMIT 1").fetchone()
    previous = ModelPrice.model_validate_json(existing_model[0]) if existing_model else None
    settings = read_settings(db)
    fx = previous.fx if previous and previous.fx else rate_for(db, date.today().isoformat(), settings)
    metric = previous.metric if previous else settings["default_metric"]
    added = []
    for row in db.execute("SELECT * FROM kits WHERE edition_type IN ('regular','pb_limited')"):
        kit = unpack_kit(row)
        if kit["slug"] in published:
            continue
        model = ModelPrice(
            metric=metric, quotes=[], fx=fx, target_suan=kit["target_suan"],
            default_target=previous.default_target if previous else None,
            xianyu_keyword=search_term(kit, "xianyu"), pdd_keyword=search_term(kit, "pdd"),
            **{k: kit[k] for k in ("slug","grade","edition_type","code","name_zh","name_en","series","msrp_jpy")},
        )
        added.append((model.slug, model.model_dump_json()))
    if added:
        db.executemany("INSERT INTO prices VALUES(?,?)", added)
        db.execute("UPDATE version SET changed=changed+1 WHERE id=1")


def _legacy_condition_tag(sample: PublicSample) -> str:
    if sample.condition_tag:
        return sample.condition_tag
    if sample.platform == "xianyu" and sample.status == "valid":
        return "全新"
    return ""


def merge(db, platform, result):
    day = result.day.isoformat()
    row = db.execute("SELECT * FROM kits WHERE slug=? AND edition_type IN ('regular','pb_limited')", (result.slug,)).fetchone()
    if not row:
        return None
    if not result.rows:
        return 0
    kit = unpack_kit(row)
    key = kit["id"]
    settings = read_settings(db)
    current = db.execute("SELECT payload FROM prices WHERE slug=?", (result.slug,)).fetchone()
    if current:
        model = ModelPrice.model_validate_json(current[0])
        model.edition_type = kit["edition_type"]
        settings["default_metric"] = model.metric
        kit["target_suan"] = model.target_suan
        if model.fx:
            fx = model.fx.model_dump(mode="json")
            if not db.execute("SELECT 1 FROM fx_rates WHERE rate_date=?", (fx["rate_date"],)).fetchone():
                store_rate(db, dict(fx, jpy_to_cny=fx["suan_rate"]/100))
    else:
        model = ModelPrice(metric=settings["default_metric"], quotes=[], fx=rate_for(db,day,settings),
                           xianyu_keyword=search_term(kit,"xianyu"), pdd_keyword=search_term(kit,"pdd"),
                           **{k:kit[k] for k in ("slug","grade","edition_type","code","name_zh","name_en","series","msrp_jpy")})

    # Import the affected day once, retaining dates, sources, condition tags and links from legacy snapshots.
    if not db.execute("SELECT 1 FROM raw_listings WHERE kit_id=? AND capture_date=?", (key,day)).fetchone():
        db.executemany("""INSERT INTO raw_listings(kit_id,platform,capture_date,captured_at,source_method,
            title,price_cny,seller_name,item_url,condition_tag,status,batch_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,'valid','legacy')""",
            [(key,s.platform,day,s.captured_at.isoformat(),s.source_method,s.title,s.price_cny,
              s.seller_name,s.item_url,_legacy_condition_tag(s)) for s in model.samples if s.capture_date == result.day])
    for item in result.rows:
        item.item_url = public_item_url(item.item_url or "", platform)
    batch = append_rows(db,key,platform,result.rows,"edge_playwright",day)
    metrics = aggregate_day(db,kit,day,settings)
    model.quotes = [q for q in model.quotes if q.day != result.day or q.platform not in metrics]
    price_key = {"mainstream":"mainstream_price_cny","min":"min_price_cny","low_cluster":"low_cluster_avg_cny"}[model.metric]
    for p, m in metrics.items():
        model.quotes.append(Quote(platform=p, day=day, updated_at=m["updated_at"], price=m[price_key],
            minimum=m["min_price_cny"], mainstream=m["mainstream_price_cny"], low_cluster=m["low_cluster_avg_cny"],
            fx_suan=m["fx_suan"], count=m["valid_count"], signal=m["buy_signal"]))
    model.quotes.sort(key=lambda q:q.day,reverse=True)
    model.samples = [s for s in model.samples if s.capture_date != result.day]
    valid = 0
    for r in db.execute("SELECT * FROM raw_listings WHERE kit_id=? AND capture_date=?", (key,day)):
        valid += int(r["batch_id"] == batch and r["status"] == "valid")
        score, evidence = confidence(kit,r["title"])
        fields = {k:r[k] for k in PublicSample.model_fields if k in r.keys()}
        model.samples.append(PublicSample(**fields, confidence=score, evidence=evidence))
    model.samples.sort(key=lambda s:(-s.capture_date.toordinal(),s.price_cny,s.id))
    db.execute("INSERT OR IGNORE INTO cloud_owned VALUES(?)",(model.slug,))
    db.execute("""INSERT INTO prices VALUES(?,?) ON CONFLICT(slug)
                  DO UPDATE SET payload=excluded.payload""",(model.slug,model.model_dump_json()))
    db.execute("UPDATE version SET changed=changed+1 WHERE id=1")
    return valid


def _find_matching_raw_ids(db, kit_id: int, item: SampleDeletion, day: str, canonical_url: str) -> list[int]:
    rows = db.execute(
        """SELECT id, title, price_cny, coalesce(seller_name,'') AS seller_name, coalesce(item_url,'') AS item_url
           FROM raw_listings WHERE kit_id=? AND platform=? AND capture_date=?""",
        (kit_id, item.platform, day),
    ).fetchall()
    exact = [
        r["id"] for r in rows
        if r["title"] == item.title
        and abs(float(r["price_cny"]) - item.price_cny) < 1e-6
        and r["seller_name"] == (item.seller_name or "")
        and r["item_url"] == canonical_url
    ]
    if exact:
        return exact
    title_price = [
        r for r in rows
        if r["title"] == item.title and abs(float(r["price_cny"]) - item.price_cny) < 1e-6
    ]
    if canonical_url:
        by_url = [r["id"] for r in title_price if r["item_url"] == canonical_url]
        if by_url:
            return by_url
    return [r["id"] for r in title_price]


def _rebuild_custom_day(model: ModelPrice, item: SampleDeletion, settings: dict) -> None:
    day = item.capture_date
    fx = model.fx.suan_rate if model.fx else 0.0
    kit_stub = {"target_suan": model.target_suan}
    price_key = {"mainstream": "mainstream", "min": "minimum", "low_cluster": "low_cluster"}[model.metric]
    model.quotes = [q for q in model.quotes if q.day != day]
    day_samples = [s for s in model.samples if s.capture_date == day]
    if not day_samples:
        return
    pooled: list[float] = []
    stamp = now()
    for p in ("xianyu", "pdd"):
        p_valid = sorted(s.price_cny for s in day_samples if s.platform == p and s.status == "valid")
        if not any(s.platform == p for s in day_samples):
            continue
        pooled.extend(p_valid)
        if p_valid:
            vals = {
                "minimum": p_valid[0],
                "mainstream": mainstream_price(p_valid),
                "low_cluster": round(mean(low_cluster(p_valid, settings)), 2),
            }
            val = vals[price_key]
            model.quotes.append(Quote(
                platform=p, day=day, updated_at=stamp, price=val,
                minimum=vals["minimum"], mainstream=vals["mainstream"], low_cluster=vals["low_cluster"],
                fx_suan=fx, count=len(p_valid),
                signal=buy_signal(suan(val, model.msrp_jpy), kit_stub, settings, fx),
            ))
    pooled.sort()
    if pooled:
        vals = {
            "minimum": pooled[0],
            "mainstream": mainstream_price(pooled),
            "low_cluster": round(mean(low_cluster(pooled, settings)), 2),
        }
        val = vals[price_key]
        model.quotes.append(Quote(
            platform="all", day=day, updated_at=stamp, price=val,
            minimum=vals["minimum"], mainstream=vals["mainstream"], low_cluster=vals["low_cluster"],
            fx_suan=fx, count=len(pooled),
            signal=buy_signal(suan(val, model.msrp_jpy), kit_stub, settings, fx),
        ))
    model.quotes.sort(key=lambda q: q.day, reverse=True)


def delete_sample(db, item: SampleDeletion) -> int:
    current = db.execute("SELECT payload FROM prices WHERE slug=?", (item.slug,)).fetchone()
    if not current:
        return 0
    model = ModelPrice.model_validate_json(current[0])
    day = item.capture_date.isoformat()
    canonical_url = public_item_url(item.item_url or "", item.platform)
    row = db.execute("SELECT * FROM kits WHERE slug=? AND edition_type IN ('regular','pb_limited')", (item.slug,)).fetchone()
    if row is None:
        # Custom kit present only in prices payload.
        matches = [
            s for s in model.samples
            if s.platform == item.platform
            and s.capture_date == item.capture_date
            and s.title == item.title
            and abs(s.price_cny - item.price_cny) < 1e-6
            and s.seller_name == (item.seller_name or "")
            and s.item_url == canonical_url
        ]
        if not matches:
            matches = [
                s for s in model.samples
                if s.platform == item.platform
                and s.capture_date == item.capture_date
                and s.title == item.title
                and abs(s.price_cny - item.price_cny) < 1e-6
            ]
            if canonical_url:
                url_matches = [s for s in matches if s.item_url == canonical_url]
                if url_matches:
                    matches = url_matches
        if not matches:
            return 0
        remove_ids = {s.id for s in matches}
        model.samples = [s for s in model.samples if s.id not in remove_ids]
        settings = read_settings(db)
        settings["default_metric"] = model.metric
        _rebuild_custom_day(model, item, settings)
        db.execute("UPDATE prices SET payload=? WHERE slug=?", (model.model_dump_json(), model.slug))
        db.execute("UPDATE version SET changed=changed+1 WHERE id=1")
        return len(remove_ids)

    kit = unpack_kit(row)
    key = kit["id"]
    settings = read_settings(db)
    settings["default_metric"] = model.metric
    kit["target_suan"] = model.target_suan
    if model.fx:
        fx = model.fx.model_dump(mode="json")
        if not db.execute("SELECT 1 FROM fx_rates WHERE rate_date=?", (fx["rate_date"],)).fetchone():
            store_rate(db, dict(fx, jpy_to_cny=fx["suan_rate"]/100))

    # Import legacy solo snapshot day once so deletion can reaggregate accurately.
    if not db.execute("SELECT 1 FROM raw_listings WHERE kit_id=? AND capture_date=?", (key, day)).fetchone():
        db.executemany(
            """INSERT INTO raw_listings(kit_id,platform,capture_date,captured_at,source_method,
               title,price_cny,seller_name,item_url,condition_tag,status,batch_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,'valid','legacy')""",
            [(key, s.platform, day, s.captured_at.isoformat(), s.source_method, s.title, s.price_cny,
              s.seller_name, s.item_url, _legacy_condition_tag(s)) for s in model.samples if s.capture_date == item.capture_date],
        )

    raw_ids = _find_matching_raw_ids(db, key, item, day, canonical_url)
    if not raw_ids:
        return 0
    placeholders = ",".join("?" for _ in raw_ids)
    db.execute(f"DELETE FROM raw_listings WHERE id IN ({placeholders})", raw_ids)
    metrics = aggregate_day(db, kit, day, settings)
    model.quotes = [q for q in model.quotes if q.day != item.capture_date]
    price_key = {"mainstream": "mainstream_price_cny", "min": "min_price_cny", "low_cluster": "low_cluster_avg_cny"}[model.metric]
    for p, m in metrics.items():
        model.quotes.append(Quote(
            platform=p, day=day, updated_at=m["updated_at"], price=m[price_key],
            minimum=m["min_price_cny"], mainstream=m["mainstream_price_cny"], low_cluster=m["low_cluster_avg_cny"],
            fx_suan=m["fx_suan"], count=m["valid_count"], signal=m["buy_signal"],
        ))
    model.quotes.sort(key=lambda q: q.day, reverse=True)
    model.samples = [s for s in model.samples if s.capture_date != item.capture_date]
    for r in db.execute("SELECT * FROM raw_listings WHERE kit_id=? AND capture_date=?", (key, day)):
        score, evidence = confidence(kit, r["title"])
        fields = {k: r[k] for k in PublicSample.model_fields if k in r.keys()}
        model.samples.append(PublicSample(**fields, confidence=score, evidence=evidence))
    model.samples.sort(key=lambda s: (-s.capture_date.toordinal(), s.price_cny, s.id))
    db.execute("UPDATE prices SET payload=? WHERE slug=?", (model.model_dump_json(), model.slug))
    db.execute("UPDATE version SET changed=changed+1 WHERE id=1")
    return len(raw_ids)
