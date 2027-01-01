"""Tests for changing batches from the web, from the browser's side.

Mostly about what must never happen: a write without its form's pass, the
same write twice, a warning saved unseen, a change with no name on it, or a
change to another company's batch. The rules themselves are tested on the
services, so a few refusals here only prove that they reach the person.
"""

import html
import re
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from brewerypi.database import Base
from brewerypi.models import Enterprise, EventFrame, Site, User
from brewerypi.services import (
    create_area,
    create_element,
    create_element_template,
    create_event_frame,
    create_event_frame_attribute_template,
    create_event_frame_template,
    create_membership,
    create_user,
    update_element,
    update_event_frame_template,
)
from brewerypi.web.app import create_app
from brewerypi.web.auth import Settings, SignIn
from brewerypi.web.forms import KEPT_PASSES

_SETTINGS = Settings(
    client_id="client_123",
    api_key="sk_test_123",
    base_url="https://app.example.com",
    session_secret="x" * 32,
)


def _at(day, hour=12):
    """A time in January 2026, UTC. Chicago is six hours behind."""
    return datetime(2026, 1, day, hour)


@pytest.fixture
def world(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'web.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory() as s:
        mine = Enterprise(abbreviation="M", name="My Brewery")
        theirs = Enterprise(abbreviation="O", name="Other Brewery")
        s.add_all([mine, theirs])
        s.flush()
        spr = Site(
            enterprise_id=mine.id,
            abbreviation="SPR",
            name="Springfield",
            timezone="America/Chicago",
        )
        atl = Site(
            enterprise_id=mine.id,
            abbreviation="ATL",
            name="Atlanta",
            timezone="America/Chicago",
        )
        sec = Site(
            enterprise_id=theirs.id,
            abbreviation="SEC",
            name="Secret Site",
            timezone="America/Chicago",
        )
        s.add_all([spr, atl, sec])
        s.flush()

        brewhouse = create_element_template(
            s, spr.id, "Brewhouse", exclusive=False
        )
        cooler = create_element_template(
            s, spr.id, "Wort Cooler", parent_id=brewhouse.id
        )
        fermenter = create_element_template(s, spr.id, "Fermenter")
        brew = create_event_frame_template(s, brewhouse.id, "Brew")
        cooling = create_event_frame_template(
            s,
            cooler.id,
            "Wort cooling",
            step_order=1,
            parent_id=brew.id,
            parent_flow="source",
        )
        fermentation = create_event_frame_template(
            s, fermenter.id, "Fermentation"
        )
        update_event_frame_template(
            s, cooling.id, allowed_destination_template_ids=[fermentation.id]
        )
        # Fermenter to fermenter, with no equipment in between.
        update_event_frame_template(
            s,
            fermentation.id,
            allowed_source_template_ids=[fermentation.id],
            allowed_destination_template_ids=[fermentation.id],
        )
        bh1 = create_element(s, brewhouse.id, "BH1")
        wc1 = create_element(s, cooler.id, "WC1", parent_id=bh1.id)
        fv01 = create_element(s, fermenter.id, "FV01")
        fv02 = create_element(s, fermenter.id, "FV02")
        fv03 = create_element(s, fermenter.id, "FV03")

        sam = create_user(s, "sam@brewery.com", name="Sam Brewer")
        create_membership(s, sam.id, mine.id, "operator")
        pat = create_user(s, "pat@brewery.com", name="Pat Cellar")
        create_membership(s, pat.id, mine.id, "operator")
        atl_only = create_user(s, "atl@brewery.com")
        create_membership(
            s, atl_only.id, mine.id, "operator", site_ids=[atl.id]
        )
        london = create_user(
            s, "london@brewery.com", timezone="Europe/London"
        )
        create_membership(s, london.id, mine.id, "operator")

        running = create_event_frame(
            s, fv01.id, fermentation.id, "Batch 1240", started_at=_at(10),
            started_by_id=pat.id,
        )
        finished = create_event_frame(
            s, fv02.id, fermentation.id, "Batch 1239", started_at=_at(1),
            ended_at=_at(5),
        )
        other_t = create_element_template(s, sec.id, "Secret Tank")
        other_type = create_event_frame_template(s, other_t.id, "Secret Batch")
        other_tank = create_element(s, other_t.id, "ST1")
        other_batch = create_event_frame(
            s, other_tank.id, other_type.id, "Secret 1", started_at=_at(5)
        )
        s.commit()
        ids = {
            "sam": sam.id, "pat": pat.id, "spr": spr.id,
            "bh1": bh1.id, "wc1": wc1.id,
            "fv01": fv01.id, "fv02": fv02.id, "fv03": fv03.id,
            "brew": brew.id, "cooling": cooling.id,
            "fermentation": fermentation.id,
            "running": running.id, "finished": finished.id,
            "other_tank": other_tank.id, "other_type": other_type.id,
            "other_batch": other_batch.id,
        }
    return factory, ids


def _client(factory, email="sam@brewery.com"):
    def exchange(settings, code):
        return SignIn(
            subject=f"subject-{email}",
            email=email,
            email_verified=True,
            session_id="session_1",
        )

    client = TestClient(
        create_app(_SETTINGS, factory, exchange=exchange),
        base_url=_SETTINGS.base_url,
        follow_redirects=False,
    )
    location = client.get("/login").headers["location"]
    state = parse_qs(urlsplit(location).query)["state"][0]
    client.get("/callback", params={"code": "c", "state": state})
    return client


@pytest.fixture
def client(world):
    return _client(world[0])


def _token(page: str) -> str:
    match = re.search(r'name="token" value="([^"]+)"', page)
    assert match, "the page has no pass"
    return match.group(1)


def _form_url(url: str, data: dict) -> str:
    # The start form is the same address with the batch type asked for.
    if url.endswith("/start"):
        return f"{url}?type_id={data['type_id']}"
    return url


def _press(client, url, data):
    """Open a form, fill it in, and press its button once."""
    form = client.get(_form_url(url, data))
    assert form.status_code == 200, form.text
    return client.post(url, data={**data, "token": _token(form.text)})


def _again(client, url, data, shown):
    """Press the button on a form that came back with a warning."""
    accepted = re.search(r'name="accepted" value="([^"]*)"', shown.text)
    assert accepted, "the form shows no warning to accept"
    return client.post(
        url,
        data={
            **data,
            "token": _token(shown.text),
            "accepted": html.unescape(accepted.group(1)),
        },
    )


def _frames(factory) -> list[EventFrame]:
    with factory() as session:
        return list(session.scalars(select(EventFrame)).all())


def _frame(factory, frame_id) -> EventFrame | None:
    with factory() as session:
        return session.get(EventFrame, frame_id)


def _start_data(ids, **overrides):
    return {
        "type_id": str(ids["fermentation"]),
        "name": "Batch 1241",
        "started_at": "2026-01-20T10:44",
        **overrides,
    }


# -- starting a batch ------------------------------------------------------


def test_a_free_vessel_offers_its_batch_types_and_a_busy_one_doesnt(
    client, world
):
    _, ids = world
    free = client.get(f"/equipment/{ids['fv03']}").text
    assert f"start?type_id={ids['fermentation']}" in free
    busy = client.get(f"/equipment/{ids['fv01']}").text
    assert "start?type_id=" not in busy


def test_a_brewhouse_always_offers_a_new_brew(client, world):
    factory, ids = world
    with factory() as s:
        create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 1", started_at=_at(20)
        )
        s.commit()
    page = client.get(f"/equipment/{ids['bh1']}").text
    assert f"start?type_id={ids['brew']}" in page


