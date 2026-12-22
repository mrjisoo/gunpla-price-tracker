import json

from app.db import SEED_PATH
from app.services import catalog_service as catalog
from app.services.pricing_engine import title_error


def _seed_by_slug() -> dict[str, dict]:
    return {k["slug"]: k for k in json.loads(SEED_PATH.read_text(encoding="utf-8"))}


def test_search_term_shortens_long_and_noisy_keywords():
    seed = _seed_by_slug()

    ex_s_tf = seed["mg-msa-0011-ext-ex-s-gundam-msa-0011-s-gundam-task-force-ver"]
    t_ex_s = catalog.search_term(ex_s_tf, "xianyu")
    assert "/" not in t_ex_s and "MSA-0011" not in t_ex_s and "α" not in t_ex_s
    assert "Ex-S" in t_ex_s and len(t_ex_s) <= 24

    nf_freedom = seed["mg-gundam-next-future-limited-freedom-gundam-ver-2-0-real-type-color-ver"]
    t_freedom = catalog.search_term(nf_freedom, "xianyu")
    assert "Next Future" not in t_freedom and "Ver." not in t_freedom
    assert "自由" in t_freedom and "2.0" in t_freedom and "真实配色" in t_freedom

    astraea = seed["mg-gny-001-gundam-astraea-proto-gn-twin-broad-blade"]
    t_astraea = catalog.search_term(astraea, "xianyu")
    assert "+" not in t_astraea and "Twin Broad Blade" not in t_astraea
    assert "正义女神" in t_astraea

    # PDD adds 万代 prefix while keeping shortened body.
    assert catalog.search_term(astraea, "pdd").startswith("万代 MG ")

    # Short clean keywords and Ver.GFT / Chinese core subjects are preserved.
    assert catalog.search_term(seed["mg-gundam-x"], "xianyu") == "MG 高达X"
    assert "Ver.GFT" in catalog.search_term(seed["rg-rx-78-2-gundam-ver-gft"], "xianyu")
    banshee_box = seed["rg-rx-0-n-unicorn-gundam-02-banshee-norn-premium-unicorn-mode-box"]
    assert "报丧女妖" in catalog.search_term(banshee_box, "xianyu")

    # Existing shortcut and custom override remain intact.
    qan_t = seed["mg-00-qan-t"]
    assert catalog.search_term(qan_t, "xianyu") == "MG 00Q"
    custom = dict(qan_t, search_keyword_xianyu="我自定义的词")
    assert catalog.search_term(custom, "xianyu") == "我自定义的词"


def test_real_seller_titles_match_target_kits():
    seed = _seed_by_slug()
    cases = [
        ("mg-gny-001-gundam-astraea-proto-gn-twin-broad-blade", "全新未拆 万代 MG 1/100 正义女神高达+Proto GN Twin Broad Blade PB限定"),
        ("mg-gundam-next-future-limited-freedom-gundam-ver-2-0-real-type-color-ver", "万代MG 自由高达Ver.2.0 大河原邦男真实配色 全新未拆封"),
        ("mg-crossbone-gundam-x1-ka", "万代MG 1/100 海盗高达X1 Ver.Ka卡版拼装模型 全新未拆"),
        ("mg-rgm-79gs-gm-command-space", "万代 MG 1/100 吉姆指挥官 宇宙战 全新未拆"),
        ("mg-f90n-gundam-f90-n-type", "万代MG F90N全新未拆 不议价"),
        ("mg-providence-gundam-special-coating", "MG 1/100 天帝高达 神意高达 PB限定 特别电镀版 全新未拼"),
        ("mg-perfect-strike-gundam-special-coating-ver", "全新 mg电镀完美强袭 包邮"),
        ("mg-advanced-hazel-tr-1", "万代mg进阶型海兹尔 全新未拼"),
        ("mg-advanced-hazel-tr-1", "全新包邮万代mg海兹尔进阶型"),
        ("mg-build-strike-full-package", "万代 MG 全装备创制强袭高达 拼装模型 全新未拼装"),
        ("mg-gundam-ex-impulse", "全新未拆 万代PB限定 MG 1/100 EX脉冲高达"),
        ("mg-ppgn-001-gundam-amazing-exia", "万代 PB限定 MG 惊异能天使 全新未拼装"),
        ("mg-char-gelgoog-2-0", "万代MG夏亚专用红勇士2.0 全新未拆现货包邮"),
        ("mg-char-z-gok", "万代 mg夏亚红魔蟹全新未拆好盒包邮"),
        ("mg-ground-type", "万代 mg 陆战型高达 未拼未拆封"),
        ("mg-00-seven-sword-g", "万代MG 1/100 00高达七剑 SEVEN SWORD/G 全新未拆"),
        ("mg-00-xn-raiser", "万代MG 1/100 00高达 XN Raiser 全新未拆"),
        ("mg-barbatos-ecopla-neon-blue", "万代 MG 巴巴托斯高达 霓虹蓝 再生环保材料 限定 全新未拆"),
    ]
    for slug, title in cases:
        kit = seed[slug]
        assert title_error(kit, title, title) == "", (slug, title)


def test_cross_kit_and_variant_guards():
    seed = _seed_by_slug()

    freedom = seed["mg-freedom-2-0"]
    assert title_error(freedom, "MG 强袭自由 2.0", "MG 强袭自由 2.0")
    assert title_error(freedom, "RG 自由2.0", "RG 自由2.0")
    assert title_error(freedom, "MG 自由2.0 彩透", "MG 自由2.0 彩透")

    zaku_i = seed["mg-zaku-i"]
    assert title_error(zaku_i, "MG 扎古II 全新未拆", "MG 扎古II 全新未拆")

    # Generic stems must not bleed across unrelated kits.
    for slug, wrong_title in [
        ("mg-destiny", "MG 报丧女妖命运女神 全新未拆"),
        ("mg-buster", "MG 暴风使者 全新未拆"),
        ("mg-full-armor", "MG 全装甲独角兽 全新未拆"),
    ]:
        if slug in seed:
            assert title_error(seed[slug], wrong_title, wrong_title), (slug, wrong_title)

    # Ecopla neon blue requires both 环保 and 霓虹.
    neon = seed["mg-barbatos-ecopla-neon-blue"]
    assert title_error(neon, "万代 MG 巴巴托斯 全新未拆", "万代 MG 巴巴托斯 全新未拆")
    assert title_error(neon, "万代 MG 巴巴托斯 环保黑 全新未拆", "万代 MG 巴巴托斯 环保黑 全新未拆")


def test_seed_self_match_no_regression():
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    self_fails = []
    for k in data:
        for field in ("name_zh", "name_en", "search_keyword_xianyu", "search_keyword_pdd"):
            if title_error(k, k[field], k[field]):
                self_fails.append((k["slug"], field))
        for p in ("xianyu", "pdd"):
            orig = k[f"search_keyword_{p}"]
            short = catalog.search_term(k, p)
            assert short.strip(), (k["slug"], p)
            for bad_ch in ("/", "+", "(", "[", "α"):
                assert bad_ch not in short, (k["slug"], p, short)
            if any("\u4e00" <= ch <= "\u9fff" for ch in orig) and k["slug"] not in {"mg-00-qan-t", "mg-00-xn-raiser"}:
                assert any("\u4e00" <= ch <= "\u9fff" for ch in short), (k["slug"], p, orig, short)
    # Only the pre-existing mg-ex-s exclude-token conflict may fail self-match.
    assert {slug for slug, _ in self_fails} <= {"mg-ex-s"}
