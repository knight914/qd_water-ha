"""传感器平台 — 青水管+ 查账单。

数据来自 coordinator 的拍平字典（见 api.py async_fetch_data）：
最新一期水费账单（readWater>0）+ 同月垃圾费 + details 的预存余额。

缴费状态说明：HAR 里全部账单 payState=1 且都有 payTime，
所以 1 映射为“已缴费”，0 为“未缴费”；这是按已验证样本推断的，
若以后出现未缴费账单，payState 原值会显示在属性里以便核对。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import QdWaterCoordinator
from .entity import QdWaterEntity

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class SensorFieldDef:
    key: str
    name: str
    icon: str | None = None
    device_class: SensorDeviceClass | None = None
    unit: str | None = None
    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT


FIELD_DEFINITIONS: tuple[SensorFieldDef, ...] = (
    # 水表读数是累计值（只增不减）→ total_increasing；本期用水量是当期
    # 的用量（每两个月重置）→ 不设 state_class；金额类同理不设。
    SensorFieldDef("readWater", "本期用水量", "mdi:water",
                   SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS, None),
    SensorFieldDef("reading", "本期水表读数", "mdi:counter",
                   SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS,
                   SensorStateClass.TOTAL_INCREASING),
    SensorFieldDef("lastReading", "上期水表读数", "mdi:counter",
                   SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS,
                   SensorStateClass.TOTAL_INCREASING),
    SensorFieldDef("waterAmount", "本期水费", "mdi:currency-cny",
                   SensorDeviceClass.MONETARY, "CNY", None),
    SensorFieldDef("garbageAmount", "本月垃圾费", "mdi:trash-can",
                   SensorDeviceClass.MONETARY, "CNY", None),
    SensorFieldDef("totalAmount", "本月账单总额", "mdi:receipt",
                   SensorDeviceClass.MONETARY, "CNY", None),
    SensorFieldDef("deposit", "账户预存余额", "mdi:wallet",
                   SensorDeviceClass.MONETARY, "CNY", None),
    SensorFieldDef("lateFee", "滞纳金", "mdi:alert-circle",
                   SensorDeviceClass.MONETARY, "CNY", None),
    SensorFieldDef("billingMonth", "账期", "mdi:calendar", None, None, None),
    SensorFieldDef("readDate", "抄表时间", "mdi:clock", None, None, None),
    SensorFieldDef("payState", "缴费状态", "mdi:check-circle", None, None, None),
    SensorFieldDef("payTime", "缴费时间", "mdi:cash-clock", None, None, None),
    SensorFieldDef("cardName", "用户姓名", "mdi:account", None, None, None),
    SensorFieldDef("cardAddress", "用户地址", "mdi:map-marker", None, None, None),
    SensorFieldDef("tokenExpiresAt", "Token 过期时间", "mdi:key-clock",
                   SensorDeviceClass.TIMESTAMP, None, None),
)

PAY_STATE_MAP = {0: "未缴费", 1: "已缴费", 2: "部分缴费"}


def _format_billing_month(value: Any) -> str | None:
    if value is None:
        return None
    v = str(value).strip()
    if len(v) == 6 and v.isdigit():
        return f"{v[:4]}-{v[4:]}"
    return v


def _format_iso_datetime(value: Any) -> str | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value


def _raw_value(record: dict[str, Any], field_key: str) -> Any:
    value = record.get(field_key)
    if value is None:
        return None
    if field_key == "payState" and isinstance(value, int):
        return PAY_STATE_MAP.get(value, f"未知({value})")
    if field_key == "billingMonth":
        return _format_billing_month(value)
    if field_key in ("readDate", "payTime"):
        return _format_iso_datetime(value)
    if field_key == "tokenExpiresAt":
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return value


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """sensor 平台 setup。"""
    coordinator: QdWaterCoordinator = entry.runtime_data
    async_add_entities(
        [QdWaterSensor(coordinator, entry, field) for field in FIELD_DEFINITIONS]
    )


class QdWaterSensor(QdWaterEntity, SensorEntity):
    """单个字段对应的 sensor 实体。"""

    def __init__(
        self,
        coordinator: QdWaterCoordinator,
        config_entry: ConfigEntry,
        field: SensorFieldDef,
    ) -> None:
        super().__init__(coordinator, config_entry, field.key)
        self._field = field
        self._attr_name = field.name
        self._attr_icon = field.icon
        self._attr_device_class = field.device_class
        self._attr_native_unit_of_measurement = field.unit
        self._attr_state_class = field.state_class

    @property
    def native_value(self) -> Any:
        return _raw_value(self.coordinator.current_data, self._field.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """附带账期、水价、站点等信息，方便在卡片里直接看。"""
        data = self.coordinator.current_data
        attrs: dict[str, Any] = {
            "card_id": data.get("cardId"),
            "station": data.get("stationName"),
            "billing_month": _format_billing_month(data.get("billingMonth")),
            "price_name": data.get("priceName"),
            # token 过期后数据是上次的旧数据，这里标出来，免得误以为是新的
            "token_expired": self.coordinator.token_expired,
        }
        if self._field.key == "tokenExpiresAt":
            webhook_id = self._config_entry.data.get("webhook_id")
            if webhook_id:
                attrs["token_auto_update_url"] = f"/api/webhook/{webhook_id}"
        if self._field.key == "payState":
            attrs["pay_state_raw"] = data.get("payState")
        if self._field.key == "readWater":
            bill = data.get("rawBill") or {}
            attrs["details"] = [
                f"{d.get('piName')}: {d.get('water')}m³ × {d.get('price')}元 = {d.get('money')}元"
                for d in bill.get("details", [])
            ]
        return {k: v for k, v in attrs.items() if v not in (None, "", [])}
