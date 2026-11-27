"""数据更新协调器 — 青水管+ 查账单。

鉴权失败时抛 ConfigEntryAuthFailed：HA 会把集成标成“需要重新认证”，
用户在集成页面贴一枚新 token 即可恢复，不用重装、不用丢实体。
其他失败抛 UpdateFailed：实体保持上次的值并显示不可用，数据不丢。
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ApiAuthError, ApiConnectionError, ApiParseError, QdWaterClient
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


class QdWaterCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """负责周期性拉取并暴露青水管+账单数据。"""

    def __init__(
        self,
        hass: HomeAssistant,
        client: QdWaterClient,
        update_interval: timedelta | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=update_interval or timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self._client = client
        self.token_expired: bool = False

    @property
    def current_data(self) -> dict[str, Any]:
        """返回最新一期拍平后的账单数据。"""
        return self.data or {}

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self._client.async_fetch_data()
        except ApiAuthError as err:
            # token 过期是常态（12 小时），不是故障：账单两个月才出一期，
            # 上次的数据继续显示，只标记过期，等 Reqable 自动推新 token
            # 或用户手动重新认证。第一次还没有数据时才走重新认证流程。
            self.token_expired = True
            if self.data is not None:
                _LOGGER.warning("青水管 token 已过期，保留上次账单数据：%s", err)
                return self.data
            raise ConfigEntryAuthFailed(f"青水管 token 失效：{err}") from err
        except (ApiConnectionError, ApiParseError) as err:
            raise UpdateFailed(f"青水管接口数据获取失败：{err}") from err
        self.token_expired = False
        return data
