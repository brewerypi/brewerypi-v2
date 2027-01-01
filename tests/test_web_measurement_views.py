"""Tests for measurement views: on a batch's page, and setting them up."""

import pytest
from sqlalchemy import select

from brewerypi.models import EventFrameAttributeTemplate, Site
from brewerypi.services import (
    close_event_frame,
    create_event_frame_attribute_template,
    create_measurement_view,
    create_membership,
    create_user,
    delete_measurement_view,
    list_measurement_views,
    update_measurement_view,
    view_measurements,
)
from tests.test_web_batches import (  # noqa: F401
    _at,
    _client,
    _token,
    _two_measurement_batch,
    _values,
    client,
    world,
)


@pytest.fixture
def batch(world):  # noqa: F811
    """FV09's running batch, measuring Gravity and Temperature, a view of
    each, and no default."""
    factory, ids = world
    batch_id, gravity, temperature = _two_measurement_batch(factory, ids)
    with factory() as s:
        measured = {
            t.name: t.id
            for t in s.scalars(select(EventFrameAttributeTemplate))
            if t.event_frame_template_id == ids["fermentation"]
        }
        views = {
            name: create_measurement_view(
                s, ids["fermentation"], name, [measured[only]]
            ).id
            for name, only in (
                ("Daily checks", "Gravity"), ("Cooling", "Temperature")
            )
        }
        s.commit()
    return {
        "id": batch_id, "url": f"/batches/{batch_id}",
        "gravity": gravity, "temperature": temperature,
        "daily": views["Daily checks"], "cooling": views["Cooling"],
        "measured": measured,
    }


@pytest.fixture
def admin(world):  # noqa: F811
    factory, ids = world
    with factory() as s:
        ann = create_user(s, "ann@brewery.com")
        create_membership(
            s, ann.id, s.get(Site, ids["spr"]).enterprise_id, "admin"
        )
        s.commit()
    return _client(factory, "ann@brewery.com")


def _change(factory, view_id, **changes):
    with factory() as s:
        update_measurement_view(s, view_id, **changes)
        s.commit()


def _shown(page: str, batch) -> set[str]:
    """Which of the two measurements have a box."""
    return {
        name
        for name in ("gravity", "temperature")
        if f'name="value_{batch[name]}"' in page
    }


# -- on a batch's page -------------------------------------------------------


def test_a_view_narrows_the_list_and_all_shows_everything(
    client, batch  # noqa: F811
):
    url = batch["url"]
    page = client.get(url).text
    assert _shown(page, batch) == {"gravity", "temperature"}
    row = page.split('aria-label="Measurement view"')[1].split("</nav>")[0]
    assert row.index(">All<") < row.index(">Cooling<")
    assert row.index(">Cooling<") < row.index(">Daily checks<")
    assert row.count('aria-pressed="true"') == 1
    page = client.get(url, params={"view": batch["daily"]}).text
    assert _shown(page, batch) == {"gravity"}


def test_the_default_view_opens_first_and_all_still_works(
    client, world, batch  # noqa: F811
):
    _change(world[0], batch["daily"], is_default=True)
    url = batch["url"]
    assert _shown(client.get(url).text, batch) == {"gravity"}
    for view, shown in (
        ("all", {"gravity", "temperature"}),
        (batch["cooling"], {"temperature"}),
        ("999", {"gravity"}),  # deleted since: the default
        ("junk", {"gravity"}),
    ):
        page = client.get(url, params={"view": view}).text
        assert _shown(page, batch) == shown, view


def test_no_views_no_buttons(client, world, batch):  # noqa: F811
    with world[0]() as s:
        for key in ("daily", "cooling"):
            delete_measurement_view(s, batch[key])
        s.commit()
    page = client.get(batch["url"]).text
    assert "Measurement view" not in page
    assert _shown(page, batch) == {"gravity", "temperature"}


