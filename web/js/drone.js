// Drone control page: live status, start/stop/change a follow session, the saved sessions list
// (rename and delete), and the emergency stop.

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
text("session-name-label", MESSAGES.sessionNameLabel);
text("new-distance-label", MESSAGES.newDistanceLabel);
text("new-height-label", MESSAGES.newHeightLabel);
text("update-settings", MESSAGES.updateSettingsButton);
text("history-title", MESSAGES.historyTitle);
text("history-help", MESSAGES.historyHelp);
text("history-empty", MESSAGES.historyEmpty);
text("col-name", MESSAGES.colName);
text("col-started", MESSAGES.colStarted);
text("col-state", MESSAGES.colState);
text("col-distance", MESSAGES.colDistance);
text("col-height", MESSAGES.colHeight);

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
  document.getElementById("settings-form").hidden = !running;
  if (!session) return;

  if (running) {
    document.getElementById("new-distance").value = session.distance_m;
    document.getElementById("new-height").value = session.height_m;
  }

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
  const name = document.getElementById("session-name").value.trim();

  if (name.length > 80) {
    showMessage("session-message", MESSAGES.nameRequired);
    return;
  }
  showMessage("session-message", "");
  button.disabled = true;
  button.textContent = MESSAGES.working;
  try {
    const session = await Api.startSession(name, distance, height);
    sessionId = session.id;
    saveSessionId(sessionId);
    showSession(session);
    showMessage("session-message", MESSAGES.sessionStarted, false);
    document.getElementById("session-name").value = "";
    loadHistory();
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
    loadHistory();
  } catch (err) {
    // e.g. the landing command didn't reach the drone; the API says to use the remote controller
    showMessage("session-message", err.message);
  } finally {
    button.disabled = false;
    button.textContent = MESSAGES.stopButton;
  }
});

// Change distance or height while the session runs (PATCH). The API checks the safety limits too.
document.getElementById("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!sessionId) return;
  const updateButton = document.getElementById("update-settings");
  const distance_m = Number(document.getElementById("new-distance").value);
  const height_m = Number(document.getElementById("new-height").value);

  showMessage("session-message", "");
  updateButton.disabled = true;
  updateButton.textContent = MESSAGES.working;
  try {
    showSession(await Api.updateSession(sessionId, { distance_m, height_m }));
    showMessage("session-message", MESSAGES.settingsUpdated, false);
    loadHistory();
  } catch (err) {
    showMessage("session-message", err.message);
  } finally {
    updateButton.disabled = false;
    updateButton.textContent = MESSAGES.updateSettingsButton;
  }
});

// ---------------------------------------------------------------- saved sessions (list, rename, delete)

function formatStarted(iso) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString();
}

function cell(row, value) {
  const td = document.createElement("td");
  td.textContent = value;
  row.appendChild(td);
  return td;
}

function smallButton(label, onClick) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "secondary";
  b.textContent = label;
  b.addEventListener("click", onClick);
  return b;
}

// Swaps the name cell for a small form; the name goes in as text, never as HTML.
function startRename(session, nameCell) {
  const form = document.createElement("form");
  form.className = "inline-form";
  const input = document.createElement("input");
  input.type = "text";
  input.maxLength = 80;
  input.value = session.name;
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "secondary";
  save.textContent = MESSAGES.saveButton;
  const cancel = smallButton(MESSAGES.cancelButton, () => loadHistory());

  form.append(input, save, cancel);
  nameCell.replaceChildren(form);
  input.focus();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = input.value.trim();
    if (name.length < 1 || name.length > 80) {
      showMessage("history-message", MESSAGES.nameRequired);
      return;
    }
    save.disabled = true;
    save.textContent = MESSAGES.working;
    try {
      await Api.updateSession(session.id, { name });
      showMessage("history-message", MESSAGES.sessionRenamed, false);
      loadHistory();
    } catch (err) {
      showMessage("history-message", err.message);
      save.disabled = false;
      save.textContent = MESSAGES.saveButton;
    }
  });
}

async function deleteSavedSession(session, deleteButton) {
  if (!confirm(MESSAGES.confirmDelete)) return;
  deleteButton.disabled = true;
  deleteButton.textContent = MESSAGES.working;
  try {
    await Api.deleteSession(session.id);
    showMessage("history-message", MESSAGES.sessionDeleted, false);
    loadHistory();
  } catch (err) {
    showMessage("history-message", err.message);
    deleteButton.disabled = false;
    deleteButton.textContent = MESSAGES.deleteButton;
  }
}

function renderHistory(sessions) {
  const rows = document.getElementById("history-rows");
  rows.replaceChildren();
  document.getElementById("history-table").hidden = sessions.length === 0;
  document.getElementById("history-empty").hidden = sessions.length !== 0;

  for (const session of sessions) {
    const tr = document.createElement("tr");
    const nameCell = cell(tr, session.name);
    cell(tr, formatStarted(session.created_at));
    cell(tr, MESSAGES.sessionStates[session.state] || session.state);
    cell(tr, `${session.distance_m} m`);
    cell(tr, `${session.height_m} m`);

    const actions = cell(tr, "");
    actions.className = "actions";
    actions.appendChild(smallButton(MESSAGES.renameButton, () => startRename(session, nameCell)));
    // The API refuses to delete a running session, so the button only appears once it has ended.
    if (session.state === "finished") {
      const del = smallButton(MESSAGES.deleteButton, () => deleteSavedSession(session, del));
      actions.appendChild(del);
    }
    rows.appendChild(tr);
  }
}

async function loadHistory() {
  try {
    renderHistory(await Api.listSessions());
  } catch (err) {
    showMessage("history-message", err.message);
  }
}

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
    loadHistory();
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
  loadHistory();

  // Poll only while the tab is visible; every request counts towards the user's API calls.
  setInterval(() => {
    if (document.visibilityState !== "visible") return;
    refreshStatus();
    if (sessionId) refreshSession();
  }, POLL_MS);
}

loadPage();
