"""Tests for the Properties section of a batch's own page."""

import html
import re

import pytest
from sqlalchemy import select

from brewerypi.models import EventFrame, EventFrameProperty, Site
from brewerypi.services import (
    close_event_frame,
    create_event_frame_attribute_template,
    create_lookup,
    create_lookup_value,
    create_measurement_unit,
    event_frame_property_values,
    update_event_frame_property,
    update_lookup_value,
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
    """FV09's running batch: a required Brand (Lager), an OE in g/L, an
    Extract worked out from it, and two measurements."""
    factory, ids = world
    batch_id, gravity, temperature = _two_measurement_batch(factory, ids)
    with factory() as s:
        enterprise_id = s.get(Site, ids["spr"]).enterprise_id
        brands = create_lookup(s, enterprise_id, "Brand")
        options = {
            name: create_lookup_value(s, brands.id, name).id
            for name in ("Lager", "IPA")
        }
        grams = create_measurement_unit(s, enterprise_id, "g/L", "Grams")
        brand = create_event_frame_attribute_template(
            s, ids["fermentation"], "Brand", lookup_id=brands.id,
            is_property=True, is_required=True,
        )
        oe = create_event_frame_attribute_template(
            s, ids["fermentation"], "OE", measurement_unit_id=grams.id,
            is_property=True,
        )
        create_event_frame_attribute_template(
            s, ids["fermentation"], "Extract", is_property=True,
            calculation="OE * 2",
        )
        update_event_frame_property(s, batch_id, "Brand", "Lager")
        s.commit()
        return {
            "id": batch_id, "gravity": gravity, "temperature": temperature,
            "brand": f"property_{brand.id}", "oe": f"property_{oe.id}",
            "lager": options["Lager"],
        }


def _section(page: str) -> str:
    return page.split('id="properties"')[1].split("</section>")[0]


def _props(factory, batch_id) -> dict:
    with factory() as s:
        return event_frame_property_values(s, batch_id)


def _close(factory, batch_id):
    with factory() as s:
        close_event_frame(s, batch_id, _at(25))
        s.commit()


def _as_shown(page: str, batch, **typed) -> dict:
    """The page's property boxes as a browser sends them, some retyped."""
    data = {"token": _token(page), "observed_at": "2026-01-20T08:00"}
    for key in ("brand", "oe"):
        was = re.search(
            rf'name="{batch[key]}_was" value="([^"]*)"', page
        ).group(1)
        data[f"{batch[key]}_was"] = html.unescape(was)
        data[batch[key]] = typed.pop(key, html.unescape(was))
    return {**data, **typed}


def test_properties_sit_above_the_measurements(client, batch):  # noqa: F811
    page = client.get(f"/batches/{batch['id']}").text
    assert page.index("<h2>Properties</h2>") < page.index(
        "<h2>Measurements</h2>"
    )
    section = _section(page)
    assert "<option selected>Lager</option>" in section
    assert f'name="{batch["oe"]}"' in section and "g/L" in section
    assert "Not worked out yet." in section
    assert section.count("<select") == 1 and "Calculated from OE" in section
    assert "<dt>Brand</dt>" not in page  # shown once, not twice


def test_properties_save_without_a_reading(client, world, batch):  # noqa: F811
    factory, ids = world
    url = f"/batches/{batch['id']}"
    data = _as_shown(client.get(url).text, batch, brand="IPA", oe="12.5")
    saved = client.post(f"{url}/readings", data=data)
    assert saved.status_code == 303
    assert saved.headers["location"].endswith(
        "?done=properties_saved#properties"
    )
    assert _props(factory, batch["id"]) == {
        "Brand": "IPA", "OE": 12.5, "Extract": 25.0,
    }
    with factory() as s:
        rows = s.scalars(select(EventFrameProperty)).all()
        authors = {
            (r.recorded_by_id, r.updated_by_id)
            for r in rows
            if r.value != 25.0
        }
    # The brand was changed by Sam; the OE was first set by Sam.
    assert authors == {(None, ids["sam"]), (ids["sam"], None)}


def test_properties_and_readings_save_together(client, world, batch):  # noqa: F811
    factory, _ = world
    url = f"/batches/{batch['id']}"
    before = len(_values(factory, batch["gravity"]))
    field = f"value_{batch['gravity']}"
    bad = client.post(
        f"{url}/readings",
        data=_as_shown(
            client.get(url).text, batch, oe="lots", **{field: "9.5"}
        ),
    )
    assert bad.status_code == 400
    assert "OE must be a number" in _section(bad.text)
    assert 'value="lots"' in bad.text and 'value="9.5"' in bad.text
    assert len(_values(factory, batch["gravity"])) == before
    good = client.post(
        f"{url}/readings",
        data=_as_shown(bad.text, batch, oe="12", **{field: "9.5"}),
    )
    assert "done=properties_recorded" in good.headers["location"]
    assert len(_values(factory, batch["gravity"])) == before + 1
    assert _props(factory, batch["id"])["OE"] == 12


def test_a_bad_reading_saves_no_property(client, world, batch):  # noqa: F811
    factory, _ = world
    url = f"/batches/{batch['id']}"
    bad = client.post(
        f"{url}/readings",
        data=_as_shown(
            client.get(url).text, batch, brand="IPA",
            **{f"value_{batch['gravity']}": "x"},
        ),
    )
    assert bad.status_code == 400
    assert "<option selected>IPA</option>" in bad.text
    assert _props(factory, batch["id"])["Brand"] == "Lager"


def test_an_untouched_box_never_undoes_someone_elses_change(
    client, world, batch  # noqa: F811
):
    factory, _ = world
    url = f"/batches/{batch['id']}"
    open_page = client.get(url).text
    with factory() as s:
        update_event_frame_property(s, batch["id"], "Brand", "IPA")
        s.commit()
    saved = client.post(
        f"{url}/readings",
        data=_as_shown(
            open_page, batch, **{f"value_{batch['gravity']}": "9.5"}
        ),
    )
    assert "done=readings_recorded" in saved.headers["location"]
    assert _props(factory, batch["id"])["Brand"] == "IPA"


def test_a_required_property_cannot_be_cleared(client, world, batch):  # noqa: F811
    factory, _ = world
    url = f"/batches/{batch['id']}"
    refused = client.post(
        f"{url}/readings",
        data=_as_shown(client.get(url).text, batch, brand=""),
    )
    assert refused.status_code == 400
    assert "A Fermentation needs a Brand." in _section(refused.text)
    assert _props(factory, batch["id"])["Brand"] == "Lager"


def test_an_optional_property_can_be_cleared(client, world, batch):  # noqa: F811
    factory, _ = world
    with factory() as s:
        update_event_frame_property(s, batch["id"], "OE", 12)
        s.commit()
    url = f"/batches/{batch['id']}"
    data = _as_shown(client.get(url).text, batch, oe="")
    assert client.post(f"{url}/readings", data=data).status_code == 303
    assert _props(factory, batch["id"]) == {"Brand": "Lager"}


def test_a_retired_option_the_batch_holds_stays_chosen(
    client, world, batch  # noqa: F811
):
    factory, _ = world
    with factory() as s:
        update_lookup_value(s, batch["lager"], is_selectable=False)
        s.commit()
    section = _section(client.get(f"/batches/{batch['id']}").text)
    assert "<option selected>Lager</option>" in section


def test_a_finished_batch_takes_properties_only(client, world, batch):  # noqa: F811
    factory, _ = world
    _close(factory, batch["id"])
    url = f"/batches/{batch['id']}"
    page = client.get(url).text
    assert f'action="{url}/properties"' in page
    assert 'name="observed_at"' not in page
    assert f'name="value_{batch["gravity"]}"' not in page
    before = len(_values(factory, batch["gravity"]))
    data = _as_shown(
        page, batch, brand="IPA", **{f"value_{batch['gravity']}": "9.5"}
    )
    saved = client.post(f"{url}/properties", data=data)
    assert saved.status_code == 303
    assert _props(factory, batch["id"])["Brand"] == "IPA"
    assert len(_values(factory, batch["gravity"])) == before
    spent = client.post(f"{url}/properties", data={**data, batch["oe"]: "9"})
    assert spent.status_code == 409
    assert 'value="9"' in spent.text
    assert "OE" not in _props(factory, batch["id"])
    same = client.post(
        f"{url}/properties", data=_as_shown(client.get(url).text, batch)
    )
    assert "Nothing has changed." in same.text


def test_a_step_saves_the_batchs_properties_too(client, world):  # noqa: F811
    factory, ids = world
    with factory() as s:
        size = create_event_frame_attribute_template(
            s, ids["brew"], "Batch size", is_property=True
        )
        s.commit()
        field = f"property_{size.id}"
    url = f"/batches/{ids['running_brew']}"
    data = {
        "action": f"finish:{ids['running_mash']}",
        "observed_at": "2026-01-20T08:00",
        f"{field}_was": "",
        "token": _token(client.get(url).text),
    }
    refused = client.post(f"{url}/steps", data={**data, field: "big"})
    assert refused.status_code == 400
    with factory() as s:
        assert s.get(EventFrame, ids["running_mash"]).ended_at is None
    data["token"] = _token(refused.text)
    saved = client.post(f"{url}/steps", data={**data, field: "30"})
    assert "done=step_finished_saved" in saved.headers["location"]
    assert _props(factory, ids["running_brew"]) == {"Batch size": 30.0}
    with factory() as s:
        assert s.get(EventFrame, ids["running_mash"]).ended_at is not None


def test_another_companys_batch_takes_no_properties(client, world):  # noqa: F811
    _, ids = world
    url = f"/batches/{ids['other_batch']}/properties"
    assert client.post(url, data={"token": "x"}).status_code == 404