def test_recording_keeps_the_view(client, world, batch):  # noqa: F811
    factory, _ = world
    url = batch["url"]
    page = client.get(url, params={"view": batch["daily"]}).text
    assert f'name="view" value="{batch["daily"]}"' in page
    data = {
        "view": str(batch["daily"]), "observed_at": "2026-01-21T07:00",
        f"value_{batch['gravity']}": "lots",
    }
    bad = client.post(
        f"{url}/readings", data={**data, "token": _token(page)}
    )
    assert bad.status_code == 400
    assert _shown(bad.text, batch) == {"gravity"}
    good = client.post(
        f"{url}/readings",
        data={
            **data, "token": _token(bad.text),
            f"value_{batch['gravity']}": "4.2",
        },
    )
    assert good.headers["location"] == (
        f"{url}?view={batch['daily']}&done=readings_recorded#measurements"
    )
    assert _values(factory, batch["gravity"])[-1].value == 4.2


def test_a_crafted_view_is_not_put_in_the_address(client, batch):  # noqa: F811
    url = batch["url"]
    response = client.post(
        f"{url}/readings",
        data={
            "token": _token(client.get(url).text), "view": "x&done=deleted",
            "observed_at": "2026-01-21T07:00",
            f"value_{batch['gravity']}": "4.2",
        },
    )
    assert response.headers["location"] == (
        f"{url}?done=readings_recorded#measurements"
    )


def test_switching_keeps_what_was_typed(client, world, batch):  # noqa: F811
    factory, _ = world
    url = batch["url"]
    before = len(_values(factory, batch["gravity"]))
    data = {
        "view": str(batch["daily"]), "show": str(batch["cooling"]),
        "token": _token(client.get(url).text),
        "observed_at": "2026-01-21T07:00",
        f"value_{batch['gravity']}": "4.2",
    }
    page = client.post(f"{url}/view", data=data)
    assert page.status_code == 200
    # The typed box stays, though Cooling doesn't include it.
    assert _shown(page.text, batch) == {"gravity", "temperature"}
    assert 'value="4.2"' in page.text
    assert 'value="2026-01-21T07:00' in page.text
    assert f'name="view" value="{batch["cooling"]}"' in page.text
    assert len(_values(factory, batch["gravity"])) == before


def test_switching_with_nothing_typed_is_a_plain_page(
    client, batch  # noqa: F811
):
    url = batch["url"]
    shown = client.get(url).text
    exact = shown.split('name="observed_at_exact" value="')[1].split('"')[0]
    data = {
        "show": "all", "observed_at": exact[:19], "observed_at_exact": exact,
    }
    response = client.post(f"{url}/view", data=data)
    assert response.status_code == 303
    assert response.headers["location"] == f"{url}?view=all#measurements"
    # A changed time counts as typed.
    data["observed_at"] = "2026-01-21T07:00"
    assert client.post(f"{url}/view", data=data).status_code == 200


def test_a_finished_batch_switches_by_link(client, world, batch):  # noqa: F811
    with world[0]() as s:
        close_event_frame(s, batch["id"], _at(25))
        s.commit()
    url = batch["url"]
    page = client.get(url, params={"view": batch["cooling"]}).text
    assert f'href="{url}?view={batch["daily"]}#measurements"' in page
    section = page.split('id="measurements"')[1].split("</section>")[0]
    assert ">Temperature<" in section and ">Gravity<" not in section
    response = client.post(f"{url}/view", data={"show": "all"})
    assert response.headers["location"] == f"{url}?view=all#measurements"


def test_an_emptied_view_says_so(client, world, batch):  # noqa: F811
    from brewerypi.services import delete_event_frame_attribute_template

    with world[0]() as s:
        delete_event_frame_attribute_template(
            s, batch["measured"]["Temperature"]
        )
        s.commit()
    page = client.get(batch["url"], params={"view": batch["cooling"]}).text
    assert "This view has no measurements left" in page
    assert ">All<" in page


# -- setting them up ---------------------------------------------------------


def test_only_admins_are_offered_and_allowed_the_setup_pages(
    client, admin, world, batch  # noqa: F811
):
    factory, ids = world
    manage = f"/sites/{ids['spr']}/views"
    for path in (f"/sites/{ids['spr']}", batch["url"]):
        assert manage in admin.get(path).text
        assert manage not in client.get(path).text
    new = f"/batch-types/{ids['fermentation']}/views/new"
    view = f"/views/{batch['daily']}"
    for path in (manage, new, f"{view}/edit", f"{view}/delete"):
        assert admin.get(path).status_code == 200, path
        assert client.get(path).status_code == 403, path
    for path in (new, f"{view}/edit", f"{view}/delete"):
        assert client.post(path, data={"name": "X"}).status_code == 403, path
    with factory() as s:
        assert len(list_measurement_views(s)) == 2


