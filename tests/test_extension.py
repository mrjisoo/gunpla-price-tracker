import json
import re
import struct
import subprocess
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright._impl._driver import compute_driver_executable

from app.main import app

EXT = Path(__file__).resolve().parents[1] / "extension"
INGEST = "/api/ingest/browser-extension"


def test_manifest():
    manifest = json.loads((EXT / "manifest.json").read_text("utf8"))
    assert manifest["manifest_version"] == 3
    assert manifest["version"] == "1.0.0"
    assert manifest["name"] == "高达胶价雷达 · 采集助手"
    assert set(manifest["permissions"]) == {"tabs", "activeTab", "scripting", "storage"}
    hosts = {"http://127.0.0.1:8787/*", "http://localhost:8787/*"}
    domains = {
        "xianyu": ["www.goofish.com", "2.taobao.com", "s.2.taobao.com"],
        "pdd": ["mobile.yangkeduo.com", "yangkeduo.com", "www.pinduoduo.com"],
    }
    assert manifest["background"] == {"service_worker": "background.js"}
    popup = manifest["action"]["default_popup"]
    files = [popup, "background.js"]
    html = (EXT / popup).read_text("utf8")
    files.extend(re.findall(r'(?:src|href)="([^"]+)"', html))
    all_patterns = {f"https://{domain}/*" for group in domains.values() for domain in group}
    assert len(manifest["content_scripts"]) == 1
    assert set(manifest["content_scripts"][0]["matches"]) == all_patterns
    assert manifest["content_scripts"][0]["js"] == ["content.js"]
    hosts.update(all_patterns)
    files.append("content.js")
    assert set(manifest["host_permissions"]) == hosts
    for name in files:
        assert (EXT / name).is_file(), name
    for size in (16, 48, 128):
        icon = (EXT / manifest["icons"][str(size)]).read_bytes()
        assert icon.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack(">II", icon[16:24]) == (size, size)


def test_guided_queue():
    runtime, _ = compute_driver_executable()
    script = Path(__file__).with_name("extension_queue.cjs")
    subprocess.run([runtime, str(script)], check=True, timeout=10)


def test_scripts_and_api_contract():
    # Use the JS parser already bundled with the project's Playwright dependency.
    runtime, _ = compute_driver_executable()
    for path in EXT.glob("*.js"):
        subprocess.run([runtime, "--check", str(path)], check=True, timeout=10)
        if path.name != "background.js":
            assert not re.search(r"\bfetch\s*\(", path.read_text("utf8"))
    worker = (EXT / "background.js").read_text("utf8")
    paths = set(re.findall(r"/api/[\w/-]+", worker))
    assert paths == {"/api/overview", "/api/kits", "/api/sync/extension-queue", INGEST}
    for path in paths:
        assert ("post" if path == INGEST else "get") in app.openapi()["paths"][path]


@pytest.mark.parametrize("platform,host", [
    ("xianyu", "www.goofish.com"), ("pdd", "mobile.yangkeduo.com"),
])
def test_extension_snapshot(db, kit, platform, host, monkeypatch):
    monkeypatch.setenv("GUNPLA_SKIP_STARTUP_FX", "1")
    with TestClient(app) as client:
        client.post("/api/fx/override", json={"suan_rate": 4.1}).raise_for_status()
        item = next(k for k in client.get("/api/sync/extension-queue?scope=all&limit=1000").json()
                    if k["id"] == kit)
        payload = dict(kit_id=kit if platform == "xianyu" else None, query="测试",
                       page_url=item[f"{platform}_url"], platform=platform, listings=[])
        for i, price in enumerate([160, 162, 200, 10]):
            payload["listings"].append(dict(
                title="MG 测试 全新未拼" if i < 3 else "MG 测试 定金",
                price_cny=price, seller_name=f"卖家{i}", item_url=f"https://{host}/item?id={i}",
                condition_tag="全新未拼" if i < 3 else "定金"))
        result = client.post(INGEST, json=payload).raise_for_status().json()
        assert result["matched_kit"]["id"] == kit
        assert (result["valid_count"], result["filtered_count"]) == (3, 1)
        assert result["low_cluster_avg_cny"] == 161
        assert result["low_cluster_suan"] == round(161 / 4000 * 100, 2)
        assert result["buy_signal"] == "BUY_NOW"
        client.post(INGEST, json=payload).raise_for_status()
        snapshots = db.execute(
            "SELECT platform, buy_signal, valid_count FROM daily_price_snapshots "
            "WHERE kit_id=? AND snapshot_date=? AND platform IN (?,?)",
            (kit, date.today().isoformat(), platform, "all"),
        ).fetchall()
        assert sorted(map(tuple, snapshots)) == [("all", "BUY_NOW", 3), (platform, "BUY_NOW", 3)]
        rows = db.execute("SELECT * FROM raw_listings WHERE kit_id=? AND source_method=?",
                          (kit, "extension")).fetchall()
        assert len(rows) == 8
        assert all(r["filter_reason"] for r in rows if r["status"] != "valid")
