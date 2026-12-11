"""deploy/autodeploy.sh: crontab на mimi сам следует deploy/crontab.example, чужие задачи не трогаются."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "autodeploy.sh"
APP_DIR = "/home/deploy/florida"
BEGIN = "# >>> florida: managed by deploy/autodeploy.sh from deploy/crontab.example, do not edit >>>"
END = "# <<< florida <<<"

pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("git")), reason="нужны bash и git")

EXAMPLE = f"""# Задачи cron
PATH=/usr/local/bin:/usr/bin:/bin
2-59/3 * * * * bash {APP_DIR}/deploy/autodeploy.sh >> "$HOME/florida-deploy.log" 2>&1
17 14 * * * cd {APP_DIR} && docker compose exec -T web python manage.py send_outreach
"""
OTHERS = "*/5 * * * * bash /home/deploy/ethnicfestivals/deploy.sh\n0 3 * * * /home/deploy/luckyladybloom/backup.sh"


@pytest.fixture
def env(tmp_path):
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    def commit(example: str) -> str:
        (repo / "deploy" / "crontab.example").write_text(example)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True)
        return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    store = tmp_path / "crontab.txt"
    fake = bin_dir / "crontab"
    fake.write_text(f"""#!/usr/bin/env bash
if [ "$1" = "-l" ]; then
  [ -f "{store}" ] || {{ echo "no crontab for deploy" >&2; exit 1; }}
  cat "{store}"
else
  cat > "{store}"
fi
""")
    fake.chmod(0o755)
    # Функции скрипта без вызова main в последней строке.
    functions = SCRIPT.read_text().rsplit('\nmain "$@"; exit', 1)[0]
    lib = tmp_path / "lib.sh"
    lib.write_text(functions.replace("set -euo pipefail", "set -uo pipefail"))

    def sync(sha: str, **extra) -> None:
        environ = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}",
                   "APP_DIR": APP_DIR, **extra}
        subprocess.run(["bash", "-c", f'source "{lib}"; cd "{repo}"; sync_crontab {sha}'],
                       check=True, env=environ)

    return {"commit": commit, "sync": sync, "store": store, "log": tmp_path / "florida-deploy.log"}


def test_first_sync_keeps_other_sites_and_replaces_hand_written_florida_jobs(env):
    env["store"].write_text(f"{OTHERS}\n2-59/3 * * * * bash {APP_DIR}/deploy/autodeploy.sh >> x 2>&1\n\n")
    env["sync"](env["commit"](EXAMPLE))
    text = env["store"].read_text()
    assert text.startswith(OTHERS + "\n\n" + BEGIN)
    assert text.rstrip("\n").endswith(END)
    assert text.count("autodeploy.sh >>") == 1 and "send_outreach" in text
    assert "hand-written florida jobs replaced" in env["log"].read_text()


def test_resync_is_idempotent_and_follows_changes(env):
    env["store"].write_text(OTHERS + "\n")
    env["sync"](env["commit"](EXAMPLE))
    first = env["store"].read_text()
    env["sync"](env["commit"](EXAMPLE))  # тот же текст — файл не меняется
    assert env["store"].read_text() == first
    assert env["log"].read_text().count("crontab synced") == 1

    env["sync"](env["commit"](EXAMPLE.replace("send_outreach", "livemusic_collect")))
    text = env["store"].read_text()
    assert "livemusic_collect" in text and "send_outreach" not in text
    assert text.startswith(OTHERS + "\n\n" + BEGIN) and text.count(BEGIN) == 1


def test_empty_crontab_and_safety_guards(env):
    env["sync"](env["commit"](EXAMPLE))  # «no crontab for deploy» — ставим с нуля
    assert env["store"].read_text().startswith(BEGIN)

    before = env["store"].read_text()
    env["sync"](env["commit"](EXAMPLE.replace("autodeploy.sh", "other.sh")))  # без автодеплоя — не ставим
    assert env["store"].read_text() == before
    assert "has no autodeploy.sh line" in env["log"].read_text()

    env["sync"](env["commit"](EXAMPLE + "# x\n"), CRON_SYNC="0")  # выключено вручную
    assert env["store"].read_text() == before
