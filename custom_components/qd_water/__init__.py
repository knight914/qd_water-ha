"""青岛水务「青水管+」查账单集成入口。

v1.1 新增：
- webhook 自动收 token：Reqable 脚本在 Windows 上看到小程序的新 token
  就 POST 到 HA 的 webhook，集成校验通过后自动换 token、重载，不用手动抓包。
  webhook 只在局域网内可达，且收到 token 后会先调 check-token 并核对
  名下水表卡号，假 token 直接拒绝。
- token 过期后保留上次账单（见 coordinator），不再让传感器变不可用。

v1.1.2 修复：
- webhook 改在集成级（async_setup）注册：以前只在 async_setup_entry 里、
  首次刷新成功后才注册，token 一过期条目就建不起来，webhook 跟着没了，
  Reqable 再推也收不到（HA 对未注册的 webhook 也回 200，外面根本看不出
  区别），卡片一直停在“重新配置”。现在 webhook 终身有效，条目建失败
  也不注销；收到新 token 就更新条目并重载，条目自己恢复。
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.components import webhook as webhook_comp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import QdWaterClient, async_build_client, token_expires_at
from .const import (
    CONF_CARD_ID,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_WEBHOOK_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PLATFORMS,
    WEBHOOK_ID_PREFIX,
)
from .coordinator import QdWaterCoordinator

_LOGGER = logging.getLogger(__name__)

type QdWaterConfigEntry = ConfigEntry[QdWaterCoordinator]


async def _handle_token_webhook(
    hass: HomeAssistant, webhook_id: str, request
) -> Any:
    """Reqable 自动推 token 的接收端：POST {"token": "<新 JWT>"}。

    校验三步，缺一不可：JWT 格式对、没过期、check-token 通过且名下
    有配置的这张水表卡。通过后更新配置条目并重载，传感器自动出新数据。
    """
    from aiohttp import web

    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"ok": False, "error": "body 不是 JSON"}, status=400)
    token = str(body.get("token") or "").strip()
    if token.count(".") != 2 or token_expires_at(token) is None:
        return web.json_response({"ok": False, "error": "token 格式不对"}, status=400)

    entries = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.data.get(CONF_WEBHOOK_ID) == webhook_id
    ]
    if not entries:
        return web.json_response({"ok": False, "error": "webhook 未对应任何集成条目"}, status=404)
    entry = entries[0]
    card_id = str(entry.data.get(CONF_CARD_ID) or "")

    session = async_get_clientsession(hass)
    client = QdWaterClient(session, token, card_id)
    try:
        if not await client.async_check_token():
            return web.json_response({"ok": False, "error": "check-token 未通过"}, status=401)
        cards = await client.async_get_my_cards()
    except Exception as err:  # noqa: BLE001 - 校验失败一律拒绝，不重载
        _LOGGER.warning("webhook 收到的 token 校验失败：%s", err)
        return web.json_response({"ok": False, "error": "token 校验失败"}, status=401)
    if card_id and not any(str(c.get("cardId")) == card_id for c in cards):
        return web.json_response({"ok": False, "error": "token 名下没有这张水表卡"}, status=403)

    if token == entry.data.get(CONF_TOKEN):
        return web.json_response({"ok": True, "changed": False})
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_TOKEN: token}
    )
    _LOGGER.info("webhook 收到新 token，已更新并重载青岛水务集成")
    hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
    return web.json_response({"ok": True, "changed": True})


def _register_token_webhook(hass: HomeAssistant, webhook_id: str) -> None:
    """注册 token webhook；已注册过就跳过（重复注册会抛 ValueError）。"""
    try:
        webhook_comp.async_register(
            hass, DOMAIN, "青岛水务 token 自动更新", webhook_id,
            lambda h, wid, req: _handle_token_webhook(h, wid, req),
        )
    except ValueError:
        pass


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """集成级初始化：给已有条目注册 token webhook。

    放在这里注册，条目建不起来（token 过期）时 webhook 也还在，
    Reqable 推来的新 token 才能救活条目。条目删掉后 webhook 会多留
    一会儿，但 handler 查不到对应条目会直接回 404，不做任何事。
    """
    for entry in hass.config_entries.async_entries(DOMAIN):
        webhook_id = (entry.data or {}).get(CONF_WEBHOOK_ID)
        if webhook_id:
            _register_token_webhook(hass, webhook_id)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: QdWaterConfigEntry) -> bool:
    """设置 config entry。"""

    def _cfg(key: str, default: Any = None) -> Any:
        return entry.options.get(key, entry.data.get(key, default))

    config: dict[str, Any] = {
        CONF_TOKEN: _cfg(CONF_TOKEN),
        CONF_CARD_ID: _cfg(CONF_CARD_ID, ""),
        CONF_SCAN_INTERVAL: _cfg(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    }

    # 先注册 webhook（已有就跳过），再做首次刷新：刷新失败抛错时
    # HA 会跑掉 on_unload 回调，但 webhook 是集成级注册的，不受影响。
    # webhook_id 由水表卡号生成，老条目没有就现补一个。
    webhook_id = entry.data.get(CONF_WEBHOOK_ID) or (
        WEBHOOK_ID_PREFIX + str(config.get(CONF_CARD_ID) or "")
    )
    if webhook_id != WEBHOOK_ID_PREFIX:
        if entry.data.get(CONF_WEBHOOK_ID) != webhook_id:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_WEBHOOK_ID: webhook_id}
            )
        _register_token_webhook(hass, webhook_id)

    session = async_get_clientsession(hass)
    client = await async_build_client(session, config)

    coordinator = QdWaterCoordinator(
        hass=hass,
        client=client,
        update_interval=timedelta(
            seconds=int(config.get(CONF_SCAN_INTERVAL) or DEFAULT_SCAN_INTERVAL)
        ),
    )

    await coordinator.async_config_entry_first_refresh()

    # 新条目且配置里没卡号：刷新成功后用返回的数据补 webhook_id。
    if not entry.data.get(CONF_WEBHOOK_ID):
        card_id = str(coordinator.current_data.get("cardId") or "")
        if card_id:
            webhook_id = WEBHOOK_ID_PREFIX + card_id
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_WEBHOOK_ID: webhook_id}
            )
            _register_token_webhook(hass, webhook_id)
            _LOGGER.info("青岛水务 token 自动更新 webhook 已注册：/api/webhook/%s", webhook_id)

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_reload_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """卸载 config entry。"""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_reload_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """配置变更时重载。"""
    await hass.config_entries.async_reload(entry.entry_id)