def test_the_form_offers_the_current_time_in_the_right_zone(client, world):
    _, ids = world
    page = client.get(
        f"/equipment/{ids['fv03']}/start",
        params={"type_id": ids["fermentation"]},
    )
    assert page.status_code == 200
    assert "America/Chicago" in page.text
    assert re.search(
        r'name="started_at"[^>]*value="\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?"',
        page.text,
    )


def test_the_form_has_one_button_and_no_review(client, world):
    _, ids = world
    form = client.get(
        f"/equipment/{ids['fv03']}/start",
        params={"type_id": ids["fermentation"]},
    ).text
    assert 'name="token"' in form
    assert ">Start batch</button>" in form
    assert "Review" not in form


def test_one_press_starts_the_batch_in_local_time_with_an_author(
    client, world
):
    factory, ids = world
    response = _press(
        client, f"/equipment/{ids['fv03']}/start", _start_data(ids)
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("?done=started")
    made = next(f for f in _frames(factory) if f.name == "Batch 1241")
    assert made.started_at == datetime(2026, 1, 20, 16, 44)
    assert made.started_by_id == ids["sam"]
    assert made.element_id == ids["fv03"]
    assert "Batch started." in client.get(response.headers["location"]).text


def test_times_use_the_signed_in_users_own_zone(world):
    factory, ids = world
    client = _client(factory, "london@brewery.com")
    _press(client, f"/equipment/{ids['fv03']}/start", _start_data(ids))
    made = next(f for f in _frames(factory) if f.name == "Batch 1241")
    assert made.started_at == datetime(2026, 1, 20, 10, 44)


def test_a_write_without_the_pass_saves_nothing_and_keeps_the_form(
    client, world
):
    factory, ids = world
    before = len(_frames(factory))
    response = client.post(
        f"/equipment/{ids['fv03']}/start", data=_start_data(ids)
    )
    assert response.status_code == 409
    assert "Nothing was saved" in response.text
    assert 'value="Batch 1241"' in response.text
    assert 'value="2026-01-20T10:44"' in response.text
    assert len(_frames(factory)) == before


def test_a_forged_pass_is_refused(client, world):
    factory, ids = world
    before = len(_frames(factory))
    client.get(
        f"/equipment/{ids['fv03']}/start",
        params={"type_id": ids["fermentation"]},
    )
    response = client.post(
        f"/equipment/{ids['fv03']}/start",
        data=_start_data(ids, token="forged"),
    )
    assert response.status_code == 409
    assert len(_frames(factory)) == before


def test_a_double_tap_starts_one_batch(client, world):
    factory, ids = world
    data = _start_data(
        ids, type_id=str(ids["brew"]), name="Brew 9"
    )
    url = f"/equipment/{ids['bh1']}/start"
    token = _token(client.get(_form_url(url, data)).text)
    assert client.post(url, data={**data, "token": token}).status_code == 303
    second = client.post(url, data={**data, "token": token})
    assert second.status_code == 409
    assert "Nothing was saved" in second.text
    assert sum(f.name == "Brew 9" for f in _frames(factory)) == 1


def test_a_refusal_comes_back_on_the_form(client, world):
    factory, ids = world
    before = len(_frames(factory))
    response = _press(
        client, f"/equipment/{ids['fv01']}/start", _start_data(ids)
    )
    assert response.status_code == 400
    assert 'class="error"' in response.text
    assert 'value="Batch 1241"' in response.text
    # A fresh pass, so fixing the form takes one more press.
    assert 'name="token"' in response.text
    assert len(_frames(factory)) == before


def test_a_blank_name_and_a_blank_time_are_refused(client, world):
    _, ids = world
    url = f"/equipment/{ids['fv03']}/start"
    assert _press(
        client, url, _start_data(ids, name="  ")
    ).status_code == 400
    blank_time = _press(client, url, _start_data(ids, started_at=""))
    assert blank_time.status_code == 400
    assert "Enter the start date and time." in blank_time.text
    junk_time = _press(client, url, _start_data(ids, started_at="soon"))
    assert junk_time.status_code == 400
    assert "Enter a valid start date and time." in junk_time.text


def test_a_start_in_the_future_stops_once_then_saves(client, world):
    factory, ids = world
    url = f"/equipment/{ids['fv03']}/start"
    data = _start_data(ids, started_at="2099-01-01T10:00")
    shown = _press(client, url, data)
    assert shown.status_code == 200
    assert "That start time is in the future." in shown.text
    assert ">Start batch anyway</button>" in shown.text
    assert 'value="2099-01-01T10:00"' in shown.text
    assert not any(f.name == "Batch 1241" for f in _frames(factory))
    saved = _again(client, url, data, shown)
    assert saved.status_code == 303
    assert any(f.name == "Batch 1241" for f in _frames(factory))


def test_a_warning_cant_be_accepted_without_seeing_it(client, world):
    factory, ids = world
    url = f"/equipment/{ids['fv03']}/start"
    response = _press(
        client,
        url,
        _start_data(
            ids, started_at="2099-01-01T10:00", accepted="something else"
        ),
    )
    assert response.status_code == 200
    assert not any(f.name == "Batch 1241" for f in _frames(factory))


def test_a_step_needs_a_running_parent_and_picks_a_sole_one(client, world):
    factory, ids = world
    url = f"/equipment/{ids['wc1']}/start"
    none_yet = client.get(url, params={"type_id": ids["cooling"]}).text
    assert "Start that batch first" in none_yet
    with factory() as s:
        brew = create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 7", started_at=_at(20)
        )
        s.commit()
        brew_id = brew.id
    form = client.get(url, params={"type_id": ids["cooling"]}).text
    assert f'value="{brew_id}" selected' in form


