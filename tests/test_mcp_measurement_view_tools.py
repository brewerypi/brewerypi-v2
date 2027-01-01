"""Tests for the measurement view tools."""

import asyncio

import pytest
from fastmcp import Client, FastMCP
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from brewerypi import mcp_server
from brewerypi.database import Base
from brewerypi.identity import CurrentUser, signed_in_as
from brewerypi.models import Enterprise, Site
from brewerypi.services import (
    create_element_template,
    create_event_frame_attribute_template,
    create_event_frame_template,
    create_membership,
    create_user,
)


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    """Two companies, each with a Fermentation measuring Gravity and pH."""
    engine = create_engine(f"sqlite:///{tmp_path / 'views.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    ids, people = {}, {}
    with factory() as s:
        for key in ("mine", "theirs"):
            site = Site(
                abbreviation="S", name="Site", timezone="UTC",
                enterprise=Enterprise(abbreviation=key[:3], name=key),
            )
            s.add(site)
            s.flush()
            kind = create_element_template(s, site.id, "Fermenter")
            ferm = create_event_frame_template(s, kind.id, "Fermentation")
            ids[key] = ferm.id
            for name in ("Gravity", "pH"):
                ids[f"{key}_{name}"] = create_event_frame_attribute_template(
                    s, ferm.id, name
                ).id
            for role in ("operator", "admin"):
                user = create_user(s, f"{role}@{key}.com")
                create_membership(s, user.id, site.enterprise_id, role)
                s.flush()
                s.refresh(user)
                people[f"{key}_{role}"] = CurrentUser.from_user(user)
        s.commit()
    monkeypatch.setattr(mcp_server, "_Session", factory)
    return ids, people


def test_create_list_update_and_delete(seeded):
    ids, _ = seeded
    view = mcp_server.create_measurement_view(
        ids["mine"], "Daily checks", [ids["mine_Gravity"]], is_default=True
    )
    assert view["measurements"] == [
        {"id": ids["mine_Gravity"], "name": "Gravity"}
    ]
    assert view["is_default"] is True
    assert mcp_server.list_measurement_views(ids["mine"]) == [view]
    assert mcp_server.list_measurement_views(ids["theirs"]) == []
    changed = mcp_server.update_measurement_view(
        view["id"], name="Lab", measurement_ids=[ids["mine_pH"]],
        is_default=False,
    )
    assert (changed["name"], changed["is_default"]) == ("Lab", False)
    assert [m["name"] for m in changed["measurements"]] == ["pH"]
    preview = mcp_server.delete_measurement_view(view["id"])
    assert preview["confirm_required"] is True
    assert mcp_server.delete_measurement_view(view["id"], confirm=True) == {
        "deleted": view["id"]
    }
    assert mcp_server.list_measurement_views() == []


def test_broken_rules_are_errors(seeded):
    ids, _ = seeded
    assert "always offered" in mcp_server.create_measurement_view(
        ids["mine"], "All", [ids["mine_Gravity"]]
    )["error"]
    assert "error" in mcp_server.update_measurement_view(999, name="X")
    assert "error" in mcp_server.delete_measurement_view(999)


def test_operators_read_views_and_admins_write_them(seeded):
    ids, people = seeded
    arguments = (ids["mine"], "Daily checks", [ids["mine_Gravity"]])
    with signed_in_as(people["mine_operator"]):
        assert "not an administrator" in (
            mcp_server.create_measurement_view(*arguments)["error"]
        )
    with signed_in_as(people["mine_admin"]):
        view = mcp_server.create_measurement_view(*arguments)
        assert "error" not in view
        # a measurement of another company's is not even named
        refused = mcp_server.update_measurement_view(
            view["id"], measurement_ids=[ids["theirs_Gravity"]]
        )
        assert refused["error"].startswith("no event frame attribute")
    with signed_in_as(people["mine_operator"]):
        assert mcp_server.list_measurement_views() == [view]
        for refused in (
            mcp_server.update_measurement_view(view["id"], name="X"),
            mcp_server.delete_measurement_view(view["id"], confirm=True),
        ):
            assert "not an administrator" in refused["error"]
    with signed_in_as(people["theirs_admin"]):
        assert mcp_server.list_measurement_views() == []
        hidden = mcp_server.delete_measurement_view(view["id"], confirm=True)
        assert hidden["error"] == (
            f"no measurement view with id {view['id']}"
        )


def test_tiers():
    async def names(server):
        async with Client(server) as c:
            return {t.name for t in await c.list_tools()}

    config = FastMCP("t")
    mcp_server._register_config_tools(config)
    writes = {
        f"{verb}_measurement_view" for verb in ("create", "update", "delete")
    }
    operator = asyncio.run(names(mcp_server.mcp))
    assert "list_measurement_views" in operator
    assert not writes & operator
    assert writes <= asyncio.run(names(config))
