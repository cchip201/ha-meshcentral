"""Set the integration up in a real Home Assistant with a faked server client."""
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.meshcentral.client import MeshCentralClient
from custom_components.meshcentral.coordinator import MeshCentralCoordinator

MESH = "mesh//g"


def node(nid, name, **extra):
    return {"_id": nid, "name": name, "_meshid": MESH, **extra}


def devices():
    return [
        node("node//desktop", "amtdesktop", mtype=1, conn=4, pwr=1, intelamt={"ver": "11.8.92", "state": 2}),
        node("node//laptop", "amtlaptop", mtype=1, conn=4, pwr=7, intelamt={"ver": "6.2.40", "state": 2}),
        node("node//gone", "gonebox", mtype=1, conn=0, pwr=0, intelamt={"state": 2}),
        node("node//off", "offbox", mtype=1, conn=4, pwr=6, intelamt={"state": 2}),
        node("node//pc", "agentpc", mtype=2, conn=1, pwr=1, agent={"id": 4}, wsc={}),
        node("node//both", "agentamt", mtype=2, conn=5, pwr=1, agent={"id": 4}, intelamt={"ver": "12.0"}),
    ]


async def setup(hass, options=None):
    entry = MockConfigEntry(
        domain="meshcentral",
        data={"host": "mc.test", "port": 443, "username": "u", "password": "p", "use_ssl": True},
        options=options or {},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
def server():
    power, wol = AsyncMock(return_value=True), AsyncMock(return_value="Used 1 device(s)")
    with patch.multiple(
        MeshCentralClient,
        login=AsyncMock(return_value=True),
        get_devices=AsyncMock(side_effect=lambda: devices()),
        get_device_groups=AsyncMock(return_value=[{"_id": MESH, "name": "OoB"}]),
        get_users=AsyncMock(return_value=[]),
        get_installed_server_version=AsyncMock(return_value=None),
        get_server_version_tags=AsyncMock(return_value=None),
        get_sysinfo=AsyncMock(return_value=None),
        send_power_action=power,
        send_wol=wol,
    ), patch.object(MeshCentralCoordinator, "_listen_for_events", AsyncMock()):
        yield power, wol


def buttons(hass, entry, nid):
    reg = er.async_get(hass)
    return {
        e.unique_id.removeprefix(f"mc_{nid}_"): e.entity_id
        for e in er.async_entries_for_config_entry(reg, entry.entry_id)
        if e.domain == "button" and e.unique_id.startswith(f"mc_{nid}_")
    }


async def press(hass, entity_id):
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)


async def test_agentless_amt_gets_the_amt_buttons_and_keeps_wol(hass, server):
    entry = await setup(hass)
    for nid, name in (("node//desktop", "amtdesktop"), ("node//laptop", "amtlaptop"), ("node//gone", "gonebox")):
        assert buttons(hass, entry, nid) == {
            "amt_power_on": f"button.{name}_power_on",
            "amt_power_off": f"button.{name}_power_off",
            "amt_reset": f"button.{name}_reset",
            "amt_reset_bios": f"button.{name}_reset_to_bios",
            "wol": f"button.{name}_wake_on_lan",
        }


async def test_nodes_with_an_agent_are_unchanged(hass, server):
    entry = await setup(hass)
    assert set(buttons(hass, entry, "node//pc")) == {"reboot", "shutdown", "wol", "sleep", "hibernate"}
    assert set(buttons(hass, entry, "node//both")) == {"reboot", "shutdown", "wol"}
    power, wol = server
    ids = buttons(hass, entry, "node//pc")
    for key in ("reboot", "shutdown", "sleep", "hibernate"):
        await press(hass, ids[key])
    assert [c.args for c in power.await_args_list] == [("node//pc", a) for a in (3, 2, 4, 5)]
    await press(hass, ids["wol"])
    wol.assert_awaited_once_with("node//pc")


async def test_amt_buttons_send_amt_action_types(hass, server):
    entry = await setup(hass)
    power, wol = server
    ids = buttons(hass, entry, "node//desktop")
    for key in ("amt_power_on", "amt_power_off", "amt_reset", "amt_reset_bios"):
        await press(hass, ids[key])
    assert [c.args for c in power.await_args_list] == [("node//desktop", a) for a in (302, 308, 310, 312)]
    wol.assert_not_awaited()
    await press(hass, ids["wol"])
    wol.assert_awaited_once_with("node//desktop")


async def test_amt_buttons_unavailable_without_an_amt_connection(hass, server):
    await setup(hass)
    for suffix in ("power_on", "power_off", "reset", "reset_to_bios"):
        # not connected, and connected but never logged in by the AMT manager
        assert hass.states.get(f"button.gonebox_{suffix}").state == "unavailable"
        assert hass.states.get(f"button.amtlaptop_{suffix}").state == "unavailable"
        # managed and powered on, managed and powered off
        assert hass.states.get(f"button.amtdesktop_{suffix}").state != "unavailable"
        assert hass.states.get(f"button.offbox_{suffix}").state != "unavailable"
    power, _ = server
    await press(hass, "button.gonebox_power_off")
    await press(hass, "button.amtlaptop_power_off")
    power.assert_not_awaited()


async def test_category_filter_covers_the_amt_buttons(hass, server):
    entry = await setup(hass, {"entity_categories": ["status"]})
    reg = er.async_get(hass)
    assert not [e for e in er.async_entries_for_config_entry(reg, entry.entry_id) if e.domain == "button"]


async def test_filtering_out_power_control_removes_existing_amt_buttons(hass, server):
    entry = await setup(hass)
    assert buttons(hass, entry, "node//desktop")
    hass.config_entries.async_update_entry(entry, options={"entity_categories": ["status"]})
    await hass.async_block_till_done()
    assert buttons(hass, entry, "node//desktop") == {}


async def test_amt_version_attribute(hass, server):
    await setup(hass)
    assert hass.states.get("binary_sensor.amtdesktop_online").attributes["amt_version"] == "11.8.92"
    assert hass.states.get("binary_sensor.amtlaptop_online").attributes["amt_version"] == "6.2.40"
    assert "amt_version" not in hass.states.get("binary_sensor.gonebox_online").attributes
    assert "amt_version" not in hass.states.get("binary_sensor.agentpc_online").attributes
    assert hass.states.get("sensor.amtdesktop_power_state").state == "on"
