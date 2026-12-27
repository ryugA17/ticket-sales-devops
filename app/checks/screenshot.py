"""Save a picture of the main dashboard while 20 users buy. Needs Google Chrome or Chromium."""

import shutil
import subprocess
import tempfile
import time

from cluster import Cluster
from prometheus import forward
from stack import ROOT
from traffic import Traffic

OUTPUT = ROOT / "docs" / "images" / "dashboard.png"

browser = next(
    path
    for name in ("google-chrome-stable", "google-chrome", "chromium")
    if (path := shutil.which(name))
)
OUTPUT.parent.mkdir(exist_ok=True)
with (
    forward("service/monitoring-grafana", 13000, 80) as url,
    tempfile.TemporaryDirectory() as profile,
    Traffic(Cluster().new_event(1_000_000)),
):
    time.sleep(90)
    subprocess.run(
        [
            browser, "--headless", "--disable-gpu", f"--user-data-dir={profile}",
            "--window-size=1600,1440", "--hide-scrollbars", "--virtual-time-budget=20000",
            f"--screenshot={OUTPUT}", f"{url}/d/tickets?kiosk&theme=dark&from=now-15m&to=now",
        ],
        check=True, stderr=subprocess.DEVNULL, timeout=90,
    )  # fmt: skip
print(OUTPUT.relative_to(ROOT))
