"""Follow sessions and direct drone control. The cloud API sets goals; it never flies the control loop.

Follow sessions are stored in the follow_sessions table, so they survive restarts and can be listed,
renamed and deleted. A session that isn't finished means the drone is busy.
"""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import messages, safety
from ..db import FollowSessionRecord, User, utcnow
from ..drone import DroneUnavailable
from ..schemas import error
from ..security import get_current_user, get_db
from ..session import State

router = APIRouter(prefix="/api/v1", tags=["follow sessions"], responses={401: error("Not logged in")})

FINISHED = State.FINISHED.value
DEFAULT_NAME = "Follow session"


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    value = " ".join(value.split())  # trim and collapse whitespace, including newlines
    if not 1 <= len(value) <= 80:
        raise ValueError(messages.SESSION_NAME_INVALID)
    return value


class StartRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [
            {"name": "Hallway test", "mode": "third_person", "distance_m": 2.0, "height_m": 1.6}
        ]},
    )

    name: str | None = Field(default=None, description="Optional label, 1 to 80 characters")
    mode: Literal["third_person"] = "third_person"
    distance_m: float = Field(default=safety.DEFAULT_DISTANCE_M)
    height_m: float = Field(default=safety.DEFAULT_HEIGHT_M)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str | None) -> str | None:
        return _clean_name(value)


class UpdateRequest(BaseModel):
    """Fields left out stay as they are. Distance and height can only change while the session runs."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"name": "Gym run 2", "distance_m": 2.5}]},
    )

    name: str | None = None
    distance_m: float | None = None
    height_m: float | None = None

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str | None) -> str | None:
        return _clean_name(value)


class SessionOut(BaseModel):
    id: str
    name: str
    state: State
    mode: str
    distance_m: float
    height_m: float
    end_reason: str | None
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None


class DroneStatus(BaseModel):
    battery_pct: int
    height_m: float
    tof_mm: int | None
    link_ok: bool


class MessageOut(BaseModel):
    message: str


def _utc(value: datetime | None) -> datetime | None:
    """SQLite drops the time zone; times are always stored in UTC, so say so in the response."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _out(s: FollowSessionRecord) -> SessionOut:
    return SessionOut(
        id=s.id, name=s.name, state=State(s.state), mode=s.mode, distance_m=s.distance_m,
        height_m=s.height_m, end_reason=s.end_reason, created_at=_utc(s.created_at),
        updated_at=_utc(s.updated_at), ended_at=_utc(s.ended_at),
    )


def _finish(record: FollowSessionRecord, reason: str) -> None:
    record.state = FINISHED
    record.end_reason = reason
    record.ended_at = utcnow()


def _active_session(db: Session) -> FollowSessionRecord | None:
    return db.scalar(select(FollowSessionRecord).where(FollowSessionRecord.state != FINISHED))


def _owned_session(db: Session, session_id: str, user: User) -> FollowSessionRecord:
    record = db.get(FollowSessionRecord, session_id)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, messages.SESSION_NOT_FOUND)
    if record.owner_id != user.id and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, messages.SESSION_NOT_YOURS)
    return record


def close_orphaned_sessions(session_factory) -> int:
    """At startup, finish sessions left 'active' by a restart, so they don't keep the drone busy forever."""
    with session_factory() as db:
        result = db.execute(
            update(FollowSessionRecord)
            .where(FollowSessionRecord.state != FINISHED)
            .values(state=FINISHED, end_reason="server_restarted", ended_at=utcnow())
        )
        db.commit()
        return result.rowcount or 0


NOT_YOURS = {403: error("Not your session"), 404: error("No such session")}


@router.post("/follow-sessions", status_code=status.HTTP_202_ACCEPTED, response_model=SessionOut,
             responses={409: error("Drone already in use"), 422: error("Setting outside safety limits"),
                        503: error("The drone could not take off")})
def start_session(body: StartRequest, request: Request, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)) -> SessionOut:
    """Start a follow session. The drone takes off and searches for the subject."""
    try:
        settings = safety.validate_settings(body.mode, body.distance_m, body.height_m)
    except safety.SafetyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    state = request.app.state
    with state.lock:
        if _active_session(db) is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, messages.DRONE_BUSY)
        try:
            state.drone.connect()
            state.drone.takeoff()
        except DroneUnavailable as exc:
            # Nothing took off, so nothing is stored and the drone isn't marked busy.
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                                messages.DRONE_START_FAILED.format(reason=str(exc).rstrip("."))) from exc
        record = FollowSessionRecord(
            owner_id=user.id, name=body.name or DEFAULT_NAME, mode=settings.mode,
            distance_m=settings.distance_m, height_m=settings.height_m, state=State.SEARCHING.value,
        )
        db.add(record)
        db.commit()
    return _out(record)


