"""One GitHub issue for each incident.

Every change is saved to a file before anyone is told that it arrived. A thread copies the saved
incidents to GitHub and repeats that until GitHub accepts them. The same code runs in two places:

- The bot in the cluster gets webhooks from Alertmanager, which repeats them until the bot answers.
- The outside check runs on the laptop. It watches the heartbeat of the bot, and so notices when
  Prometheus, Alertmanager, the bot or the whole cluster stops.
"""

import fcntl
import json
import logging
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from tickets.http import serving

ALWAYS_FIRING = "AlwaysFiring"
# Without the alerts that Alertmanager holds back, see deploy/monitoring/values.yaml. The alert
# that explains them may start up to 2 minutes later.
HISTORY = """
ALERTS{alertstate="firing", severity=~"sev.*"}
unless (
  ALERTS{alertname="MonitoringDataMissing", source=~"api|worker"}
  and on()
  last_over_time(ALERTS{alertname=~"ApiDown|OrderBacklog", alertstate="firing"}[4m] offset -2m)
)
"""
HISTORY_STEP = 15
# An alert that is away for longer has cleared. Alertmanager looks at each group every 30 seconds,
# so it reports an alert that comes back after this time.
AWAY = 45
FROM_HISTORY = "Found later in the history of Prometheus"
RETRY_SECONDS = 2.0
RETRY_LIMIT = 60
# An expired token must not wait for the next incident to be noticed.
TOKEN_CHECK_SECONDS = 300
RUNBOOKS = "https://github.com/ryugA17/ticket-sales-devops/blob/main/docs/runbooks"
DASHBOARD = "http://127.0.0.1:3000/d/tickets"
SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    alert TEXT NOT NULL,
    severity TEXT NOT NULL,
    summary TEXT NOT NULL,
    started REAL NOT NULL,
    ended REAL,
    notifications INTEGER NOT NULL DEFAULT 1,
    issue INTEGER,
    version INTEGER NOT NULL DEFAULT 1,
    sent_version INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_incident ON incidents (alert) WHERE ended IS NULL;
CREATE TABLE IF NOT EXISTS history (checked_until REAL NOT NULL);
CREATE TABLE IF NOT EXISTS heartbeat (at INTEGER NOT NULL);
"""

log = logging.getLogger("tickets.incidents")


@dataclass(frozen=True)
class Incident:
    id: int
    alert: str
    severity: str
    summary: str
    started: float
    ended: float | None
    notifications: int
    issue: int | None
    version: int


class Store:
    """Incidents in a SQLite file. Each call is one transaction, so two pods may share it."""

    def __init__(self, file: Path):
        self.file = file
        with self._transaction() as db:
            for statement in SCHEMA.split(";"):
                db.execute(statement)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.file, timeout=10, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        finally:
            db.close()

    def firing(self, alert: str, severity: str, summary: str, started: float) -> None:
        with self._transaction() as db:
            repeated = db.execute(
                "UPDATE incidents SET notifications = notifications + 1, version = version + 1,"
                " summary = ? WHERE alert = ? AND ended IS NULL",
                (summary, alert),
            ).rowcount
            # An old message can arrive after the end of its incident.
            db.execute(
                "INSERT INTO incidents (alert, severity, summary, started) SELECT ?, ?, ?, ?"
                " WHERE NOT ? AND NOT EXISTS"
                " (SELECT 1 FROM incidents WHERE alert = ? AND (ended > ? OR started = ?))",
                (alert, severity, summary, started, repeated, alert, started, started),
            )

    def resolved(self, alert: str, ended: float) -> None:
        """An end before the start belongs to an earlier incident, already closed by another pod."""
        with self._transaction() as db:
            db.execute(
                "UPDATE incidents SET ended = ?, version = version + 1"
                " WHERE alert = ? AND ended IS NULL AND started <= ?",
                (ended, alert, ended),
            )

    def open(self) -> dict[str, float]:
        """The start of each incident that is not over."""
        with self._transaction() as db:
            return dict(db.execute("SELECT alert, started FROM incidents WHERE ended IS NULL"))

    def missed(self, alert: str, severity: str, started: float, ended: float) -> None:
        """Add an incident that is over, unless a known one overlaps it.

        Prometheus may show an alert for one more step after the end that it reported.
        """
        with self._transaction() as db:
            db.execute(
                "INSERT INTO incidents (alert, severity, summary, started, ended)"
                " SELECT ?, ?, ?, ?, ?"
                " WHERE NOT EXISTS (SELECT 1 FROM incidents WHERE alert = ?"
                " AND started <= ? AND coalesce(ended, ?) + ? >= ?)",
                (
                    alert,
                    severity,
                    FROM_HISTORY,
                    started,
                    ended,
                    alert,
                    ended,
                    ended,
                    HISTORY_STEP,
                    started,
                ),
            )

    def unsent(self) -> list[Incident]:
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, alert, severity, summary, started, ended, notifications, issue, version"
                " FROM incidents WHERE sent_version < version ORDER BY id"
            )
            return [Incident(*row) for row in rows]

    def sent(self, incident: Incident, issue: int) -> None:
        with self._transaction() as db:
            db.execute(
                "UPDATE incidents SET issue = ?, sent_version = ? WHERE id = ?",
                (issue, incident.version, incident.id),
            )

    def beat(self, at: int) -> None:
        """Saved like an incident, so the heartbeat stops when incidents cannot be saved."""
        with self._transaction() as db:
            db.execute("DELETE FROM heartbeat")
            db.execute("INSERT INTO heartbeat VALUES (?)", (at,))

    def last_beat(self) -> int:
        with self._transaction() as db:
            return db.execute("SELECT at FROM heartbeat").fetchone()[0]

    def checked_until(self, at: float | None = None) -> float | None:
        """Up to when the history of Prometheus was read. Give a time to change it."""
        with self._transaction() as db:
            if at is not None:
                db.execute("DELETE FROM history")
                db.execute("INSERT INTO history VALUES (?)", (at,))
            row = db.execute("SELECT checked_until FROM history").fetchone()
            return row and row[0]


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would send the token to another address."""

    def redirect_request(self, *_: object) -> None:
        return None