def test_a_step_with_a_parent_flow_records_that_end_itself(client, world):
    factory, ids = world
    with factory() as s:
        brew = create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 7", started_at=_at(20)
        )
        s.commit()
        brew_id = brew.id
    url = f"/equipment/{ids['wc1']}/start"
    form = client.get(url, params={"type_id": ids["cooling"]}).text
    assert 'name="source_id"' not in form
    assert "Its source is the batch it's part of." in form
    crumbs = form.split("</nav>")[0]
    assert crumbs.index(f'href="/equipment/{ids["bh1"]}"') < crumbs.index(
        f'href="/equipment/{ids["wc1"]}"'
    )
    assert crumbs.endswith(
        '<span aria-current="page">Start Wort cooling</span>'
    )
    response = _press(
        client,
        url,
        {
            "type_id": str(ids["cooling"]),
            "name": "Knockout 7",
            "started_at": "2026-01-20T10:00",
            "parent_id": str(brew_id),
            "destination_id": str(ids["running"]),
        },
    )
    assert response.status_code == 303
    made = next(f for f in _frames(factory) if f.name == "Knockout 7")
    assert made.parent_id == brew_id
    assert made.source_event_frame_id == brew_id
    assert made.destination_event_frame_id == ids["running"]


# -- closing and reopening -------------------------------------------------


def test_closing_is_one_press_and_names_who_closed_it(client, world):
    factory, ids = world
    url = f"/batches/{ids['running']}/close"
    form = client.get(url).text
    assert "Close Fermentation" in form
    assert ">Close batch</button>" in form
    response = _press(client, url, {"ended_at": "2026-01-20T10:00"})
    assert response.status_code == 303
    closed = _frame(factory, ids["running"])
    assert closed.ended_at == datetime(2026, 1, 20, 16, 0)
    assert closed.ended_by_id == ids["sam"]
    assert closed.started_by_id == ids["pat"]


def test_the_close_form_names_the_steps_it_also_closes(client, world):
    factory, ids = world
    with factory() as s:
        brew = create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 7", started_at=_at(20)
        )
        create_event_frame(
            s, ids["wc1"], ids["cooling"], "Knockout 7",
            started_at=_at(20, 13), parent_id=brew.id,
        )
        s.commit()
        brew_id = brew.id
    form = client.get(f"/batches/{brew_id}/close").text
    assert "also closes the step still running inside it" in form
    assert "Wort cooling “Knockout 7” on WC1" in form


def test_the_close_form_names_the_end_values_it_records(client, world):
    factory, ids = world
    with factory() as s:
        area = create_area(s, ids["spr"], "CEL", "Cellar")
        create_event_frame_attribute_template(
            s, ids["fermentation"], "Volume", default_end_value=0
        )
        create_event_frame_attribute_template(
            s, ids["fermentation"], "Gravity"
        )
        update_element(s, ids["fv01"], tag_area_id=area.id)
        s.commit()
    form = client.get(f"/batches/{ids['running']}/close").text
    assert "Closing records:" in form
    assert "<li>Volume: 0</li>" in form
    assert "Gravity" not in form


def _offered(page: str, field: str) -> str:
    match = re.search(rf'name="{field}"[^>]*value="([^"]*)"', page)
    assert match, f"the form has no {field}"
    return html.unescape(match.group(1))


def _press_as_offered(client, url, data, field):
    """Press a form's button leaving its time box as the form filled it."""
    form = client.get(_form_url(url, data)).text
    return client.post(
        url,
        data={
            **data,
            field: _offered(form, field),
            f"{field}_exact": _offered(form, f"{field}_exact"),
            "token": _token(form),
        },
    )


def test_a_batch_started_and_closed_within_a_second_closes(client, world):
    # The boxes show only the whole second; untouched, they mean the exact
    # moment the form was filled in, so the end still comes after the start.
    factory, ids = world
    started = _press_as_offered(
        client, f"/equipment/{ids['fv03']}/start", _start_data(ids),
        "started_at",
    )
    assert started.status_code == 303
    made = next(f for f in _frames(factory) if f.name == "Batch 1241")
    closed = _press_as_offered(
        client, f"/batches/{made.id}/close", {}, "ended_at"
    )
    assert closed.status_code == 303, closed.text
    made = _frame(factory, made.id)
    assert made.started_at.second or made.started_at.microsecond
    assert made.ended_at > made.started_at


def test_a_changed_time_box_is_taken_as_typed(client, world):
    factory, ids = world
    url = f"/equipment/{ids['fv03']}/start"
    form = client.get(_form_url(url, _start_data(ids))).text
    client.post(
        url,
        data={
            **_start_data(ids),
            "started_at_exact": _offered(form, "started_at_exact"),
            "token": _token(form),
        },
    )
    made = next(f for f in _frames(factory) if f.name == "Batch 1241")
    assert made.started_at == datetime(2026, 1, 20, 16, 44)


def test_closing_before_it_started_is_refused_on_the_form(client, world):
    factory, ids = world
    response = _press(
        client,
        f"/batches/{ids['running']}/close",
        {"ended_at": "2026-01-02T10:00"},
    )
    assert response.status_code == 400
    assert 'class="error"' in response.text
    assert 'value="2026-01-02T10:00"' in response.text
    assert _frame(factory, ids["running"]).ended_at is None


def test_a_close_in_the_future_stops_once_then_saves(client, world):
    factory, ids = world
    url = f"/batches/{ids['running']}/close"
    data = {"ended_at": "2099-01-01T10:00"}
    shown = _press(client, url, data)
    assert "That end time is in the future." in shown.text
    assert _frame(factory, ids["running"]).ended_at is None
    assert _again(client, url, data, shown).status_code == 303
    assert _frame(factory, ids["running"]).ended_at is not None


def test_closing_from_a_second_tab_goes_to_the_batch(client, world):
    factory, ids = world
    url = f"/batches/{ids['running']}/close"
    data = {"ended_at": "2026-01-20T10:00"}
    other_tab = _token(client.get(url).text)
    assert _press(client, url, data).status_code == 303
    late = client.post(url, data={**data, "token": other_tab})
    assert late.status_code == 303
    assert late.headers["location"] == f"/batches/{ids['running']}"


def test_a_finished_batch_has_no_close_form(client, world):
    _, ids = world
    response = client.get(f"/batches/{ids['finished']}/close")
    assert response.status_code == 303


