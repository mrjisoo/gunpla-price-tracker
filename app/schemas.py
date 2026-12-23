from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    model_validator,
)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Kit(Model):
    slug: str = Field(min_length=1)
    code: str
    grade: Literal["RG", "MG", "PG"]
    sub_line: str = "Standard"
    edition_type: Literal["regular", "pb_limited"] = "regular"
    name_zh: str
    name_en: str = ""
    series: str = ""
    release_year: int | None = None
    msrp_jpy: PositiveInt
    msrp_note: str = ""
    search_keyword_xianyu: str
    search_keyword_pdd: str
    match_tokens: list[list[str]] | list[str] = []
    exclude_tokens: list[str] = []
    min_valid_suan: PositiveFloat | None = None
    max_valid_suan: PositiveFloat | None = None
    target_suan: PositiveFloat | None = None
    is_watchlist: bool = False
    notes: str = ""

    @model_validator(mode="after")
    def check_bounds(self) -> "Kit":
        if (
            self.min_valid_suan
            and self.max_valid_suan
            and self.min_valid_suan > self.max_valid_suan
        ):
            raise ValueError("算力下限不能高于上限")
        return self


Platform = Literal["xianyu", "pdd"]


class Listing(Model):
    title: str = ""
    price_cny: float | None = None
    seller_name: str | None = ""
    item_url: str | None = ""
    condition_tag: str | None = ""


class RawListingInput(Listing):
    platform: Platform = "xianyu"


class Settings(Model):
    schedule_time: str = Field("09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    blacklist_keywords: list[str] = [
        "定金",
        "订金",
        "尾款",
        "补款",
        "预售定金",
        "补邮",
        "补差",
        "差价",
        "专拍",
        "运费链接",
        "定金链接",
        "拍前联系",
        "求购",
        "求收",
        "诚心收",
        "诚收",
        "高价收",
        "收货",
        "回收",
        "只换不卖",
        "换物",
        "置换",
        "仅展示",
        "非卖品",
        "不卖",
        "不出售",
        "空盒",
        "单出盒",
        "仅盒子",
        "无模型",
        "纸盒",
        "单出说明书",
        "仅说明书",
        "补件",
        "杀肉",
        "散件",
        "单出板件",
        "散板件",
        "水贴",
        "铝贴",
        "金属贴",
        "蚀刻片",
        "地台",
        "支架",
        "灯组",
        "发光单元",
        "改件",
        "gk",
        "白模",
        "树脂",
        "武器包",
        "扩展包",
        "配件包",
        "特效件",
        "光翼单卖",
        "浮游炮支架",
        "龙骑兵支架",
        "单出支架",
        "单背包",
        "无主体",
        "打包出",
        "两台打包",
        "全打包",
        "无盒",
        "无说",
        "无盒说",
        "无盒无说",
        "已拼好",
        "已拼装",
        "金属骨架",
        "金属关节",
        "亚克力",
        "展示盒",
        "防尘盒",
        "收纳盒",
        "工具",
        "已拼",
        "素组",
        "成品",
        "代工",
        "喷涂",
        "上色",
        "旧化",
        "代拼",
        "二手",
        "拆袋",
        "已拆",
        "缺件",
        "断件",
        "残件",
        "尸体",
        "半成品",
        "仅剪下",
        "已组",
        "已剪",
        "渗线",
        "消光",
        "水口",
        "大班",
        "高高",
        "桃子",
        "龙桃子",
        "模心",
        "雪焰",
        "星锋",
        "星动",
        "国产",
        "祖国版",
        "翻模",
        "非万代",
        "高仿",
        "第三方",
        "摩动核",
        "藏道",
        "模寿",
        "永珍",
        "匠盟",
        "亿辉",
        "超新星",
        "模匠魂",
        "无限维度",
        "daban",
        "tt hongli",
        "ko版",
    ]
    low_cluster_band_pct: float = Field(4.0, ge=0)
    low_cluster_max_k: PositiveInt = 5
    bait_guard_enabled: bool = True
    bait_ratio: float = Field(0.72, gt=0, lt=1)
    default_metric: Literal["low_cluster", "mainstream", "min"] = "mainstream"
    buy_threshold_mode: Literal["fx_rate", "custom"] = "fx_rate"
    global_target_suan: PositiveFloat = 4.0
    pdd_client_id: str = ""
    pdd_client_secret: str = ""
    pdd_pid: str = ""
    third_party_api_base: str = "https://api-gw.onebound.cn"
    third_party_api_key: str = ""
    third_party_api_secret: str = ""
    daily_edge_enabled: bool = False
    auto_sync_on_open: bool = True
    manual_fx_rate: PositiveFloat | None = None
    account_rotation_mode: Literal["on_failure", "round_robin", "random", "parallel"] = "on_failure"
    max_concurrent_accounts: PositiveInt = Field(2, ge=1, le=10)
    account_blacklist_ttl: int = Field(300, ge=0, le=86400)
    proxy_pool: str = ""

    xianyu_wait_min: int = Field(3, strict=True, ge=3, le=3600)
    xianyu_wait_max: int = Field(30, strict=True, ge=3, le=3600)
    pdd_wait_min: int = Field(3, strict=True, ge=3, le=3600)
    pdd_wait_max: int = Field(30, strict=True, ge=3, le=3600)

    @model_validator(mode="after")
    def validate_intervals(self):
        for platform in ("xianyu", "pdd"):
            if getattr(self, platform+"_wait_min") > getattr(self, platform+"_wait_max"):
                raise ValueError("最短间隔不能大于最长间隔")
        return self