def test_out_of_scope_is_not_found(world, batch):  # noqa: F811
    factory, ids = world
    with factory() as s:
        other = create_user(s, "boss@other.com")
        create_membership(
            s, other.id, s.get(Site, ids["sec"]).enterprise_id, "admin"
        )
        s.commit()
    boss = _client(factory, "boss@other.com")
    for path in (
        f"/sites/{ids['spr']}/views",
        f"/batch-types/{ids['fermentation']}/views/new",
        f"/views/{batch['daily']}/edit",
        f"/views/{batch['daily']}/delete",
    ):
        assert boss.get(path).status_code == 404, path


def test_an_admin_makes_a_default_view(admin, world, batch):  # noqa: F811
    factory, ids = world
    _change(factory, batch["daily"], is_default=True)
    url = f"/batch-types/{ids['fermentation']}/views/new"
    page = admin.get(url).text
    assert "This replaces “Daily checks” as the default." in page
    field = f"measurement_{batch['measured']['Temperature']}"
    assert f'name="{field}"' in page
    data = {"name": "Lab", "is_default": "1", field: "1"}
    saved = admin.post(url, data={**data, "token": _token(page)})
    assert saved.status_code == 303
    assert saved.headers["location"] == (
        f"/sites/{ids['spr']}/views?done=view_saved"
        f"#type-{ids['fermentation']}"
    )
    with factory() as s:
        found = {
            v.name: (v.is_default, [t.name for t in view_measurements(v)])
            for v in list_measurement_views(s)
        }
    assert found["Lab"] == (True, ["Temperature"])
    assert found["Daily checks"][0] is False
    listed = admin.get(saved.headers["location"]).text
    assert "View saved." in listed and ">Lab<" in listed
    # pressed twice: nothing more is made
    again = admin.post(url, data={**data, "token": _token(page)})
    assert again.status_code == 409


def test_a_refused_view_comes_back_as_typed(admin, world, batch):  # noqa: F811
    _, ids = world
    url = f"/batch-types/{ids['fermentation']}/views/new"
    field = f"measurement_{batch['measured']['Gravity']}"
    for name, chosen, said in (
        ("All", {field: "1"}, "is always offered"),
        ("Lab", {}, "choose at least one measurement"),
    ):
        refused = admin.post(
            url,
            data={
                "token": _token(admin.get(url).text), "name": name, **chosen,
            },
        )
        assert refused.status_code == 400
        assert said in refused.text
        assert f'value="{name}"' in refused.text
        assert (f'name="{field}" value="1" checked' in refused.text) == bool(
            chosen
        )


def test_an_admin_edits_and_deletes_a_view(admin, world, batch):  # noqa: F811
    factory, ids = world
    _change(factory, batch["daily"], is_default=True)
    url = f"/views/{batch['daily']}/edit"
    page = admin.get(url).text
    gravity, temperature = (
        f"measurement_{batch['measured'][n]}"
        for n in ("Gravity", "Temperature")
    )
    assert f'name="{gravity}" value="1" checked' in page
    assert f'name="{temperature}" value="1" checked' not in page
    saved = admin.post(
        url,
        data={"token": _token(page), "name": "Rounds", temperature: "1"},
    )
    assert saved.status_code == 303
    with factory() as s:
        view = next(
            v for v in list_measurement_views(s) if v.id == batch["daily"]
        )
        assert (view.name, view.is_default) == ("Rounds", False)
        assert [t.name for t in view_measurements(view)] == ["Temperature"]
    url = f"/views/{batch['daily']}/delete"
    gone = admin.post(url, data={"token": _token(admin.get(url).text)})
    assert gone.status_code == 303
    assert admin.get(url).status_code == 404
    with factory() as s:
        assert [v.name for v in list_measurement_views(s)] == ["Cooling"]


def test_setup_lists_only_batch_types_with_measurements(
    admin, world, batch  # noqa: F811
):
    factory, ids = world
    with factory() as s:
        create_event_frame_attribute_template(
            s, ids["brew"], "Brand", is_property=True
        )
        s.commit()
    page = admin.get(f"/sites/{ids['spr']}/views").text
    assert f'id="type-{ids["fermentation"]}"' in page
    assert f'id="type-{ids["brew"]}"' not in page