def _reopen(client, batch_id):
    """Press Reopen on a finished batch's page."""
    page = client.get(f"/batches/{batch_id}").text
    return client.post(
        f"/batches/{batch_id}/reopen", data={"token": _token(page)}
    )


def test_reopening_is_one_press_and_names_who_did_it(client, world):
    factory, ids = world
    response = _reopen(client, ids["finished"])
    assert response.status_code == 303
    assert response.headers["location"].endswith("?done=reopened")
    reopened = _frame(factory, ids["finished"])
    assert reopened.ended_at is None
    assert reopened.updated_by_id == ids["sam"]


def test_an_old_reopen_link_lands_on_the_batch(client, world):
    factory, ids = world
    response = client.get(f"/batches/{ids['finished']}/reopen")
    assert response.status_code == 303
    assert response.headers["location"] == f"/batches/{ids['finished']}"
    assert _frame(factory, ids["finished"]).ended_at is not None


def test_reopening_into_a_busy_vessel_is_refused(client, world):
    factory, ids = world
    with factory() as s:
        create_event_frame(
            s, ids["fv02"], ids["fermentation"], "Now", started_at=_at(20)
        )
        s.commit()
    response = _reopen(client, ids["finished"])
    assert response.status_code == 409
    assert "reopen that batch" in response.text
    assert _frame(factory, ids["finished"]).ended_at is not None


def test_reopen_needs_the_token(client, world):
    factory, ids = world
    response = client.post(
        f"/batches/{ids['finished']}/reopen", data={"token": "forged"}
    )
    assert response.status_code == 409
    assert _frame(factory, ids["finished"]).ended_at is not None


# -- editing ---------------------------------------------------------------


def test_editing_is_one_press_and_names_who_did_it(client, world):
    factory, ids = world
    url = f"/batches/{ids['finished']}/edit"
    assert "stay where they are" in client.get(url).text
    response = _press(
        client,
        url,
        {
            "name": "Batch 1239B",
            "started_at": "2026-01-01T05:00",
            "ended_at": "2026-01-05T06:00",
        },
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("?done=updated")
    edited = _frame(factory, ids["finished"])
    assert edited.name == "Batch 1239B"
    assert edited.started_at == datetime(2026, 1, 1, 11, 0)
    assert edited.ended_at == _at(5)
    assert edited.updated_by_id == ids["sam"]


@pytest.mark.parametrize(
    "action, last",
    [
        ("edit", "Edit"),
        ("close", "Close"),
        ("transfer", "Source and destination"),
        ("delete", "Delete"),
    ],
)
def test_changing_a_batch_keeps_the_whole_breadcrumb(
    client, world, action, last
):
    _, ids = world
    batch = ids["running"]
    form = client.get(f"/batches/{batch}/{action}").text
    crumbs = form.split('aria-label="Breadcrumb">')[1].split("</nav>")[0]
    assert 'href="/"' in crumbs
    assert 'href="/sites/' in crumbs
    assert 'href="/equipment/' in crumbs
    assert f'href="/batches/{batch}"' in crumbs
    # The form itself ends the trail, as text.
    assert crumbs.endswith(f'<span aria-current="page">{last}</span>')


def test_an_edit_that_changes_nothing_is_refused_with_its_breadcrumb(
    client, world
):
    _, ids = world
    response = _press(
        client,
        f"/batches/{ids['finished']}/edit",
        {
            "name": "Batch 1239",
            "started_at": "2026-01-01T06:00",
            "ended_at": "2026-01-05T06:00",
        },
    )
    assert response.status_code == 400
    assert "Nothing has changed" in response.text
    crumbs = response.text.split('aria-label="Breadcrumb">')[1]
    crumbs = crumbs.split("</nav>")[0]
    assert f'href="/batches/{ids["finished"]}"' in crumbs
    assert f'href="/equipment/{ids["fv02"]}"' in crumbs


def test_an_edit_moving_a_time_into_the_future_is_flagged(client, world):
    factory, ids = world
    with factory() as s:
        batch = create_event_frame(
            s,
            ids["fv03"],
            ids["fermentation"],
            "Later",
            started_at=datetime(2026, 1, 15, 12, 0),
        )
        s.commit()
        batch_id = batch.id
    url = f"/batches/{batch_id}/edit"
    shown = _press(
        client, url, {"name": "Later", "started_at": "2099-01-01T10:00"}
    )
    assert shown.status_code == 200
    assert "The new start time is in the future." in shown.text
    assert _frame(factory, batch_id).started_at == datetime(2026, 1, 15, 12)
    # Only a moved time is checked: a rename alone saves at once.
    rename = _press(
        client, url, {"name": "Later 2", "started_at": "2026-01-15T06:00"}
    )
    assert rename.status_code == 303


def test_renaming_leaves_seconds_on_the_stored_times_alone(client, world):
    factory, ids = world
    exact = datetime(2026, 1, 15, 18, 30, 45)
    with factory() as s:
        batch = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Exact", started_at=exact
        )
        s.commit()
        batch_id = batch.id
    response = _press(
        client,
        f"/batches/{batch_id}/edit",
        {
            "name": "Exact 2",
            "started_at": "2026-01-15T12:30:45",
            "ended_at": "",
        },
    )
    assert response.status_code == 303
    edited = _frame(factory, batch_id)
    assert edited.name == "Exact 2"
    assert edited.started_at == exact


def test_the_edit_page_shows_and_takes_the_second(client, world):
    factory, ids = world
    with factory() as s:
        batch = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Exact",
            started_at=datetime(2026, 1, 15, 18, 30, 45, 500000),
        )
        s.commit()
        batch_id = batch.id
    form = client.get(f"/batches/{batch_id}/edit").text
    assert 'value="2026-01-15T12:30:45"' in form
    assert 'step="1"' in form
    response = _press(
        client,
        f"/batches/{batch_id}/edit",
        {"name": "Exact", "started_at": "2026-01-15T12:30:50", "ended_at": ""},
    )
    assert response.status_code == 303
    assert _frame(factory, batch_id).started_at == datetime(
        2026, 1, 15, 18, 30, 50
    )


def test_a_typed_second_is_kept(client, world):
    factory, ids = world
    _press(
        client,
        f"/equipment/{ids['fv03']}/start",
        {**_start_data(ids), "started_at": "2026-01-20T10:44:07"},
    )
    made = next(f for f in _frames(factory) if f.name == "Batch 1241")
    assert made.started_at == datetime(2026, 1, 20, 16, 44, 7)


