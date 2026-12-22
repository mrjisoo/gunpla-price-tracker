import re
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from app.main import ROOT, app
from app.services.catalog_service import seed_catalog_if_needed


def test_static_assets() -> None:
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    for name in ("vendor/echarts.min.js", "styles.css", "app.js"):
        path = "/static/" + name
        assert path in page.text
        result = client.get(path)
        assert result.status_code == 200 and result.content.strip()
    for filename in ("start.bat", "README.md"):
        assert (ROOT / filename).read_text(encoding="utf-8").strip()


def test_api_contract() -> None:
    source = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    paths = app.openapi()["paths"]
    urls = re.findall(r"/api/[^?\x22'\x60\s]+", source)
    assert "/api/sync/open-login" in urls and len(urls) >= 20
    for url in urls:
        name = "job_id" if "/jobs/" in url else "kit_id"
        path = re.sub(r"\$\{[^}]+\}", "{" + name + "}", url)
        assert path in paths


def test_dashboard_in_browser() -> None:
    """Serve the real module and API from TestClient, isolated from live data."""
    seed_catalog_if_needed()
    client = TestClient(app)
    errors = []
    actions = []
    jobs = []
    triggers = []

    def serve(route):
        request = route.request
        path = request.url.removeprefix("http://127.0.0.1")
        if path == "/api/sync/auto-on-open":
            return route.fulfill(json={"triggered": False, "reason": "not_bound"})
        if path.startswith("/api/sync/open-login") or path == "/api/sync/trigger":
            login = path.startswith("/api/sync/open-login")
            if not login:
                triggers.append(request.post_data_json)
            job = dict(id=str(len(jobs)), job_type="edge_login" if login else "auto",
                       status="waiting_human" if login else "running", current_kit_name="测试",
                       current_platform="xianyu", message="验证", total_items=1, processed_items=0)
            jobs.insert(0, job)
            return route.fulfill(json=job)
        if path.startswith("/api/sync/jobs"):
            if request.method == "POST":
                actions.append(path)
                jobs[0]["status"] = "completed" if path.endswith("resume") else "cancelled"
                return route.fulfill(json=jobs[0])
            return route.fulfill(json=jobs)
        response = client.request(request.method, path, content=request.post_data_buffer,
                                  headers={"content-type": request.headers.get("content-type", "")})
        assert response.is_success, response.text
        route.fulfill(body=response.content, content_type=response.headers["content-type"])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge" if Path(
            "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists() else None)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(6000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.route("**/*", serve)
        page.goto("http://127.0.0.1/")
        page.wait_for_selector("#rows tr")
        assert page.locator("#rows tr").count() == 50
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        assert page.locator("#grades small").all_text_contents() == ["961", "202", "688", "71"]
        assert page.locator("#filters option").all_text_contents()[1:] == [
            "通贩", "PB网限", "基地限定", "展会/特别限定"]
        assert "961 款" in page.inner_text("#intro")
        assert page.locator("#rows .pending-price").count() == 100
        page.click("#welcome [data-a=login]")
        page.click("#jobs button:has-text('我已完成登录')")
        page.wait_for_selector("#jobs article", state="hidden")
        assert actions == ["/api/sync/jobs/0/resume"]
        page.click("#welcome [data-a=autoWatch]")
        page.wait_for_selector("#jobs :text('自动抓价')")
        xy_only = dict(mode="auto", platforms=["xianyu"])
        assert triggers[-1] == dict(xy_only, scope="watchlist")
        # Data arrives while the job is still running. Only polling can refresh the board.
        assert client.post("/api/demo/load").is_success
        jobs[0]["processed_items"] = 1
        page.wait_for_selector("#rows .quote .green")
        banner = page.inner_text("#jobs")
        assert all(t in banner for t in ("1 / 1", "测试", "闲鱼", "验证"))
        page.click("#jobs [data-a=cancel]")
        page.wait_for_selector("#jobs article", state="hidden")
        assert actions[-1] == "/api/sync/jobs/1/cancel"
        row = page.locator("#rows tr").first
        cells = row.locator(".quote")
        assert cells.locator(".xianyu, .pdd").all_text_contents() == ["闲鱼", "拼多多"]
        prices = [float(t[1:].replace(",", "")) for t in cells.locator("b").all_text_contents()]
        for i, price in enumerate(prices):
            cell = cells.nth(i).inner_text()
            assert re.search(r"\d+\.\d{2} 算 · \d+条", cell)
            assert ("更低" in cell) == (price == min(prices))
        row.locator(".actions [data-a=detail]").click()
        page.wait_for_selector("#chart canvas")
        assert page.locator("details.minor-entry:not([open]) summary").is_visible()
        assert not page.is_visible("#manual")
        page.wait_for_selector("#audit .green:has-text('计入低位均价')")
        page.click("#audit [data-v=filtered]")
        assert "定金" in page.inner_text("#audit")
        page.click("[data-v=cny]")
        page.click("[data-v=all][data-a=days]")
        color = "() => echarts.getInstanceByDom(document.querySelector('#chart')).getOption().yAxis[0].axisLabel.color"
        before = page.evaluate(color)
        page.click("#drawer [data-a=theme]")
        assert page.evaluate(color) != before
        page.click("#drawer [data-a=close]")
        page.click("#sources [data-a=settings]")
        page.fill("[name=third_party_api_key]", "test-key")
        page.fill("[name=third_party_api_secret]", "test-secret")
        page.check("[name=daily_edge_enabled]")
        page.click("#settings .primary")
        page.wait_for_selector("#sources :text('万邦双平台已启用')")
        page.click("#sources [data-a=settings]")
        page.wait_for_selector("#modal[open] #settings")
        assert not page.input_value("[name=third_party_api_secret]")
        assert "已配置，留空保留" in page.inner_text("#settings")
        page.click("#settings .primary")
        page.wait_for_selector("#modal", state="hidden")
        settings = client.get("/api/settings").json()
        assert settings["third_party_api_secret_configured"] and settings["daily_edge_enabled"]
        assert not settings["third_party_api_secret"]
        page.click("header [data-a=settings]")
        page.click("#modal [data-a=clear]")
        page.wait_for_selector("#welcome")
        assert client.get("/api/overview").json()["priced_kits"] == 0
        page.click("#welcome [data-a=load]")
        page.wait_for_selector("#preview")
        page.click("#preview [data-a=clear]")
        page.wait_for_selector("#welcome")
        page.click("#pages [data-a=page]")
        ids = page.locator("#rows [data-a=autoOne]").evaluate_all(
            "buttons => buttons.slice(0,20).map(b => Number(b.dataset.v))")
        page.click("[data-a=autoPage]")
        page.wait_for_selector(".notice:has-text('20 款')")
        assert triggers[-1] == dict(xy_only, scope="kit_ids", kit_ids=ids)
        page.click("#jobs [data-a=cancel]")
        page.wait_for_selector("#jobs article", state="hidden")
        row.locator("[data-a=autoOne]").click()
        page.wait_for_selector("#jobs article")
        assert triggers[-1] == dict(xy_only, scope="kit_ids", kit_ids=ids[:1])
        page.click("#jobs [data-a=cancel]")
        page.wait_for_selector("#jobs article", state="hidden")
        page.click("header [data-a=sync]")
        page.select_option("#auto select", "PG")
        page.click("#auto .primary")
        page.wait_for_selector("#history [data-a=cancel]")
        assert triggers[-1] == dict(mode="auto", scope="grade", grade="PG", platforms=["xianyu"])
        page.click("#history [data-a=cancel]")
        page.click("#modal [data-a=close]")
        row.locator(".actions [data-a=detail]").click()
        page.wait_for_selector("#chart .empty")
        page.click(".minor-entry summary")
        page.fill("[name=price_cny]", "125")
        page.fill("[name=seller_name]", "<img src=x onerror=alert(1)>")
        page.click("#manual button")
        page.wait_for_selector("#audit tbody small")
        assert not page.locator("#audit img").count()
        browser.close()
    assert not errors