@router.get("/follow-sessions", response_model=list[SessionOut])
def list_sessions(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> list[SessionOut]:
    """Your follow sessions, newest first."""
    rows = db.scalars(
        select(FollowSessionRecord)
        .where(FollowSessionRecord.owner_id == user.id)
        .order_by(FollowSessionRecord.created_at.desc())
    )
    return [_out(r) for r in rows]


@router.get("/follow-sessions/{session_id}", response_model=SessionOut, responses=NOT_YOURS)
def read_session(session_id: str, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)) -> SessionOut:
    """One of your follow sessions."""
    return _out(_owned_session(db, session_id, user))


@router.patch("/follow-sessions/{session_id}", response_model=SessionOut,
              responses={**NOT_YOURS, 409: error("Session has ended; only the name can change"),
                         422: error("Empty update, bad name, or setting outside safety limits")})
def update_session(session_id: str, body: UpdateRequest, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)) -> SessionOut:
    """Rename a session, or change its follow distance or height while it runs (within the safety limits)."""
    record = _owned_session(db, session_id, user)
    changes = body.model_dump(exclude_unset=True)
    if not changes or all(v is None for v in changes.values()):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, messages.SESSION_UPDATE_EMPTY)

    if body.distance_m is not None or body.height_m is not None:
        if record.state == FINISHED:
            raise HTTPException(status.HTTP_409_CONFLICT, messages.SESSION_ENDED_SETTINGS)
        try:
            settings = safety.validate_settings(
                record.mode,
                body.distance_m if body.distance_m is not None else record.distance_m,
                body.height_m if body.height_m is not None else record.height_m,
            )
        except safety.SafetyError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        record.distance_m, record.height_m = settings.distance_m, settings.height_m

    if body.name is not None:
        record.name = body.name
    db.commit()
    return _out(record)


@router.delete("/follow-sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT,
               responses={**NOT_YOURS, 409: error("Session still running")})
def delete_session(session_id: str, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)) -> Response:
    """Delete a finished session. A running one has to be stopped first, so the drone is never left flying."""
    record = _owned_session(db, session_id, user)
    if record.state != FINISHED:
        raise HTTPException(status.HTTP_409_CONFLICT, messages.SESSION_STILL_ACTIVE)
    db.delete(record)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/follow-sessions/{session_id}/stop", response_model=SessionOut,
             responses={**NOT_YOURS, 503: error("The landing command did not reach the drone")})
def stop_session(session_id: str, request: Request, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)) -> SessionOut:
    """Stop following and land."""
    record = _owned_session(db, session_id, user)
    with request.app.state.lock:
        if record.state != FINISHED:
            try:
                request.app.state.drone.land()
            except DroneUnavailable as exc:
                # The session stays active so the user can try again; the safety pilot lands by hand.
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                                    messages.DRONE_LAND_FAILED.format(reason=str(exc).rstrip("."))) from exc
            _finish(record, "stopped_by_user")
            db.commit()
    return _out(record)


@router.get("/drone/status", response_model=DroneStatus)
def drone_status(request: Request, _user: User = Depends(get_current_user)) -> DroneStatus:
    """Battery, height and link state. If the drone can't be reached, link_ok is false."""
    try:
        t = request.app.state.drone.telemetry()
    except DroneUnavailable:
        return DroneStatus(battery_pct=0, height_m=0.0, tof_mm=None, link_ok=False)
    return DroneStatus(battery_pct=t.battery_pct, height_m=t.height_m, tof_mm=t.tof_mm, link_ok=t.link_ok)


@router.post("/drone/emergency-stop", response_model=MessageOut,
             responses={503: error("The emergency stop did not reach the drone")})
def emergency_stop(request: Request, _user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)) -> MessageOut:
    """Stop now. Any logged-in user may press it; it skips the session lock on purpose.

    On the ground the motors stop. In the air the Mavic Mini can't cut its motors through the SDK,
    so it hovers and lands where it is. If the drone can't be reached this says so plainly
    (503), so nobody mistakes a failed stop for a working one.
    """
    try:
        request.app.state.drone.emergency_stop()
    except DroneUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            messages.DRONE_STOP_FAILED.format(reason=str(exc).rstrip("."))) from exc
    for record in db.scalars(select(FollowSessionRecord).where(FollowSessionRecord.state != FINISHED)):
        _finish(record, "emergency_stop")
    db.commit()
    return MessageOut(message=messages.DRONE_STOPPED)