def test_a_running_batch_cant_be_ended_from_the_edit_page(client, world):
    factory, ids = world
    form = client.get(f"/batches/{ids['running']}/edit").text
    assert 'name="ended_at"' not in form
    _press(
        client,
        f"/batches/{ids['running']}/edit",
        {
            "name": "Renamed",
            "started_at": "2026-01-10T06:00",
            "ended_at": "2026-01-20T10:00",
        },
    )
    assert _frame(factory, ids["running"]).ended_at is None


# -- transfers -------------------------------------------------------------


def test_linking_a_transfer_late_names_who_did_it(client, world):
    factory, ids = world
    with factory() as s:
        move = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Move", started_at=_at(12)
        )
        s.commit()
        move_id = move.id
    url = f"/batches/{move_id}/transfer"
    form = client.get(url).text
    assert f'<option value="{ids["running"]}"' in form
    assert f'<option value="{ids["finished"]}"' not in form
    response = _press(
        client, url, {"source_id": str(ids["running"]), "destination_id": ""}
    )
    assert response.status_code == 303
    batch_page = client.get(response.headers["location"]).text
    assert "Source / Destination saved." in batch_page
    assert f'href="{url}">Source / Destination</a>' in batch_page
    linked = _frame(factory, move_id)
    assert linked.source_event_frame_id == ids["running"]
    assert linked.updated_by_id == ids["sam"]


def test_clearing_a_transfer_end(client, world):
    factory, ids = world
    with factory() as s:
        move = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Move", started_at=_at(12),
            source_event_frame_id=ids["running"],
        )
        s.commit()
        move_id = move.id
    url = f"/batches/{move_id}/transfer"
    form = client.get(url).text
    assert f'value="{ids["running"]}" selected' in form
    assert '<option value="">No source</option>' in form
    assert '<option value="">No destination</option>' in form
    _press(client, url, {"source_id": "", "destination_id": ""})
    assert _frame(factory, move_id).source_event_frame_id is None


def test_a_transfer_end_that_doesnt_fit_is_refused_on_the_form(client, world):
    factory, ids = world
    with factory() as s:
        move = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Move", started_at=_at(12)
        )
        s.commit()
        move_id = move.id
    response = _press(
        client,
        f"/batches/{move_id}/transfer",
        {"source_id": str(ids["finished"]), "destination_id": ""},
    )
    assert response.status_code == 400
    assert 'class="error"' in response.text
    assert _frame(factory, move_id).source_event_frame_id is None


def test_an_implied_transfer_end_stays_fixed(client, world):
    factory, ids = world
    with factory() as s:
        brew = create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 7", started_at=_at(20)
        )
        cool = create_event_frame(
            s, ids["wc1"], ids["cooling"], "Knockout 7",
            started_at=_at(20, 13), parent_id=brew.id,
        )
        s.commit()
        brew_id, cool_id = brew.id, cool.id
    url = f"/batches/{cool_id}/transfer"
    assert 'name="source_id"' not in client.get(url).text
    _press(
        client, url, {"destination_id": str(ids["running"])}
    )
    linked = _frame(factory, cool_id)
    assert linked.source_event_frame_id == brew_id
    assert linked.destination_event_frame_id == ids["running"]


def test_a_type_with_no_ends_allowed_is_not_offered_any(client, world):
    factory, ids = world
    with factory() as s:
        brew = create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 7", started_at=_at(20)
        )
        s.commit()
        brew_id = brew.id
    start = client.get(
        f"/equipment/{ids['bh1']}/start", params={"type_id": ids["brew"]}
    ).text
    assert 'name="source_id"' not in start
    assert 'name="destination_id"' not in start
    assert "must already be running" not in start
    assert "Source / Destination" not in client.get(f"/batches/{brew_id}").text
    # An old link to the page still explains itself.
    url = f"/batches/{brew_id}/transfer"
    page = client.get(url)
    assert page.status_code == 200
    assert "Brew batches aren&#39;t set up" in page.text.replace("'", "&#39;")
    assert 'name="token"' not in page.text


def test_only_the_allowed_types_are_listed_at_an_end(client, world):
    factory, ids = world
    with factory() as s:
        brew = create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 7", started_at=_at(9)
        )
        update_event_frame_template(
            s, ids["fermentation"],
            allowed_source_template_ids=[ids["brew"]],
            allowed_destination_template_ids=[],
        )
        s.commit()
        brew_id = brew.id
    start = client.get(
        f"/equipment/{ids['fv03']}/start",
        params={"type_id": ids["fermentation"]},
    ).text
    assert f'<option value="{brew_id}"' in start
    assert f'<option value="{ids["running"]}"' not in start
    assert 'name="destination_id"' not in start
    form = client.get(f"/batches/{ids['running']}/transfer").text
    assert f'<option value="{brew_id}"' in form
    assert 'name="destination_id"' not in form


def test_a_link_no_longer_allowed_can_still_be_cleared(client, world):
    factory, ids = world
    with factory() as s:
        move = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Move", started_at=_at(12),
            source_event_frame_id=ids["running"],
        )
        update_event_frame_template(
            s, ids["fermentation"],
            allowed_source_template_ids=[],
            allowed_destination_template_ids=[],
        )
        s.commit()
        move_id = move.id
    url = f"/batches/{move_id}/transfer"
    assert f'href="{url}"' in client.get(f"/batches/{move_id}").text
    form = client.get(url).text
    assert f'value="{ids["running"]}" selected' in form
    assert 'name="destination_id"' not in form
    assert _press(client, url, {"source_id": ""}).status_code == 303
    assert _frame(factory, move_id).source_event_frame_id is None
    assert f'href="{url}"' not in client.get(f"/batches/{move_id}").text


# -- deleting --------------------------------------------------------------


def test_deleting_previews_then_goes_back_to_the_equipment(client, world):
    factory, ids = world
    url = f"/batches/{ids['finished']}/delete"
    review = client.get(url)
    assert review.status_code == 200
    assert "Delete Fermentation" in review.text
    assert "can&#39;t be undone" in review.text
    assert "Readings and measurements are kept" in review.text
    assert _frame(factory, ids["finished"]) is not None
    response = client.post(url, data={"token": _token(review.text)})
    assert response.status_code == 303
    assert response.headers["location"] == (
        f"/equipment/{ids['fv02']}?done=deleted"
    )
    assert _frame(factory, ids["finished"]) is None


def test_deleting_says_how_many_steps_go_with_it(client, world):
    factory, ids = world
    with factory() as s:
        brew = create_event_frame(
            s, ids["bh1"], ids["brew"], "Brew 7", started_at=_at(20)
        )
        create_event_frame(
            s, ids["wc1"], ids["cooling"], "Knockout 7",
            started_at=_at(20, 13), parent_id=brew.id,
        )
        s.commit()
        brew_id = brew.id
    review = client.get(f"/batches/{brew_id}/delete")
    assert "also deletes 1 step inside" in review.text