def _refuses_token(error: urllib.error.HTTPError, kind: str) -> bool:
    if error.code == 403:  # also the answer to too many requests
        headers = error.headers
        return not (
            "Retry-After" in headers
            or headers.get("X-RateLimit-Remaining") == "0"
            or b"rate limit" in error.read()
        )
    # 404 is the answer to a token without access to this repository.
    return error.code == 401 or (error.code == 404 and kind == "read")


class GitHub:
    def __init__(
        self,
        url: str,
        repository: str,
        token_file: Path,
        on_rejected: Callable[[], bool] = lambda: True,
    ):
        """`on_rejected` is called again at each check of the token until it returns True."""
        self._refused: set[str] = set()
        self._told = False
        self._on_rejected = on_rejected
        self._issues = f"{url}/repos/{repository}/issues"
        self._token_file = token_file
        self._opener = urllib.request.build_opener(_NoRedirects)

    def _call(self, method: str, url: str, content: dict | None = None):
        # Read each time, so a new token needs no restart.
        token = self._token_file.read_text().strip()
        request = urllib.request.Request(  # noqa: S310
            url,
            method=method,
            data=json.dumps(content).encode() if content else None,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ticket-sales-incident-bot",
            },
        )
        kind = "read" if method == "GET" else "write"
        try:
            with self._opener.open(request, timeout=10) as reply:
                answer = json.load(reply)
        except urllib.error.HTTPError as error:
            if _refuses_token(error, kind):
                self._refused.add(kind)
            raise
        self._refused -= {kind, "read"}
        return answer

    @property
    def rejected(self) -> bool:
        return bool(self._refused)

    def check_token(self) -> None:
        """Try to read. A token that can read but not write shows only when an issue is written."""
        try:
            self._call("GET", f"{self._issues}?per_page=1")
        except Exception as error:
            code = getattr(error, "code", "")
            log.warning("cannot check the token: %s %s", type(error).__name__, code)
        if not self.rejected:
            self._told = False
        elif not self._told:
            self._told = self._on_rejected()

    def write(self, incident: Incident) -> int:
        """Make the issue match the incident. Doing it twice changes nothing."""
        mark = f"<!-- incident {incident.alert} {incident.started:.0f} -->"
        content = {
            "title": f"[{incident.severity.upper()}] {incident.alert}",
            "body": f"{describe(incident)}\n\n{mark}\n",
        }
        number = incident.issue or self._find(mark, incident.started)
        if number is None:
            labels = ["incident", incident.severity]
            number = self._call("POST", self._issues, content | {"labels": labels})["number"]
            if incident.ended is None:
                return number
        if incident.ended is not None:
            content["state"] = "closed"
        self._call("PATCH", f"{self._issues}/{number}", content)
        return number

    def _find(self, mark: str, started: float) -> int | None:
        """GitHub may have created the issue although its reply never arrived."""
        since = datetime.fromtimestamp(started - 3600, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        query = urllib.parse.urlencode({"state": "all", "since": since, "per_page": 100})
        for issue in self._call("GET", f"{self._issues}?{query}"):
            if mark in (issue["body"] or ""):
                return issue["number"]
        return None


def describe(incident: Incident) -> str:
    def show(at: float) -> str:
        return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")

    facts = [("Alert started", show(incident.started))]
    if incident.ended is not None:
        minutes, seconds = divmod(round(incident.ended - incident.started), 60)
        facts += [("Recovered", show(incident.ended)), ("Lasted", f"{minutes} min {seconds} s")]
    facts += [
        ("Severity", incident.severity.upper()),
        ("Notifications", str(incident.notifications)),
        ("Runbook", f"{RUNBOOKS}/{incident.alert}.md"),
        ("Dashboard", f"{DASHBOARD}, after `make dashboard`"),
    ]
    rows = "\n".join(f"| {name} | {value} |" for name, value in facts)
    return (
        f"{incident.summary}\n\n| | |\n| --- | --- |\n{rows}\n\n"
        "Write notes as comments. The bot replaces this text."
    )


@contextmanager
def pushing(store: Store, github: GitHub, stopping: threading.Event) -> Iterator[None]:
    """Copy incidents to GitHub in the background until the block ends."""
    done = threading.Event()

    def push() -> None:
        # During a rollout two pods run. Only the holder of this lock writes to GitHub.
        with open(f"{store.file}.lock", "w") as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if done.wait(0.2):
                        return
            # The failed attempts of each incident and when to try again. One that GitHub never
            # accepts must not hold up the others.
            waiting: dict[int, tuple[int, float]] = {}
            next_check = 0.0
            while not (done.is_set() or stopping.is_set()):
                failed = False
                try:
                    incidents = store.unsent()
                except sqlite3.Error as error:
                    log.error("cannot read the incidents: %s", error)
                    incidents = []
                    done.wait(RETRY_SECONDS)
                for incident in incidents:
                    failures, retry_at = waiting.get(incident.id, (0, 0.0))
                    if time.monotonic() < retry_at:
                        continue
                    if _push_one(store, github, incident):
                        waiting.pop(incident.id, None)
                        continue
                    failed = True
                    delay = min(RETRY_LIMIT, RETRY_SECONDS * 2 ** min(failures + 1, 10))
                    waiting[incident.id] = (failures + 1, time.monotonic() + delay)
                if failed or time.monotonic() >= next_check:
                    github.check_token()
                    next_check = time.monotonic() + TOKEN_CHECK_SECONDS
                done.wait(min(0.5, RETRY_SECONDS))

    thread = threading.Thread(target=push, name="github", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=15)


def _push_one(store: Store, github: GitHub, incident: Incident) -> bool:
    try:
        try:
            issue = github.write(incident)
        except urllib.error.HTTPError as error:
            if error.code != 410 or not incident.issue:
                raise
            log.warning("issue %s was deleted, so it stays that way", incident.issue)
            issue = incident.issue
        store.sent(incident, issue)
    except Exception as error:
        # Only the kind of error. The message of some errors repeats the header with the token.
        code = f" {error.code}" if isinstance(error, urllib.error.HTTPError) else ""
        log.error("no issue for %s: %s%s, will retry", incident.alert, type(error).__name__, code)
        return False
    state = "open" if incident.ended is None else "closed"
    log.info("issue %s is up to date: %s, %s", issue, incident.alert, state)
    return True


def receive(store: Store, body: bytes) -> None:
    """Save one Alertmanager webhook. It holds the firing alerts with one name."""
    alerts = json.loads(body)["alerts"]
    name = alerts[0]["labels"]["alertname"]
    if not re.fullmatch(r"\w+", name):  # it becomes part of a query
        raise ValueError("not the name of an alert")
    store.firing(
        name,
        alerts[0]["labels"]["severity"],
        "\n".join(sorted({alert["annotations"].get("summary", name) for alert in alerts})),
        min(_seconds(alert["startsAt"]) for alert in alerts),
    )


def _seconds(time_text: str) -> float:
    return datetime.fromisoformat(time_text).timestamp()


# From a query, a start, an end and a step to the labels and the sample times of each series.
History = Callable[[str, float, float, int], Iterable[tuple[dict[str, str], Iterable[float]]]]


def close_cleared(store: Store, history: History, now: float) -> None:
    """End the incidents whose alert has cleared in Prometheus.

    Alertmanager cannot tell. It also reports an end when Prometheus stops, and it reports none
    for an alert that it holds back, or after it lost its memory.
    """
    for alert, started in store.open().items():
        times: defaultdict[str, set[float]] = defaultdict(set)
        severity = ""
        # Ends exactly now. The pending state counts too: after a restart of Prometheus an alert
        # that never cleared is pending again.
        # Prometheus returns at most 11,000 points, so a long incident is read in longer steps.
        step = HISTORY_STEP * (1 + int((now - started) // 86_400))
        start = now - (now - started) // step * step
        query = f'ALERTS{{alertname=~"{alert}|{ALWAYS_FIRING}"}}'
        for labels, seen in history(query, start, now, step):
            if labels["alertname"] == ALWAYS_FIRING:
                times["beats"].update(seen)
            else:
                severity = labels["severity"]
                times[labels["alertstate"]].update(seen)
        there = times["firing"] | times["pending"]
        last, away = started, 0
        for at in sorted(there | times["beats"]):
            # Without a heartbeat Prometheus was down, and that says nothing about the alert.
            last, away = (max(at, started), 0) if at in there else (last, away + step)
            if away > max(AWAY, step):  # never because of one missing sample
                store.resolved(alert, last)
                again = min((at for at in times["firing"] if at > last), default=None)
                if again:
                    store.firing(alert, severity, "It came back", again)
                break


def catch_up(store: Store, history: History, now: float) -> None:
    """Find incidents that Alertmanager did not report, such as while the bot was down.

    Alertmanager does not send an alert that is over before its first delivery succeeds.
    """
    start = store.checked_until()
    if start is None:
        store.checked_until(now)
        return
    start = max(start, now - 86_400)  # Prometheus returns at most 11,000 points
    times: defaultdict[tuple[str, str], set[float]] = defaultdict(set)
    for labels, seen in history(HISTORY, start, now, HISTORY_STEP):
        times[labels["alertname"], labels["severity"]].update(seen)
    # A recent alert may still be on its way from Alertmanager.
    settled = now - 120
    until = settled
    for (alert, severity), seen in times.items():
        first = last = min(seen)
        for at in [*sorted(seen), float("inf")]:
            if at - last > AWAY:
                if last < settled:
                    store.missed(alert, severity, first, last)
                else:
                    until = min(until, first)  # read it again when it is over
                    if first < settled and alert not in store.open():
                        # Alertmanager had time to report it. It may have sent an old start time.
                        store.firing(alert, severity, FROM_HISTORY, first)
                first = at
            last = at
    store.checked_until(max(start, until))


def prometheus_history(url: str) -> History:
    def read(
        query: str, start: float, end: float, step: int
    ) -> list[tuple[dict[str, str], list[float]]]:
        query = urllib.parse.urlencode({"query": query, "start": start, "end": end, "step": step})
        with urllib.request.urlopen(f"{url}/api/v1/query_range?{query}", timeout=20) as reply:  # noqa: S310
            result = json.load(reply)["data"]["result"]
        return [(series["metric"], [at for at, _ in series["values"]]) for series in result]

    return read


def run_bot(stopping: threading.Event) -> None:
    env = os.environ
    # One file for each repository, because issue numbers mean nothing in another one.
    store = Store(Path(env["DATA_DIR"], env["GITHUB_REPOSITORY"].replace("/", "_") + ".db"))
    github = _github()

    def alerts(body: bytes) -> None:
        first = json.loads(body)["alerts"][0]
        if first["labels"]["alertname"] == ALWAYS_FIRING:
            store.beat(int(first["annotations"]["at"]))
        else:
            receive(store, body)

    routes = {
        "/healthz": lambda: b"ok",
        "/heartbeat": lambda: b"%d" % store.last_beat(),
        "/metrics": lambda: (
            b"# TYPE incident_bot_github_rejected gauge\n"
            b"incident_bot_github_rejected %d\n" % github.rejected
        ),
    }
    with (
        pushing(store, github, stopping),
        serving(int(env.get("PORT", "8000")), routes, {"/alerts": alerts}),
    ):
        while True:
            try:
                history = prometheus_history(env["PROMETHEUS_URL"])
                close_cleared(store, history, time.time())
                catch_up(store, history, time.time())
            except Exception as error:
                log.warning("cannot read the history of Prometheus: %s", error)
            if stopping.wait(HISTORY_STEP):
                return


def _github(on_rejected: Callable[[], bool] = lambda: True) -> GitHub:
    return GitHub(
        os.environ.get("GITHUB_API", "https://api.github.com"),
        os.environ["GITHUB_REPOSITORY"],
        Path(os.environ.get("GITHUB_TOKEN_FILE", "/secrets/github/token")),
        on_rejected,
    )


def outside_check(
    store: Store,
    heartbeat: Callable[[], float],
    stopping: threading.Event,
    limit: float = 180,
    every: float = 15,
    clock: Callable[[], float] = time.time,
) -> None:
    """Report an incident while the newest heartbeat is older than the limit."""
    name = "MonitoringDown"
    newest = 0.0
    began = previous = clock()
    patience = previous + limit
    while True:
        try:
            newest = max(newest, heartbeat())
        except Exception as error:
            log.warning("no heartbeat: %s %s", error, getattr(error, "stderr", None) or "")
        now = clock()
        if now - previous > every + 60:
            # The laptop slept. The cluster needs a moment to send a new heartbeat.
            patience = now + limit
        previous = now
        if now - newest < limit:
            store.resolved(name, newest)
        elif now > patience and name not in store.open():
            summary = "No heartbeat from Prometheus, Alertmanager and the incident bot"
            store.firing(name, "sev2", summary, newest or began)
        if stopping.wait(every):
            return


def cluster_heartbeat() -> float:
    """Through the Kubernetes API, so that nothing in the cluster needs an open port."""
    path = "/api/v1/namespaces/default/services/incident-bot:http/proxy/heartbeat"
    command = ["kubectl", "--context", "kind-tickets", "get", "--raw", path]
    reply = subprocess.run(command, check=True, capture_output=True, text=True, timeout=12)  # noqa: S603
    return float(reply.stdout)


def notify_rejected() -> bool:
    """A desktop notification. It stays until it is closed. False if the desktop is not ready."""
    command = [
        "notify-send", "--urgency=critical", "--app-name=ticket-sales",
        "GitHub rejects the incident token",
        "Incidents do not become issues. Create a new token and run: make github-token",
    ]  # fmt: skip
    try:
        subprocess.run(command, check=True, timeout=10)  # noqa: S603
    except (OSError, subprocess.SubprocessError) as error:
        log.error("no desktop notification: %s", type(error).__name__)
        return False
    return True


def run_outside_check(stopping: threading.Event) -> None:
    folder = Path(os.environ["DATA_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    repository = os.environ["GITHUB_REPOSITORY"].replace("/", "_")
    store = Store(folder / f"outside-check-{repository}.db")
    with pushing(store, _github(notify_rejected), stopping):
        outside_check(store, cluster_heartbeat, stopping)
