// Drone control page: live status, start/stop a follow session, and the emergency stop.

const POLL_MS = 3000;
const SESSION_KEY = "drone3pov.sessionId";

text("heading", MESSAGES.droneTitle);
text("help", MESSAGES.droneHelp);
text("estop", MESSAGES.emergencyStop);
text("estop-help", MESSAGES.emergencyHelp);
text("status-title", MESSAGES.statusTitle);
text("link-label", MESSAGES.linkLabel);
text("battery-label", MESSAGES.batteryLabel);
text("height-label", MESSAGES.heightLabel);
text("link", MESSAGES.statusUnknown);
text("session-title", MESSAGES.sessionTitle);
text("distance-label", MESSAGES.distanceLabel);
text("flight-height-label", MESSAGES.flightHeightLabel);
text("start", MESSAGES.startButton);
text("stop", MESSAGES.stopButton);
text("state-label", MESSAGES.stateLabel);
text("end-reason-label", MESSAGES.endReasonLabel);
text("no-session", MESSAGES.noSession);

// The session id is kept so a page refresh doesn't lose the running session.
// Browser storage can be unavailable (private mode), so failures are ignored.
function savedSessionId() {
  try {
    return localStorage.getItem(SESSION_KEY);
  } catch (e) {
    return null;
  }
}

function saveSessionId(id) {
  try {
    if (id) localStorage.setItem(SESSION_KEY, id);
    else localStorage.removeItem(SESSION_KEY);
  } catch (e) {
    // nothing to do; the session still works until the page is closed
  }
}

let sessionId = savedSessionId();

// ---------------------------------------------------------------- status

function showStatus(status) {
  const link = document.getElementById("link");
  link.textContent = status.link_ok ? MESSAGES.linkOk : MESSAGES.linkLost;
  link.className = "value " + (status.link_ok ? "good" : "bad");
  text("battery", status.link_ok ? `${status.battery_pct}%` : "-");
  text("height", status.link_ok ? `${status.height_m.toFixed(1)} m` : "-");

  const warning = document.getElementById("battery-warning");
  warning.textContent = MESSAGES.lowBattery;
  warning.hidden = !(status.link_ok && status.battery_pct <= 20);
}

async function refreshStatus() {
  try {
    showStatus(await Api.droneStatus());
  } catch (err) {
    if (err.status === 401) location.href = "login.html";
    showStatus({ link_ok: false });
  }
}

// ---------------------------------------------------------------- session

function showSession(session) {
  const running = session && session.state !== "finished";
  document.getElementById("start-form").hidden = !!running;
  document.getElementById("session").hidden = !session;
  document.getElementById("no-session").hidden = !!session;
  document.getElementById("stop").hidden = !running;
  if (!session) return;

  text("state", MESSAGES.sessionStates[session.state] || session.state);
  const reasonRow = document.getElementById("end-reason-row");
  reasonRow.hidden = !session.end_reason;
  text("end-reason", session.end_reason || "");
}

async function refreshSession() {
  if (!sessionId) {
    showSession(null);
    return;
  }
  try {
    const session = await Api.readSession(sessionId);
    showSession(session);
    if (session.state === "finished") {
      sessionId = null;
      saveSessionId(null);
      document.getElementById("start-form").hidden = false;
    }
  } catch (err) {
    if (err.status === 404 || err.status === 403) {
      // The server restarted or the session belongs to someone else.
      sessionId = null;
      saveSessionId(null);
      showSession(null);
    }
  }
}

document.getElementById("start-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = document.getElementById("start");
  const distance = Number(document.getElementById("distance").value);
  const height = Number(document.getElementById("flight-height").value);

  showMessage("session-message", "");
  button.disabled = true;
  button.textContent = MESSAGES.working;
  try {
    const session = await Api.startSession(distance, height);
    sessionId = session.id;
    saveSessionId(sessionId);
    showSession(session);
    showMessage("session-message", MESSAGES.sessionStarted, false);
  } catch (err) {
    showMessage("session-message", err.message);
  } finally {
    button.disabled = false;
    button.textContent = MESSAGES.startButton;
  }
});

document.getElementById("stop").addEventListener("click", async () => {
  const button = document.getElementById("stop");
  showMessage("session-message", "");
  button.disabled = true;
  button.textContent = MESSAGES.working;
  try {
    showSession(await Api.stopSession(sessionId));
    showMessage("session-message", MESSAGES.sessionStopped, false);
    sessionId = null;
    saveSessionId(null);
    document.getElementById("start-form").hidden = false;
  } catch (err) {
    // e.g. the landing command didn't reach the drone; the API says to use the remote controller
    showMessage("session-message", err.message);
  } finally {
    button.disabled = false;
    button.textContent = MESSAGES.stopButton;
  }
});

// ---------------------------------------------------------------- emergency stop

// No "are you sure?" dialog: when this is needed, every second counts.
document.getElementById("estop").addEventListener("click", async () => {
  const button = document.getElementById("estop");
  button.disabled = true;
  button.textContent = MESSAGES.stopping;
  try {
    const result = await Api.emergencyStop();
    showMessage("estop-message", result.message, false);
  } catch (err) {
    // A failed stop must never look like a working one.
    showMessage("estop-message", err.message);
  } finally {
    button.disabled = false;
    button.textContent = MESSAGES.emergencyStop;
    refreshSession();
    refreshStatus();
  }
});

// ---------------------------------------------------------------- start

async function loadPage() {
  try {
    renderNav(await Api.me());
  } catch (err) {
    renderNav(null);
    showMessage("page-message", err.status === 401 ? MESSAGES.notLoggedIn : err.message);
    return;
  }
  document.getElementById("content").hidden = false;
  refreshStatus();
  refreshSession();

  // Poll only while the tab is visible; every request counts towards the user's API calls.
  setInterval(() => {
    if (document.visibilityState !== "visible") return;
    refreshStatus();
    if (sessionId) refreshSession();
  }, POLL_MS);
}

loadPage();