def test_a_batch_a_transfer_points_at_cant_be_deleted(client, world):
    factory, ids = world
    with factory() as s:
        move = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Move", started_at=_at(12),
            source_event_frame_id=ids["running"],
        )
        s.commit()
        move_id = move.id
    response = client.get(f"/batches/{ids['running']}/delete")
    assert response.status_code == 409
    assert 'name="token"' not in response.text
    assert f'href="/batches/{move_id}"' in response.text
    assert "delete Fermentation “Batch 1240” yet" in response.text
    assert (
        "Fermentation “Move” on FV03 has it as its source. "
        "Unlink or delete Fermentation “Move” first." in response.text
    )
    assert "press Source / Destination, and choose “No source”" in (
        response.text
    )
    assert _frame(factory, ids["running"]) is not None


def test_a_delete_blocked_twice_says_which_end_each_is(client, world):
    factory, ids = world
    with factory() as s:
        create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Move", started_at=_at(12),
            source_event_frame_id=ids["running"],
        )
        create_event_frame(
            s, ids["fv02"], ids["fermentation"], "Back", started_at=_at(12),
            destination_event_frame_id=ids["running"],
        )
        s.commit()
    page = client.get(f"/batches/{ids['running']}/delete").text
    assert "These batches have it, or a step inside it, as their" in page
    assert "Fermentation “Move” on FV03 · source</a>" in page
    assert "Fermentation “Back” on FV02 · destination</a>" in page


def test_delete_needs_the_token(client, world):
    factory, ids = world
    response = client.post(
        f"/batches/{ids['finished']}/delete", data={"token": "forged"}
    )
    assert response.status_code == 409
    assert _frame(factory, ids["finished"]) is not None


def test_a_pass_works_once_whichever_form_spends_it(client, world):
    factory, ids = world
    token = _token(client.get(f"/batches/{ids['finished']}/delete").text)
    other = client.post(
        f"/batches/{ids['running']}/close",
        data={"ended_at": "2026-01-20T10:00", "token": token},
    )
    assert other.status_code == 303
    again = client.post(
        f"/batches/{ids['finished']}/delete", data={"token": token}
    )
    assert again.status_code == 409
    assert _frame(factory, ids["finished"]) is not None


def test_several_open_forms_each_work(client, world):
    factory, ids = world
    close = _token(client.get(f"/batches/{ids['running']}/close").text)
    edit = _token(client.get(f"/batches/{ids['finished']}/edit").text)
    renamed = client.post(
        f"/batches/{ids['finished']}/edit",
        data={
            "name": "Renamed",
            "started_at": "2026-01-01T06:00",
            "ended_at": "2026-01-05T06:00",
            "token": edit,
        },
    )
    assert renamed.status_code == 303
    closed = client.post(
        f"/batches/{ids['running']}/close",
        data={"ended_at": "2026-01-20T10:00", "token": close},
    )
    assert closed.status_code == 303
    assert _frame(factory, ids["running"]).ended_at is not None


def test_only_the_most_recent_passes_are_kept(client, world):
    factory, ids = world
    url = f"/batches/{ids['running']}/close"
    oldest = _token(client.get(url).text)
    for _ in range(KEPT_PASSES):
        client.get(url)
    response = client.post(
        url, data={"ended_at": "2026-01-20T10:00", "token": oldest}
    )
    assert response.status_code == 409
    assert "Nothing was saved" in response.text
    assert 'value="2026-01-20T10:00"' in response.text
    assert _frame(factory, ids["running"]).ended_at is None


# -- who may do it ---------------------------------------------------------


@pytest.mark.parametrize(
    "method, path, data",
    [
        ("get", "/equipment/{other_tank}/start?type_id={other_type}", None),
        ("post", "/equipment/{other_tank}/start", {"type_id": "{other_type}"}),
        ("get", "/batches/{other_batch}/close", None),
        ("post", "/batches/{other_batch}/close", {}),
        ("get", "/batches/{other_batch}/reopen", None),
        ("post", "/batches/{other_batch}/reopen", {}),
        ("get", "/batches/{other_batch}/edit", None),
        ("post", "/batches/{other_batch}/edit", {}),
        ("get", "/batches/{other_batch}/transfer", None),
        ("post", "/batches/{other_batch}/transfer", {}),
        ("get", "/batches/{other_batch}/delete", None),
        ("post", "/batches/{other_batch}/delete", {}),
    ],
)
def test_another_companys_batches_read_as_not_found(
    client, world, method, path, data
):
    factory, ids = world
    url = path.format(**ids)
    if data is None:
        response = client.get(url)
    else:
        filled = {k: v.format(**ids) for k, v in data.items()}
        response = client.post(url, data=filled)
    assert response.status_code == 404
    assert "Secret" not in response.text
    assert _frame(factory, ids["other_batch"]).name == "Secret 1"


def test_another_companys_type_cant_be_started_on_my_vessel(client, world):
    factory, ids = world
    before = len(_frames(factory))
    response = client.post(
        f"/equipment/{ids['fv03']}/start",
        data=_start_data(ids, type_id=str(ids["other_type"])),
    )
    assert response.status_code == 404
    assert len(_frames(factory)) == before


@pytest.mark.parametrize("field", ["parent_id", "source_id", "destination_id"])
def test_another_companys_batch_cant_be_linked_when_starting(
    client, world, field
):
    factory, ids = world
    before = len(_frames(factory))
    response = client.post(
        f"/equipment/{ids['fv03']}/start",
        data=_start_data(ids, **{field: str(ids["other_batch"])}),
    )
    assert response.status_code == 404
    assert len(_frames(factory)) == before


def test_another_companys_batch_cant_be_linked_later(client, world):
    factory, ids = world
    response = client.post(
        f"/batches/{ids['running']}/transfer",
        data={"source_id": str(ids["other_batch"]), "destination_id": ""},
    )
    assert response.status_code == 404
    assert _frame(factory, ids["running"]).source_event_frame_id is None


def test_a_site_restricted_user_cant_change_another_site(world):
    factory, ids = world
    client = _client(factory, "atl@brewery.com")
    assert client.get(f"/batches/{ids['running']}/close").status_code == 404
    response = client.post(
        f"/batches/{ids['running']}/close",
        data={"ended_at": "2026-01-20T10:00"},
    )
    assert response.status_code == 404
    assert _frame(factory, ids["running"]).ended_at is None


