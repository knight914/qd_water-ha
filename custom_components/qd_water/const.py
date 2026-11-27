"""集成常量 — 青岛水务「青水管+」小程序查账单。

接口全部来自用户 2026-11-25 17:31 用 Reqable 抓的 HAR
(小程序 appid wx1b92f72b680ca1cf)，域名：
    https://swjt.qdwater.com.cn/qsgj/open-api
"""
from __future__ import annotations

from typing import Final

DOMAIN: Final[str] = "qd_water"

PLATFORMS: Final[list[str]] = ["sensor"]

BASE_URL: Final[str] = "https://swjt.qdwater.com.cn/qsgj/open-api"

# token 是 JWT，HAR 里那枚 iat 2026-11-25 17:16:40、exp 次日 05:16:40，
# 有效期正好 12 小时（43200 秒）。硬编码 token 必然在 12 小时后失效，
# 所以集成不存死 token：每次轮询先调 check-token，过期/无效就抛
# ConfigEntryAuthFailed 走 HA 原生重新认证流程，用户在 HA 里贴一枚新
# token 即可，不用重装集成。真正“永不失效”要等抓到登录换 token 的
# 接口（见 README），目前 HAR 里只有 check-token，没有登录接口。
DEFAULT_SCAN_INTERVAL: Final[int] = 21600  # 6 小时：token 12 小时，6 小时一查最迟半天内发现过期

CONF_TOKEN: Final[str] = "token"
CONF_CARD_ID: Final[str] = "card_id"  # 可选；留空自动从 /meter-cards/my 取第一张卡
CONF_SCAN_INTERVAL: Final[str] = "scan_interval"
CONF_WEBHOOK_ID: Final[str] = "webhook_id"

# Reqable 自动推 token 用的 webhook 地址：
#   http://<HA 局域网地址>:8123/api/webhook/<webhook_id>
# webhook_id 由水表卡号生成（qd_water_token_<cardId>），Reqable 脚本里
# 写死这个地址即可，不用每次改。webhook 只在局域网内可达，且收到 token
# 后会先调 check-token 并核对名下卡号，假 token 直接拒绝。
WEBHOOK_ID_PREFIX: Final[str] = "qd_water_token_"

ATTR_RAW_DATA: Final[str] = "raw_data"
ATTR_UPDATED_AT: Final[str] = "updated_at"
