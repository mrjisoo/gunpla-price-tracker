"""Read-only projections of published market data for the shared dashboard."""
import json
from collections import Counter
from datetime import date, timedelta
from urllib.parse import urlencode
from unicodedata import normalize

METRICS = {"min": "min_price_cny", "mainstream": "mainstream_price_cny",
           "low_cluster": "low_cluster_avg_cny"}
PLATFORMS = ("all", "xianyu", "pdd")


def _suan(price, msrp):
    return round(price / msrp * 100, 2) if price is not None and msrp else None


def _match(text):
    return "".join(c for c in normalize("NFKC", text).lower() if c.isalnum())


def _signal(value, target):
    if value is None:
        return "NO_DATA"
    if target is None:
        return "WATCH"
    return "BUY_NOW" if value <= target else "WATCH" if value <= target + .5 else "HIGH"


def _snapshot(quote, model):
    if not quote:
        return None
    result = {"snapshot_date": quote["day"], "valid_count": quote["count"]}
    for metric, field in METRICS.items():
        value = quote.get({"min": "minimum", "mainstream": "mainstream", "low_cluster": "low_cluster"}[metric])
        if value is None and metric == model["metric"] and metric not in ("min",) and metric not in quote:
            value = quote["price"]
        result[field] = value
        result[metric + "_suan"] = _suan(value, model["msrp_jpy"])
    return result


def _sources(model, platform):
    return {"xianyu": "https://www.goofish.com/search?" + urlencode({"q": model.get("xianyu_keyword") or model["name_zh"]}),
            "pdd": "https://mobile.yangkeduo.com/search_result.html?" + urlencode({"search_key": model.get("pdd_keyword") or model["name_zh"]})}[platform]


def _top_links(model, platform, day):
    if platform == "pdd":
        return []
    rows = [s for s in model.get("samples", []) if s["platform"] == platform and s["status"] == "valid"
            and s["capture_date"] == day and s["item_url"]]
    rows.sort(key=lambda s: (not s["in_low_cluster"], s["price_cny"], s["id"]))
    return [{key: s[key] for key in ("title","price_cny","item_url","in_low_cluster")} for s in rows[:3]]


def project(model, kit_id, stars, platform="all", metric=None):
    metric = metric or model["metric"]
    latest = {}
    history = {}
    for quote in model["quotes"]:
        if quote.get("price") is not None and quote.get("count", 0) > 0:
            latest.setdefault(quote["platform"], quote)
        if quote["platform"] == platform:
            history[quote["day"]] = _snapshot(quote, model)
    snapshots = {p: _snapshot(latest.get(p), model) for p in PLATFORMS}
    chosen = snapshots.get(platform) or {}
    value = chosen.get(metric + "_suan")
    fx = (model.get("fx") or {}).get("suan_rate")
    target = model.get("target_suan") or model.get("default_target") or fx
    today = date.today()
    days = [(today - timedelta(days=i)).isoformat() for i in range(7, -1, -1)]
    prices = [(history.get(day) or {}).get(METRICS[metric]) for day in days]
    observed = [p for p in prices if p is not None]
    result = {key:model[key] for key in ("slug","grade","code","name_zh","name_en","series","msrp_jpy")}
    result.update(id=kit_id, edition_type=model.get("edition_type","regular"), is_watchlist=model["slug"] in stars,
                  fx_suan=fx, target_suan=model.get("target_suan"), msrp_note="",
                  price_cny=chosen.get(METRICS[metric]), suan=value, buy_signal=_signal(value, target),
                  all_buy_signal=_signal((snapshots["all"] or {}).get(metric + "_suan"), target),
                  suan_delta=round(value-fx,2) if value is not None and fx is not None else None,
                  sparkline=prices[1:], price_delta_7d=round(observed[-1]-observed[0],2) if len(observed)>1 else None,
                  **snapshots)
    for p in ("xianyu","pdd"):
        result[p+"_url"] = _sources(model, p)
        result[p+"_links"] = _top_links(model, p, (snapshots[p] or {}).get("snapshot_date"))
    return result


def models(db):
    return [(row[0], json.loads(row[1])) for row in db.execute(
        "SELECT rowid,json_remove(payload,'$.samples') FROM prices")]


def model_by_id(db, kit_id):
    row = db.execute("SELECT payload FROM prices WHERE rowid=?", (kit_id,)).fetchone()
    return json.loads(row[0]) if row else None


def overview(rows, stars, name):
    kits = [project(model,key,stars) for key,model in rows]
    fx = next((model.get("fx") for _,model in rows if model.get("fx")), None)
    counts = Counter(k["grade"] for k in kits)
    return dict(fx=fx or {"suan_rate":None,"source":"fallback","rate_date":"","fetched_at":""},
                total_kits=len(kits), priced_kits=sum(k["price_cny"] is not None for k in kits),
                buy_now_count=sum(k["buy_signal"]=="BUY_NOW" for k in kits), watchlist_count=len(stars),
                grade_counts={g:counts[g] for g in ("RG","MG","PG")},
                edition_counts={e:sum(k["edition_type"]==e for k in kits) for e in ("regular","pb_limited")}, has_demo=False,
                account=name, default_metric=rows[0][1]["metric"] if rows else "mainstream")


def list_kits(rows, stars, grade, platform, metric, buy_only, watchlist_only, priced_only, q, sort, edition_type="all"):
    result = []
    needle = _match(q)
    for key, model in rows:
        if grade != "all" and model["grade"] != grade:
            continue
        if edition_type != "all" and model.get("edition_type","regular") != edition_type:
            continue
        if needle and not any(needle in _match(model.get(field) or "") for field in
                              ("name_zh","name_en","code","series","slug","xianyu_keyword","pdd_keyword")):
            continue
        item = project(model,key,stars,platform,metric)
        if buy_only and item["buy_signal"] != "BUY_NOW" or watchlist_only and not item["is_watchlist"] or priced_only and item["price_cny"] is None:
            continue
        result.append(item)
    field = {"suan_asc":"suan","suan_delta_asc":"suan_delta","price_asc":"price_cny",
             "drop_7d_desc":"price_delta_7d","msrp_desc":"msrp_jpy","code_asc":"code"}[sort]
    return sorted(result,key=lambda k:(k[field] is None, -k[field] if field=="msrp_jpy" else k[field], k["code"]))


def trend(model, days):
    today = date.today()
    if days == "all":
        oldest = min((date.fromisoformat(q["day"]) for q in model["quotes"]),default=today)
        days = max(1,(today-oldest).days+1)
    dates = [(today-timedelta(days=i)).isoformat() for i in range(days-1,-1,-1)]
    snaps = {(q["platform"], q["day"]):_snapshot(q,model) for q in model["quotes"]}
    result = {"dates":dates}
    for platform in PLATFORMS:
        rows = [snaps.get((platform,day),{}) for day in dates]
        result[platform] = {field.removesuffix("_cny"):[row.get(field) for row in rows]
                           for field in (*METRICS.values(),"min_suan","low_cluster_suan","mainstream_suan","valid_count")}
    return result


def samples(model, day, platform):
    rows = [r for r in model.get("samples",[]) if platform=="all" or r["platform"]==platform]
    dates = sorted({r["capture_date"] for r in rows},reverse=True)
    day = day or (dates[0] if dates else None)
    valid, filtered = [], []
    for row in rows:
        if row["capture_date"]!=day:
            continue
        item = dict(row,suan=_suan(row["price_cny"],model["msrp_jpy"]))
        (valid if row["status"]=="valid" else filtered).append(item)
    return dict(capture_date=day, available_dates=dates,valid=valid,filtered=filtered)
