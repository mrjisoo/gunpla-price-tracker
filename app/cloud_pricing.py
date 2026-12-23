"""Commit incoming samples, daily metrics and the public view in one cloud transaction."""
from .db import unpack_kit
from .public_data import ModelPrice, PublicSample, Quote
from .publisher import public_item_url
from .schemas import Kit
from .services.catalog_service import _defaults, _insert_kit, _install_wiki, search_term
from .services.fx_service import rate_for, store_rate
from .services.pricing_engine import aggregate_day, append_rows, confidence
from .services.settings_service import read_settings


def setup(db):
    existing = {r[0] for r in db.execute("SELECT slug FROM kits")}
    for slug, item in _defaults().items():
        if slug not in existing and item.get("edition_type", "regular") == "regular":
            _insert_kit(db, Kit.model_validate(item))
    _install_wiki(db)
    db.execute("CREATE TABLE IF NOT EXISTS cloud_owned(slug TEXT PRIMARY KEY)")


def merge(db, platform, result):
    day = result.day.isoformat()
    row = db.execute("SELECT * FROM kits WHERE slug=? AND edition_type='regular'", (result.slug,)).fetchone()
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
        settings["default_metric"] = model.metric
        kit["target_suan"] = model.target_suan
        if model.fx:
            fx = model.fx.model_dump(mode="json")
            if not db.execute("SELECT 1 FROM fx_rates WHERE rate_date=?", (fx["rate_date"],)).fetchone():
                store_rate(db, dict(fx, jpy_to_cny=fx["suan_rate"]/100))
    else:
        model = ModelPrice(metric=settings["default_metric"], quotes=[], fx=rate_for(db,day,settings),
                           xianyu_keyword=search_term(kit,"xianyu"), pdd_keyword=search_term(kit,"pdd"),
                           **{k:kit[k] for k in ("slug","grade","code","name_zh","name_en","series","msrp_jpy")})

    # Import the affected day once, retaining dates, sources and links from legacy snapshots.
    if not db.execute("SELECT 1 FROM raw_listings WHERE kit_id=? AND capture_date=?", (key,day)).fetchone():
        db.executemany("""INSERT INTO raw_listings(kit_id,platform,capture_date,captured_at,source_method,
            title,price_cny,seller_name,item_url,condition_tag,status,batch_id)
            VALUES(?,?,?,?,?,?,?,?,?,'','valid','legacy')""",
            [(key,s.platform,day,s.captured_at.isoformat(),s.source_method,s.title,s.price_cny,
              s.seller_name,s.item_url) for s in model.samples if s.capture_date == result.day])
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
