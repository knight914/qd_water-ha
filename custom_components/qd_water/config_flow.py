"""配置流程 — 青岛水务「青水管+」。

首次添加：只填 token（从 Reqable / 小程序抓包里 X-MCS-AUTH-TOKEN 那枚
JWT，原样粘贴），card_id 留空自动取用户名下第一张水表卡。
token 过期后 HA 会自动弹出“重新认证”，在这里贴新 token 即可。
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

from .api import ApiAuthError, ApiParseError, QdWaterClient, token_expires_at
from .const import (
    CONF_CARD_ID,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_WEBHOOK_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    WEBHOOK_ID_PREFIX,
)


class QdWaterConfigFlow(ConfigFlow, domain=DOMAIN):
    """处理用户驱动的配置流程。"""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """用户首次添加集成：先校验 token 能不能用，再建条目。"""
        errors: dict[str, str] = {}

        if user_input is not None:
            token = (user_input.get(CONF_TOKEN) or "").strip()
            if not token:
                errors["base"] = "empty_token"
            elif token_expires_at(token) is None and token.count(".") != 2:
                errors["base"] = "invalid_token"
            else:
                session = async_get_clientsession(self.hass)
                client = QdWaterClient(
                    session, token, user_input.get(CONF_CARD_ID, "")
                )
                try:
                    data = await client.async_fetch_data()
                except ApiAuthError:
                    errors["base"] = "invalid_auth"
                except ApiParseError as err:
                    # 数据问题单独报，别再伪装成“无法连接”
                    _LOGGER.exception("青岛水务接口数据解析失败：%s", err)
                    errors["base"] = "no_data"
                except Exception:  # noqa: BLE001 - 连接失败报连接错，但要留日志
                    _LOGGER.exception("青岛水务集成校验失败")
                    errors["base"] = "cannot_connect"
                else:
                    card_id = str(data["cardId"])
                    await self.async_set_unique_id(card_id)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"青岛水务 {card_id}",
                        data={
                            CONF_TOKEN: token,
                            CONF_CARD_ID: card_id,
                            CONF_SCAN_INTERVAL: user_input.get(
                                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                            ),
                            # webhook 地址由卡号定死，Reqable 脚本里直接写这个地址
                            CONF_WEBHOOK_ID: WEBHOOK_ID_PREFIX + card_id,
                        },
                    )

        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TOKEN): str,
                    vol.Optional(CONF_CARD_ID, default=""): str,
                    vol.Optional(
                        CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                    ): vol.All(int, vol.Range(min=3600)),
                }
            ),
            description_placeholders={
                "token_help": "从青水管+小程序抓包里取 X-MCS-AUTH-TOKEN（JWT，有效期 12 小时）"
            },
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """token 失效后 HA 自动触发的重新认证：只换 token。"""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """重新认证表单。"""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = (user_input.get(CONF_TOKEN) or "").strip()
            session = async_get_clientsession(self.hass)
            client = QdWaterClient(session, token)
            try:
                await client.async_fetch_data()
            except ApiAuthError:
                errors["base"] = "invalid_auth"
            except ApiParseError as err:
                _LOGGER.exception("青岛水务接口数据解析失败：%s", err)
                errors["base"] = "no_data"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("青岛水务集成重新认证失败")
                errors["base"] = "cannot_connect"
            else:
                reauth_entry = self._get_reauth_entry()
                return self.async_update_reload_and_abort(
                    reauth_entry, data_updates={CONF_TOKEN: token}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            errors=errors,
            data_schema=vol.Schema({vol.Required(CONF_TOKEN): str}),
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: QdWaterConfigEntry,
    ) -> QdWaterOptionsFlow:
        return QdWaterOptionsFlow(config_entry)


class QdWaterOptionsFlow:
    """选项流程：换 token / 改水表卡 / 改轮询间隔，不用重装。"""

    def __init__(self, config_entry: QdWaterConfigEntry) -> None:
        self._config_entry = config_entry

    def _current(self, key: str, default: Any = None) -> Any:
        return self._config_entry.options.get(
            key, self._config_entry.data.get(key, default)
        )

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """选项首步。"""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TOKEN, default=self._current(CONF_TOKEN, "")): str,
                    vol.Optional(
                        CONF_CARD_ID, default=self._current(CONF_CARD_ID, "")
                    ): str,
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=self._current(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                    ): vol.All(int, vol.Range(min=3600)),
                }
            ),
        )
