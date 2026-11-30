"""CRUD on follow sessions, stored in the follow_sessions table."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import messages
from app.db import FollowSessionRecord
from app.drone import SimulatedDrone
from app.main import create_app

from .conftest import login

SESSIONS = "/api/v1/follow-sessions"


def _start(client, **body):
    r = client.post(SESSIONS, json=body)
    assert r.status_code == 202, r.text
    return r.json()


def _finished(client, **body):
    s = _start(client, **body)
    assert client.post(f"{SESSIONS}/{s['id']}/stop").status_code == 200
    return s


def _other_user(app) -> TestClient:
    other = TestClient(app)
    other.post("/api/v1/auth/register", json={"email": "tom@example.com", "password": "secret"})
    login(other, "tom@example.com", "secret")
    return other


# --- create and read ---------------------------------------------------------

def test_start_stores_the_session_with_a_name(user_client):
    s = _start(user_client, name="  Hallway   test ")
    assert s["name"] == "Hallway test"
    assert s["state"] == "searching"
    with user_client.app.state.SessionLocal() as db:
        row = db.get(FollowSessionRecord, s["id"])
    assert row is not None and row.name == "Hallway test" and row.owner_id is not None


def test_start_without_a_name_uses_the_default(user_client):
    assert _start(user_client)["name"] == "Follow session"


def test_list_shows_only_your_sessions_newest_first(user_client):
    first = _finished(user_client, name="first")
    second = _finished(user_client, name="second")
    other = _other_user(user_client.app)
    _finished(other, name="tom's")

    names = [s["name"] for s in user_client.get(SESSIONS).json()]
    assert names == ["second", "first"]
    assert [s["id"] for s in user_client.get(SESSIONS).json()] == [second["id"], first["id"]]
    assert [s["name"] for s in other.get(SESSIONS).json()] == ["tom's"]


def test_list_needs_login(client):
    assert client.get(SESSIONS).status_code == 401


# --- update (PATCH) ----------------------------------------------------------

def test_rename_a_finished_session(user_client):
    s = _finished(user_client)
    r = user_client.patch(f"{SESSIONS}/{s['id']}", json={"name": "Gym run 2"})
    assert r.status_code == 200
    assert r.json()["name"] == "Gym run 2"
    assert user_client.get(f"{SESSIONS}/{s['id']}").json()["name"] == "Gym run 2"


def test_change_distance_and_height_while_running(user_client):
    s = _start(user_client)
    r = user_client.patch(f"{SESSIONS}/{s['id']}", json={"distance_m": 2.5, "height_m": 1.8})
    assert r.status_code == 200
    assert (r.json()["distance_m"], r.json()["height_m"]) == (2.5, 1.8)


def test_settings_outside_the_safety_limits_are_422(user_client):
    s = _start(user_client)
    for body in ({"distance_m": 9}, {"distance_m": 1.0}, {"height_m": 5}):
        assert user_client.patch(f"{SESSIONS}/{s['id']}", json=body).status_code == 422
    assert user_client.get(f"{SESSIONS}/{s['id']}").json()["distance_m"] == 2.0  # unchanged


def test_ended_session_settings_cannot_change(user_client):
    s = _finished(user_client)
    r = user_client.patch(f"{SESSIONS}/{s['id']}", json={"distance_m": 2.5})
    assert r.status_code == 409
    assert r.json()["detail"] == messages.SESSION_ENDED_SETTINGS


def test_empty_or_invalid_updates_are_422(user_client):
    s = _finished(user_client)
    url = f"{SESSIONS}/{s['id']}"
    assert user_client.patch(url, json={}).status_code == 422
    assert user_client.patch(url, json={"name": None}).status_code == 422
    assert user_client.patch(url, json={"name": "   "}).status_code == 422
    assert user_client.patch(url, json={"name": "x" * 81}).status_code == 422
    assert user_client.patch(url, json={"state": "finished"}).status_code == 422  # not editable
    assert user_client.patch(url, json={"owner_id": 2}).status_code == 422  # mass assignment blocked


# --- delete ------------------------------------------------------------------

def test_delete_a_finished_session(user_client):
    s = _finished(user_client)
    r = user_client.delete(f"{SESSIONS}/{s['id']}")
    assert r.status_code == 204
    assert r.content == b""
    assert user_client.get(f"{SESSIONS}/{s['id']}").status_code == 404
    assert user_client.delete(f"{SESSIONS}/{s['id']}").status_code == 404


def test_a_running_session_cannot_be_deleted(user_client):
    s = _start(user_client)
    r = user_client.delete(f"{SESSIONS}/{s['id']}")
    assert r.status_code == 409
    assert r.json()["detail"] == messages.SESSION_STILL_ACTIVE
    assert user_client.get(f"{SESSIONS}/{s['id']}").json()["state"] == "searching"


# --- ownership -----------------------------------------------------------------

def test_other_users_cannot_read_change_or_delete(user_client):
    s = _finished(user_client)
    other = _other_user(user_client.app)
    url = f"{SESSIONS}/{s['id']}"
    assert other.get(url).status_code == 403
    assert other.patch(url, json={"name": "mine now"}).status_code == 403
    assert other.delete(url).status_code == 403
    assert user_client.get(url).json()["name"] == "Follow session"


def test_admin_can_manage_any_session(user_client, admin_client):
    s = _finished(user_client)
    url = f"{SESSIONS}/{s['id']}"
    assert admin_client.get(url).status_code == 200
    assert admin_client.patch(url, json={"name": "checked by admin"}).status_code == 200
    assert admin_client.delete(url).status_code == 204


# --- persistence ---------------------------------------------------------------

def test_sessions_survive_a_restart_and_running_ones_are_closed(settings):
    first_app = TestClient(create_app(settings, drone=SimulatedDrone()))
    login(first_app, "john@john.com", "123")
    done = _finished(first_app, name="kept")
    running = _start(first_app, name="interrupted")

    # A new app on the same database, as after a Railway restart.
    restarted = TestClient(create_app(settings, drone=SimulatedDrone()))
    login(restarted, "john@john.com", "123")
    by_name = {s["name"]: s for s in restarted.get(SESSIONS).json()}
    assert by_name["kept"]["id"] == done["id"]
    assert by_name["interrupted"]["state"] == "finished"
    assert by_name["interrupted"]["end_reason"] == "server_restarted"
    # The drone isn't stuck as busy.
    assert restarted.post(SESSIONS, json={}).status_code == 202


def test_emergency_stop_finishes_stored_sessions(user_client):
    s = _start(user_client)
    assert user_client.post("/api/v1/drone/emergency-stop").status_code == 200
    stored = user_client.get(f"{SESSIONS}/{s['id']}").json()
    assert stored["state"] == "finished"
    assert stored["end_reason"] == "emergency_stop"
    assert stored["ended_at"] is not None


def test_deleting_a_user_deletes_their_sessions(user_client):
    from app.db import User

    s = _finished(user_client)
    with user_client.app.state.SessionLocal() as db:
        db.delete(db.scalar(select(User).where(User.email == "john@john.com")))
        db.commit()
        assert db.get(FollowSessionRecord, s["id"]) is None


def test_crud_endpoints_are_documented_and_counted(user_client, admin_client):
    spec = user_client.get("/api/v1/openapi.json").json()["paths"]
    assert {"get", "post"} <= set(spec[SESSIONS])
    assert {"get", "patch", "delete"} <= set(spec[f"{SESSIONS}/{{session_id}}"])

    s = _finished(user_client)
    user_client.patch(f"{SESSIONS}/{s['id']}", json={"name": "x"})
    user_client.delete(f"{SESSIONS}/{s['id']}")
    stats = {(e["method"], e["endpoint"]) for e in admin_client.get("/api/v1/admin/stats/endpoints").json()}
    assert ("PATCH", f"{SESSIONS}/{{session_id}}") in stats
    assert ("DELETE", f"{SESSIONS}/{{session_id}}") in stats


def test_times_are_marked_as_utc(user_client):
    """Without a time zone, browsers read the time as local and show it hours off."""
    _finished(user_client)
    stored = user_client.get(SESSIONS).json()[0]
    for key in ("created_at", "updated_at", "ended_at"):
        assert stored[key].endswith(("Z", "+00:00")), (key, stored[key])
