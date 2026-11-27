"""API 客户端 — 青岛水务「青水管+」小程序后端。

全部端点、请求头、字段名都按 2026-11-25 的 HAR 原样实现：

    POST /system/auth/check-token        {}  -> {"code":0,"data":true/false}
    GET  /system/users/meter-cards/my    -> {"code":0,"data":[{cardId,cardName,cardAddress,stationCode,stationName,...}]}
    GET  /meter-card/{cardId}            -> 单张卡基本信息
    GET  /meter-card/{cardId}/details    -> 阶梯水价 price.items + perStore.deposit（预存余额）
    GET  /meter-card/{cardId}/bills?startBM=YYYYMM&endBM=YYYYMM&cid={cardId}
        -> {"code":0,"data":[{feeId,billingMonth,lastReading,reading,readWater,
            readDate,amount,lateFee,payState,payTime,details:[{piName,price,water,money}],...}]}

每月有两条账单：水费（readWater>0，details 是一档水费+排污费）和
垃圾费（readWater==0，details 只有“垃圾费”10 元）。传感器取水费那条
做本期用水/水费，垃圾费单独一个传感器，本月总费用 = 两条之和。

鉴权：请求头带 Authorization: Bearer <JWT> 和 X-MCS-AUTH-TOKEN: <同一JWT>，
另带 X-MCS-CHANNEL: 3、x-3h-account-type: mcs。JWT 不做签名校验，只
解 payload 读 exp（本地算过期时间，不发请求）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp
from aiohttp import ClientError

from .const import BASE_URL, CONF_CARD_ID, CONF_SCAN_INTERVAL, CONF_TOKEN

_LOGGER = logging.getLogger(__name__)

# 小程序在 Windows 微信里跑时的 UA（HAR 原样），服务端不校验但保持一致
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 MicroMessenger/8.0"
)
REFERER = "https://servicewechat.com/wx1b92f72b680ca1cf/9/page-frame.html"


class ApiAuthError(Exception):
    """鉴权失败：token 过期/无效（HTTP 401/403，或业务 code 非 0，或 check-token 返回 false）。"""


class ApiConnectionError(Exception):
    """网络或服务端不可达。"""


class ApiParseError(Exception):
    """响应解析失败。"""


def token_expires_at(token: str) -> datetime | None:
    """解 JWT payload 读 exp（不验签），返回带时区的过期时间；解不出返回 None。"""
    try:
        payload_b64 = token.strip().split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        exp = int(payload["exp"])
        return datetime.fromtimestamp(exp, tz=timezone.utc)
    except Exception:  # noqa: BLE001 - token 格式不对就当不知道过期时间
        return None


def _billing_month(dt: datetime) -> str:
    return f"{dt.year:04d}{dt.month:02d}"


class QdWaterClient:
    """青水管+ API 客户端（token 模式）。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        card_id: str = "",
        timeout: int = 20,
    ) -> None:
        self._session = session
        self.token = (token or "").strip()
        self.card_id = (card_id or "").strip()
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "X-MCS-AUTH-TOKEN": self.token,
            "X-MCS-CHANNEL": "3",
            "x-3h-account-type": "mcs",
            "Accept": "application/json, */*",
            "Accept-Language": "zh-Hans",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Referer": REFERER,
        }

    async def _request(
        self, method: str, path: str, params: dict[str, Any] | None = None, json_body: Any = None
    ) -> Any:
        url = f"{BASE_URL}{path}"
        # 服务端偶尔会卡住一次（首个请求 20 秒无响应，实测 4 次里出现 2 次），
        # 超时/网络异常重试一次；鉴权错和解析错不重试，直接抛。
        for attempt in (1, 2):
            try:
                async with self._session.request(
                    method, url, headers=self._headers(), params=params,
                    json=json_body, timeout=self._timeout,
                ) as resp:
                    if resp.status in (401, 403):
                        raise ApiAuthError(f"鉴权失败 status={resp.status}，token 已过期或无效")
                    if resp.status >= 400:
                        raise ApiConnectionError(f"接口返回错误 status={resp.status} ({method} {path})")
                    try:
                        body = await resp.json(content_type=None)
                    except (aiohttp.ContentTypeError, ValueError) as err:
                        text = await resp.text()
                        raise ApiParseError(f"响应非 JSON: {text[:200]}") from err
            except (asyncio.TimeoutError, ClientError) as err:
                _LOGGER.warning("青水管接口 %s %s 第 %d 次失败（%s），2 秒后重试", method, path, attempt, err)
                if attempt == 1:
                    await asyncio.sleep(2)
                    continue
                raise ApiConnectionError(f"请求失败：{err}") from err

            if isinstance(body, dict):
                code = body.get("code")
                if code is not None and code != 0:
                    raise ApiAuthError(
                        f"业务错误 code={code} msg={body.get('message') or body.get('msg')}"
                    )
                return body.get("data")
            return body
        raise ApiConnectionError(f"接口请求失败 ({method} {path})")

    async def async_check_token(self) -> bool:
        """POST /system/auth/check-token，data 为 true 表示 token 还能用。"""
        data = await self._request("POST", "/system/auth/check-token", json_body={})
        return data is True

    async def async_get_my_cards(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/system/users/meter-cards/my")
        if not isinstance(data, list):
            raise ApiParseError("meter-cards/my 返回的不是列表")
        return data

    async def async_get_card_details(self, card_id: str) -> dict[str, Any]:
        data = await self._request("GET", f"/meter-card/{card_id}/details")
        if not isinstance(data, dict):
            raise ApiParseError("details 返回的不是对象")
        return data

    async def async_get_bills(
        self, card_id: str, start_bm: str, end_bm: str
    ) -> list[dict[str, Any]]:
        data = await self._request(
            "GET", f"/meter-card/{card_id}/bills",
            params={"startBM": start_bm, "endBM": end_bm, "cid": card_id},
        )
        if not isinstance(data, list):
            raise ApiParseError("bills 返回的不是列表")
        return data

    async def async_fetch_data(self) -> dict[str, Any]:
        """拉一次完整数据，返回拍平后的最新一期账单 + 卡信息。

        流程：先 check-token（无效直接抛鉴权错，走 HA 重新认证）→
        取卡（配置了 card_id 就用它，否则取第一张）→ 并行取 details 和
        最近 12 个月账单 → 挑最新一期水费账单 + 同月垃圾费账单。
        """
        if not self.token:
            raise ApiAuthError("未配置 token")
        expires = token_expires_at(self.token)
        if expires is not None and expires <= datetime.now(timezone.utc):
            raise ApiAuthError(f"token 已过期（过期时间 {expires.astimezone(timezone(timedelta(hours=8)))}），请重新认证")

        if not await self.async_check_token():
            raise ApiAuthError("check-token 返回 false，token 已失效，请重新认证")

        card_id = self.card_id
        cards = await self.async_get_my_cards()
        if not cards:
            raise ApiParseError("名下没有水表卡")
        if not card_id:
            card_id = str(cards[0]["cardId"])
        card = next((c for c in cards if str(c.get("cardId")) == card_id), cards[0])

        now = datetime.now(timezone(timedelta(hours=8)))
        end_bm = _billing_month(now)

        details = await self.async_get_card_details(card_id)
        # 服务端不支持跨年的起始月份：startBM=202511（往前推 365 天）会返回
        # 空列表，之前因此报“最近 12 个月没有水费账单”。改成从今年 1 月
        # 开始查（和小程序自己的查法一致），查不到水费账单再往前推一年。
        bills: list[dict[str, Any]] = []
        for year in (now.year, now.year - 1):
            bills = await self.async_get_bills(card_id, f"{year}01", end_bm)
            if any(b.get("readWater") for b in bills):
                break

        water_bills = [b for b in bills if b.get("readWater")]
        if not water_bills:
            raise ApiParseError("最近 12 个月没有水费账单（readWater>0 的记录）")
        # 账单按 billingMonth 倒序，最新在前；同月可能有水费+垃圾费两条
        water_bills.sort(key=lambda b: b.get("billingMonth", 0), reverse=True)
        latest = water_bills[0]
        latest_month = latest.get("billingMonth")
        same_month = [b for b in bills if b.get("billingMonth") == latest_month]
        garbage = next((b for b in same_month if not b.get("readWater")), None)

        per_store = details.get("perStore") or {}
        price = details.get("price") or {}
        return {
            "cardId": card_id,
            "cardName": card.get("cardName") or details.get("cardName"),
            "cardAddress": card.get("cardAddress") or details.get("cardAddress"),
            "stationName": card.get("stationName") or details.get("stationName"),
            "billingMonth": latest_month,
            "reading": latest.get("reading"),
            "lastReading": latest.get("lastReading"),
            "readWater": latest.get("readWater"),
            "readDate": latest.get("readDate"),
            "waterAmount": latest.get("amount"),
            "garbageAmount": garbage.get("amount") if garbage else 0,
            "totalAmount": sum((b.get("amount") or 0) for b in same_month),
            "checkMoney": latest.get("checkMoney"),
            "lateFee": latest.get("lateFee"),
            "payState": latest.get("payState"),
            "payTime": latest.get("payTime"),
            "deposit": per_store.get("deposit"),
            "priceName": price.get("priceName"),
            "tokenExpiresAt": expires.isoformat() if expires else None,
            "bills": bills,  # 历史账单，供回填/调试
            "details": details,
            "rawBill": latest,
        }


async def async_build_client(
    session: aiohttp.ClientSession, config: dict[str, Any]
) -> QdWaterClient:
    return QdWaterClient(
        session=session,
        token=config[CONF_TOKEN],
        card_id=config.get(CONF_CARD_ID, ""),
    )
