# Drone3POV

A follow-me drone service: an API call starts a session, and a DJI Mavic Mini follows one consenting person from behind and records the flight.

Task board: [Trello](https://trello.com/b/CMNrwg89/drone3pov)

## Live

| What | URL | Hosted on |
| --- | --- | --- |
| Client (login, user and admin pages) | https://drone3pov.netlify.app | Netlify |
| API | https://drone3pov-production.up.railway.app | Railway, with Postgres |
| API docs (Swagger) | https://drone3pov-production.up.railway.app/doc/ | Railway |

Demo accounts: `john@john.com` / `123` (user) and `admin@admin.com` / `111` (admin).

## Folders

| Folder | What it is | Language |
| --- | --- | --- |
| [`api/`](api/) | Cloud API: follow sessions, safety limits, drone adapters | Python, FastAPI |
| [`edge/`](edge/) | Laptop beside the flight area: person detection, follow controller, recording | Python |
| [`bridge/`](bridge/) | Android app that flies the Mavic Mini through DJI's Mobile SDK | Kotlin |
| [`web/`](web/) | Console: login, landing page, session controls | Web frontend |
| [`docs/`](docs/) | Feasibility study, architecture, test logs | Markdown |

## How the parts connect

```
web console ──HTTPS──▶ api ──WebSocket──▶ edge laptop ──LAN──▶ bridge (Android phone) ──RC link──▶ Mavic Mini
```

The control loop runs on the edge laptop. The cloud API sets goals and limits and is never inside the loop.

The WebSocket between the cloud API and the edge laptop isn't built yet, so the hosted API on Railway
controls a simulated drone. For real flights, the API and the client run on the laptop next to the drone
(see below).

## Flying the real drone

1. Take the propellers off and run the simulator test in [`bridge/README.md`](bridge/README.md) first.
2. Phone plugged into the RC with the bridge app open; laptop on the same **private** Wi-Fi or hotspot
   (the bridge has no authentication, so not a shared network like BCIT's).
3. From the repo root:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\run-drone.ps1
   ```

   It asks for the bridge URL from the phone screen, checks it, starts the API with `DRONE=mini2`
   and the client, and opens the **Drone** page: live status, start/stop a session, and the
   emergency stop.
4. For following, start the edge script once the drone is airborne. Indoors use `--indoor`
   (see [`edge/README.md`](edge/README.md)).

A safety pilot holds the RC during every flight.

## Getting started

```bash
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r api/requirements.txt
cd api && ..\.venv\Scripts\python.exe -m pytest -q
```

Python 3.14 alpha doesn't work with the current FastAPI and pydantic versions, so use 3.13.