def test_signed_out_writes_go_to_sign_in_and_change_nothing(world):
    factory, ids = world
    anonymous = TestClient(
        create_app(_SETTINGS, factory),
        base_url=_SETTINGS.base_url,
        follow_redirects=False,
    )
    response = anonymous.post(
        f"/batches/{ids['finished']}/delete", data={"token": "x"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert _frame(factory, ids["finished"]) is not None


def test_someone_deactivated_mid_review_cant_confirm(client, world):
    factory, ids = world
    url = f"/batches/{ids['finished']}/delete"
    token = _token(client.get(url).text)
    with factory() as s:
        s.scalar(
            select(User).where(User.email == "sam@brewery.com")
        ).is_active = False
        s.commit()
    response = client.post(url, data={"token": token})
    assert response.status_code == 403
    assert _frame(factory, ids["finished"]) is not None


def test_typed_text_is_escaped_when_a_form_comes_back(client, world):
    _, ids = world
    shown = _press(
        client,
        f"/equipment/{ids['fv03']}/start",
        _start_data(
            ids, name="<script>x</script>", started_at="2099-01-01T10:00"
        ),
    )
    assert shown.status_code == 200
    assert "<script>x</script>" not in shown.text


def test_the_batch_page_offers_what_fits_its_state(client, world):
    _, ids = world
    running = client.get(f"/batches/{ids['running']}").text
    assert f"/batches/{ids['running']}/close" in running
    assert "/reopen" not in running
    finished = client.get(f"/batches/{ids['finished']}").text
    assert f"/batches/{ids['finished']}/reopen" in finished
    assert "/close" not in finished


def test_a_crafted_notice_cant_put_words_on_the_page(client, world):
    _, ids = world
    page = client.get(
        f"/batches/{ids['running']}", params={"done": "Send money"}
    ).text
    assert "Send money" not in page
    assert 'class="notice"' not in page


def test_closing_a_batch_a_transfer_runs_through_is_refused(client, world):
    factory, ids = world
    with factory() as s:
        create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Move", started_at=_at(12),
            source_event_frame_id=ids["running"],
        )
        s.commit()
    response = _press(
        client,
        f"/batches/{ids['running']}/close",
        {"ended_at": "2026-01-20T10:00"},
    )
    assert response.status_code == 400
    assert 'class="error"' in response.text
    assert _frame(factory, ids["running"]).ended_at is None


# -- batch properties ------------------------------------------------------


def _give_brands(factory, ids):
    """A Brand list, required on Brew and Fermentation."""
    from brewerypi.services import create_lookup, create_lookup_value

    with factory() as s:
        enterprise_id = s.get(Site, ids["spr"]).enterprise_id
        brand = create_lookup(s, enterprise_id, "Brand")
        for name in ("Lager", "IPA"):
            create_lookup_value(s, brand.id, name)
        made = [
            create_event_frame_attribute_template(
                s, ids[key], "Brand", lookup_id=brand.id,
                is_property=True, is_required=True,
            )
            for key in ("brew", "fermentation")
        ]
        s.commit()
        return made[1].id


def _brand_of(factory, frame_id):
    from brewerypi.services import event_frame_property_values

    with factory() as s:
        return event_frame_property_values(s, frame_id).get("Brand")


def test_a_batch_starts_with_its_brand(client, world):
    factory, ids = world
    field = f"property_{_give_brands(factory, ids)}"
    url = f"/equipment/{ids['fv03']}/start"
    form = client.get(url, params={"type_id": ids["fermentation"]}).text
    assert f'name="{field}"' in form and "<option>Lager</option>" in form
    refused = _press(client, url, _start_data(ids))
    assert refused.status_code == 400
    assert "A Fermentation needs a Brand." in refused.text
    assert not [f for f in _frames(factory) if f.name == "Batch 1241"]
    started = _press(client, url, _start_data(ids, **{field: "Lager"}))
    assert started.status_code == 303
    made = next(f for f in _frames(factory) if f.name == "Batch 1241")
    assert _brand_of(factory, made.id) == "Lager"
    page = client.get(f"/batches/{made.id}").text
    assert "<option selected>Lager</option>" in page
    assert "Not set up on" not in page  # a property is not a measurement
    assert "Lager · Started" in client.get(f"/equipment/{ids['fv03']}").text


def test_a_batch_from_before_the_brand_shows_it_unset(client, world):
    factory, ids = world
    _give_brands(factory, ids)
    page = client.get(f"/batches/{ids['running']}").text
    assert "Not set." in page and "Choose one</option>" in page


def test_the_brand_is_changed_on_the_edit_page(client, world):
    factory, ids = world
    field = f"property_{_give_brands(factory, ids)}"
    url = f"/batches/{ids['finished']}/edit"
    data = {
        "name": "Batch 1239",
        "started_at": "2026-01-01T06:00",
        "ended_at": "2026-01-05T06:00",
        field: "IPA",
    }
    assert _press(client, url, data).status_code == 303
    assert _brand_of(factory, ids["finished"]) == "IPA"
    assert _frame(factory, ids["finished"]).name == "Batch 1239"
    again = _press(client, url, data)
    assert "Nothing has changed." in again.text
    cleared = _press(client, url, {**data, field: ""})
    assert "A Fermentation needs a Brand." in cleared.text
    assert _brand_of(factory, ids["finished"]) == "IPA"


def test_two_brands_into_one_fermenter_warn_once(client, world):
    factory, ids = world
    _give_brands(factory, ids)
    with factory() as s:
        fermentation = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "FV03 batch",
            started_at=_at(12), properties={"Brand": "Lager"},
        )
        frames = {}
        for brand, hour in (("Lager", 6), ("IPA", 10)):
            brew = create_event_frame(
                s, ids["bh1"], ids["brew"], f"{brand} brew",
                started_at=_at(13, hour), properties={"Brand": brand},
            )
            frames[brand] = create_event_frame(
                s, ids["wc1"], ids["cooling"], f"{brand} knockout",
                started_at=_at(13, hour + 1), ended_at=_at(13, hour + 2),
                parent_id=brew.id,
                destination_event_frame_id=(
                    fermentation.id if brand == "Lager" else None
                ),
            )
        s.commit()
        cooling_id = frames["IPA"].id
        fermentation_id = fermentation.id
    url = f"/batches/{cooling_id}/transfer"
    data = {"destination_id": str(fermentation_id)}
    shown = _press(client, url, data)
    assert shown.status_code == 200
    assert "IPA brew is IPA" in html.unescape(shown.text)
    assert _frame(factory, cooling_id).destination_event_frame_id is None
    saved = _again(client, url, data, shown)
    assert saved.status_code == 303
    assert _frame(factory, cooling_id).destination_event_frame_id == (
        fermentation_id
    )


def _give_extract(factory, ids, decimal_places=None):
    """Batch size and OE properties on Fermentation, and Extract
    calculated from them. Returns their attribute template ids."""
    with factory() as s:
        made = {
            name: create_event_frame_attribute_template(
                s, ids["fermentation"], name, is_property=True
            ).id
            for name in ("Batch size", "OE")
        }
        made["Extract"] = create_event_frame_attribute_template(
            s, ids["fermentation"], "Extract", is_property=True,
            calculation="Batch_size * OE", decimal_places=decimal_places,
        ).id
        s.commit()
        return made


def test_a_calculated_property_is_not_asked_for_but_shown(client, world):
    factory, ids = world
    made = _give_extract(factory, ids)
    url = f"/equipment/{ids['fv03']}/start"
    form = client.get(url, params={"type_id": ids["fermentation"]}).text
    assert f'name="property_{made["OE"]}"' in form
    assert f'name="property_{made["Extract"]}"' not in form
    started = _press(
        client,
        url,
        _start_data(
            ids,
            **{
                f"property_{made['Batch size']}": "30",
                f"property_{made['OE']}": "12",
            },
        ),
    )
    assert started.status_code == 303
    batch = next(f for f in _frames(factory) if f.name == "Batch 1241")
    page = client.get(f"/batches/{batch.id}").text
    shown = page.split(">Extract</span>")[1].split("</div>")[0]
    assert "360" in shown and "Calculated from Batch size and OE" in shown
    edit = client.get(f"/batches/{batch.id}/edit").text
    assert f'name="property_{made["OE"]}"' in edit
    assert f'name="property_{made["Extract"]}"' not in edit


def test_a_calculated_property_shows_its_decimal_places(client, world):
    from brewerypi.models import Element

    factory, ids = world
    made = _give_extract(factory, ids, decimal_places=1)
    _press(
        client,
        f"/equipment/{ids['fv03']}/start",
        _start_data(
            ids,
            **{
                f"property_{made['Batch size']}": "30",
                f"property_{made['OE']}": "12.3",
            },
        ),
    )
    batch = next(f for f in _frames(factory) if f.name == "Batch 1241")
    page = client.get(f"/batches/{batch.id}").text
    shown = page.split(">Extract</span>")[1].split("</div>")[0]
    assert "369.0" in shown and "369.00" not in shown  # 369.00000000000006
    with factory() as s:
        site_id = s.get(Element, ids["fv03"]).element_template.site_id
    listed = client.get(f"/sites/{site_id}").text
    assert "369.0 · " in listed and "369.00" not in listed
    assert "12.3 · " in listed  # an entered value shows as typed


def test_a_calculated_property_with_an_input_missing_says_so(client, world):
    factory, ids = world
    _give_extract(factory, ids)
    page = client.get(f"/batches/{ids['running']}").text
    shown = page.split(">Extract</span>")[1].split("</div>")[0]
    assert "Not worked out yet" in shown
    assert "Calculated from Batch size and OE" in shown


def test_deleting_a_batch_says_its_calculated_values_go(client, world):
    factory, ids = world
    with factory() as s:
        create_event_frame_attribute_template(
            s, ids["fermentation"], "OE", is_property=True
        )
        create_event_frame_attribute_template(
            s, ids["fermentation"], "Gravity"
        )
        create_event_frame_attribute_template(
            s, ids["fermentation"], "ADF",
            calculation="(OE - Gravity) / OE * 100",
        )
        s.commit()
    review = client.get(f"/batches/{ids['finished']}/delete").text
    assert (
        "Readings and measurements are kept, except ADF, calculated for "
        "this batch." in review
    )


# -- required ends ----------------------------------------------------------


def _require(factory, ids, **flags):
    """Make a Fermentation's ends required (it may link to its own kind)."""
    with factory() as s:
        update_event_frame_template(s, ids["fermentation"], **flags)
        s.commit()


def test_a_required_source_is_asked_for_at_the_start(client, world):
    factory, ids = world
    _require(factory, ids, is_source_required=True)
    url = f"/equipment/{ids['fv03']}/start?type_id={ids['fermentation']}"
    page = client.get(url).text
    assert "Source (optional)" not in page
    assert '<select id="source_id" name="source_id" required>' in page
    before = len(_frames(factory))
    refused = _press(
        client, f"/equipment/{ids['fv03']}/start", _start_data(ids)
    )
    assert refused.status_code == 400
    assert "start without a source" in refused.text
    assert len(_frames(factory)) == before
    saved = _press(
        client,
        f"/equipment/{ids['fv03']}/start",
        _start_data(ids, source_id=str(ids["running"])),
    )
    assert saved.status_code == 303
    new = _frames(factory)[-1]
    assert new.source_event_frame_id == ids["running"]
    # and the transfer page offers to change it, not to clear it
    transfer = client.get(f"/batches/{new.id}/transfer").text
    assert "No source" not in transfer
    assert "No destination" in transfer


def test_a_required_destination_is_asked_for_at_the_finish(client, world):
    factory, ids = world
    with factory() as s:
        moving = create_event_frame(
            s, ids["fv03"], ids["fermentation"], "Moving", started_at=_at(12)
        ).id
        s.commit()
    url = f"/batches/{moving}/close"
    assert 'name="destination_id"' not in client.get(url).text
    _require(factory, ids, is_destination_required=True)
    page = client.get(url).text
    assert "Batch 1240" in page  # running since before it
    assert "Batch 1239" not in page  # finished before it started
    data = {"ended_at": "2026-01-13T06:00"}
    refused = _press(client, url, data)
    assert refused.status_code == 400
    assert "finish without a destination" in refused.text
    assert _frame(factory, moving).ended_at is None
    saved = _press(
        client, url, data | {"destination_id": str(ids["running"])}
    )
    assert saved.status_code == 303
    done = _frame(factory, moving)
    assert done.ended_at == _at(13)
    assert done.destination_event_frame_id == ids["running"]


def test_another_companys_batch_cant_be_the_finish_destination(client, world):
    factory, ids = world
    response = _press(
        client,
        f"/batches/{ids['running']}/close",
        {
            "ended_at": "2026-01-13T06:00",
            "destination_id": str(ids["other_batch"]),
        },
    )
    assert response.status_code == 404
    assert _frame(factory, ids["running"]).ended_at is None
