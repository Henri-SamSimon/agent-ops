"""compose_install.py against a fake server (no ssh, no docker) and a real temp git repo."""
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("compose_install",
                                              os.path.join(HERE, "..", "compose_install.py"))
CI = importlib.util.module_from_spec(spec)
spec.loader.exec_module(CI)

GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], check=True, env=GIT_ENV,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()


REAL_RUN = CI.run_local
REAL_PROJECTS = CI.PROJECTS


class FakeServer:
    """Stands in for `ssh server <cmd>`: a dict of folders, and scripted check answers."""

    def __init__(self, files, version=None, answers=None):
        self.folders = {"~/demo": dict(files)}
        if version:
            self.folders["~/demo"]["VERSION"] = (version + "\n").encode()
        self.answers = answers or {}       # marker in the command -> (rc, out)
        self.cmds = []

    def __call__(self, argv, stdin=None, timeout=None):
        if argv[0] == "git":
            return REAL_RUN(argv, stdin)
        assert argv[:-1] == CI.SSH, argv
        cmd = argv[-1]
        self.cmds.append(cmd)
        for marker, answer in self.answers.items():
            if marker in cmd:
                if isinstance(answer, BaseException):
                    raise answer
                return answer
        f = self.folders
        if cmd.endswith("docker compose config --images"):      # what compose reads from the folder
            m = re.search(rb"image: (\S+)", f["~/demo"].get(CI.OVERRIDE, b""))
            return 0, (m.group(1).decode() if m else "demo:local") + "\n"
        if m := re.fullmatch(r"mkdir (\S+)", cmd):
            if m.group(1) in f:
                return 1, "File exists"
        if m := re.match(r"mkdir -p \S+ && mv (\S+) ", cmd):       # into the trash folder
            f.pop(m.group(1), None)
        if m := re.fullmatch(r"if \[ -e (\S+)/([^/\s]+) \] \|\| .*; then head -n 1 \S+; echo; fi", cmd):
            got = f[m.group(1)].get(m.group(2))
            return 0, "" if got is None else got.decode().split("\n")[0] + "\n\n"
        if m := re.fullmatch(r"cat (\S+)/VERSION 2>/dev/null; true", cmd):
            return 0, f[m.group(1)].get("VERSION", b"").decode()
        if m := re.match(r"cd (\S+) && for f in (.*?); do", cmd):
            return 0, "".join(
                f"{hashlib.sha256(f[m.group(1)][n]).hexdigest()}  {n}\n" if n in f[m.group(1)]
                else f"MISSING  {n}\n" for n in m.group(2).split())
        if m := re.fullmatch(r"mkdir -p (\S+)", cmd):
            f.setdefault(m.group(1), {})
        elif m := re.match(r"if \[ -e (\S+)/([^/\s]+) \]; then cp -p \S+ (\S+)/[^/\s]+;(.*)", cmd):
            src, name, dst, rest = m.groups()
            if name in f[src]:
                f[dst][name] = f[src][name]
            elif " mv " in rest:
                f[dst].pop(name, None)
        elif m := re.fullmatch(r"mkdir (\S+)", cmd):
            f[m.group(1)] = {}
        elif m := re.match(r"cat > (\S+)/([^/\s]+)", cmd):
            f[m.group(1)][m.group(2)] = stdin
        elif m := re.fullmatch(r"cp -p (\S+)/([^/\s]+) (\S+)/[^/\s]+", cmd):
            f[m.group(3)][m.group(2)] = f[m.group(1)][m.group(2)]
        return 0, ""

    def ran(self, text):
        return any(text in c for c in self.cmds)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        patcher = mock.patch.object(CI, "PROJECTS", ("demo",))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.origin = os.path.basename(t) + "/origin-demo"
        origin, self.repo = os.path.join(t, "origin-demo.git"), os.path.join(t, "repo")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", origin], check=True, env=GIT_ENV)
        subprocess.run(["git", "clone", "-q", origin, self.repo], check=True, env=GIT_ENV,
                       stderr=subprocess.DEVNULL)
        git(self.repo, "checkout", "-q", "-b", "main")
        self.old = self.commit({"docker-compose.yml": b"v1\n", "run.sh": b"old\n"})
        self.new = self.commit({"run.sh": b"new\n"})
        git(self.repo, "push", "-q", "origin", "main")
        self.cfg = os.path.join(t, "projects.json")
        self.write_config()

    def commit(self, files):
        for name, data in files.items():
            with open(os.path.join(self.repo, name), "wb") as f:
                f.write(data)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c")
        return git(self.repo, "rev-parse", "HEAD")

    def write_config(self, **over):
        p = {"repo": self.repo, "origin": self.origin, "image": "demo", "service": "worker",
             "files": ["docker-compose.yml", "run.sh"],
             "pre_checks": [{"name": "pre", "cmd": "PRE-CHECK", "expect": ["^ready$"]}],
             "live": {"tries": 2, "wait_s": 0,
                      "checks": [{"name": "live", "cmd": "LIVE-CHECK", "expect": ["^up$"],
                                  "forbid": ["ERROR"]}]},
             "rollback_guard": [{"name": "guard", "cmd": "GUARD-CHECK", "expect": ["^clear"]}],
             "rollback_checks": [{"name": "old runs", "cmd": "OLD-CHECK", "expect": ["^up$"]}]}
        p.update(over)
        with open(self.cfg, "w") as f:
            json.dump({"projects": {"demo": p}}, f)

    def server(self, version="old", **answers):
        base = {"PRE-CHECK": (0, "ready\n"), "LIVE-CHECK": (0, "up\n"),
                "GUARD-CHECK": (0, "clear: nothing\n"), "OLD-CHECK": (0, "up\n")}
        base.update(answers)
        return FakeServer({"docker-compose.yml": b"v1\n", "run.sh": b"old\n"},
                          self.old if version == "old" else version, base)

    def run_install(self, srv, commit=None, name="demo", **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            job = CI.Install(name, commit or self.new, run=srv, sleep=lambda s: None,
                             config=self.cfg, **kw)
            return job, job.go()


class Flow(Base):
    def test_happy_path_installs_with_a_backup_first(self):
        srv = self.server()
        job, code = self.run_install(srv)
        self.assertEqual(code, 0, job.result)
        live = srv.folders["~/demo"]
        self.assertEqual(live["run.sh"], b"new\n")
        self.assertEqual(live["VERSION"].decode().strip(), self.new)
        self.assertEqual(srv.folders[job.bak]["run.sh"], b"old\n")
        order = [next(i for i, c in enumerate(srv.cmds) if t in c) for t in
                 ("PRE-CHECK", "cp -p ~/demo/run.sh ~/demo.backups/", f"cat > ~/demo/{CI.OVERRIDE}",
                  "compose config --images", "docker compose build", "docker compose up -d", "LIVE-CHECK", "~/_to_delete/")]
        self.assertEqual(order, sorted(order))
        self.assertFalse(srv.ran("--no-build"))
        self.assertEqual(job.tag, f"demo:{self.new[:12]}-{job.ts}")
        self.assertIn(f"image: {job.tag}\n".encode(), live[CI.OVERRIDE])
        self.assertIn("  worker:\n", live[CI.OVERRIDE].decode())
        self.assertNotIn(CI.OVERRIDE, srv.folders[job.bak])          # a first install: none before
        self.assertFalse(srv.ran("docker tag"))                      # no image name is ever moved

    def test_failed_live_check_rolls_back_and_checks_again(self):
        srv = self.server(**{"LIVE-CHECK": (0, "ERROR: restart loop\n")})
        job, code = self.run_install(srv)
        self.assertEqual(code, 4, job.result)
        live = srv.folders["~/demo"]
        self.assertEqual(live["run.sh"], b"old\n")
        self.assertEqual(live["VERSION"].decode().strip(), self.old)
        self.assertNotIn(CI.OVERRIDE, live)       # a first install: compose is back on its own image line
        self.assertFalse(srv.ran("docker tag"))
        self.assertTrue(srv.ran("docker compose up -d --no-build"))
        self.assertLess(max(i for i, c in enumerate(srv.cmds) if "--no-build" in c),
                        max(i for i, c in enumerate(srv.cmds) if "OLD-CHECK" in c))
        self.assertIn("ROLLED BACK", job.result)

    def test_backup_and_rollback_never_touch_other_files(self):
        for answers in ({}, {"LIVE-CHECK": (0, "down\n")}):
            srv = self.server(**answers)
            srv.folders["~/demo"]["worker.env"] = b"SECRET\n"
            job, code = self.run_install(srv)
            self.assertIn(code, (0, 4))
            self.assertEqual(sorted(srv.folders[job.bak]), ["VERSION", "docker-compose.yml", "run.sh"])
            self.assertEqual(srv.folders["~/demo"]["worker.env"], b"SECRET\n")
            self.assertFalse(srv.ran("cp -a"))
            self.assertFalse(srv.ran("worker.env"))
            for folder, files in srv.folders.items():
                if folder != "~/demo":
                    self.assertNotIn("worker.env", files, folder)

    def test_rollback_moves_a_file_away_that_the_new_commit_added(self):
        added = self.commit({"extra.sh": b"x\n"})
        git(self.repo, "push", "-q", "origin", "main")
        self.write_config(files=["docker-compose.yml", "run.sh", "extra.sh"])
        srv = self.server(**{"LIVE-CHECK": (0, "down\n")})
        job, code = self.run_install(srv, commit=added)
        self.assertEqual(code, 4, job.result)
        self.assertNotIn("extra.sh", srv.folders["~/demo"])
        self.assertEqual(srv.folders["~/demo"]["run.sh"], b"old\n")

    def test_each_run_builds_its_own_tag(self):
        day = datetime.datetime(2026, 12, 6, 8, 0, 0, tzinfo=datetime.timezone.utc)
        srv = self.server()
        one, code = self.run_install(srv, now=day)
        self.assertEqual(code, 0, one.result)
        two, code = self.run_install(srv, commit=self.new, now=day + datetime.timedelta(seconds=1))
        self.assertEqual(code, 0, two.result)
        self.assertNotEqual(one.tag, two.tag)                   # the same commit again: a new tag
        self.assertIn(one.tag.encode(), srv.folders[two.bak][CI.OVERRIDE])      # the state line of the way back
        self.assertIn(two.tag.encode(), srv.folders["~/demo"][CI.OVERRIDE])
        # compose would build another image (the override file is not read): stop before the build
        srv = self.server(**{"compose config --images": (0, "demo:local\n")})
        job, code = self.run_install(srv)
        self.assertEqual(code, 4, job.result)
        for word in ("compose build", "compose up", "docker tag"):
            self.assertFalse(srv.ran(word), word)
        self.assertNotIn(CI.OVERRIDE, srv.folders["~/demo"])

    def test_rollback_restores_the_old_override_file(self):
        before = (CI.HEADER + "\nservices:\n  worker:\n    image: demo:0123456789ab-20261201-000000\n").encode()
        for answers in ({"LIVE-CHECK": (0, "down\n")}, {"docker compose build": (1, "boom")}):
            srv = self.server(**answers)
            srv.folders["~/demo"][CI.OVERRIDE] = before
            job, code = self.run_install(srv)
            self.assertEqual(code, 4, job.result)
            self.assertEqual(srv.folders["~/demo"][CI.OVERRIDE], before)
            self.assertEqual(srv.folders[job.bak][CI.OVERRIDE], before)
            self.assertFalse(srv.ran("docker tag"))
        self.assertTrue(srv.ran(f"cat > ~/demo/{CI.OVERRIDE}"))

    def test_image_and_service_in_the_config_are_plain_names(self):
        for over in ({"image": "demo:local"}, {"image": "demo x"}, {"service": "w;id"}, {"service": ""},
                     {"files": ["run.sh", CI.OVERRIDE]}):
            self.write_config(**over)
            with self.assertRaises(CI.Refused, msg=str(over)):
                CI.Install("demo", self.new, config=self.cfg)

    def test_failed_build_rolls_back_too(self):
        srv = self.server(**{"docker compose build": (1, "boom")})
        job, code = self.run_install(srv)
        self.assertEqual(code, 4, job.result)
        self.assertEqual(srv.folders["~/demo"]["run.sh"], b"old\n")

    def test_failure_before_up_restores_files_without_a_recreate(self):
        with open(CI.CONFIG) as f:       # the shipped patterns, on the demo container
            real = json.load(f)["projects"]["mailbox-worker"]
        shipped = {g: json.loads(json.dumps(real[g]).replace("mailbox-worker", "demo"))
                   for g in ("rollback_checks", "no_recreate_checks")}
        self.write_config(**shipped)
        old = {".RestartCount": (0, "running restarts=3\n")}     # restarted some time in its life
        for marker in ("docker compose build", "cp -p ~/demo.new-"):
            srv = self.server(**{marker: (1, "boom")}, **old)
            job, code = self.run_install(srv)
            self.assertEqual(code, 4, marker)
            live = srv.folders["~/demo"]
            self.assertEqual(live["run.sh"], b"old\n")
            self.assertEqual(live["VERSION"].decode().strip(), self.old)
            self.assertNotIn(CI.OVERRIDE, live)
            self.assertTrue(srv.ran(".RestartCount"))
            for word in ("compose up", "--no-build", "GUARD-CHECK"):     # the old container keeps running
                self.assertFalse(srv.ran(word), (marker, word))
        srv = self.server(**{"docker compose build": (1, "boom"), ".RestartCount": (0, "exited restarts=0\n")})
        self.assertEqual(self.run_install(srv)[1], 5)                             # not running: exit 5
        up = {"docker compose up -d --force": (1, "boom")}                        # up started: recreate
        srv = self.server(**up, **{".RestartCount": (0, "running restarts=0\n")})
        self.assertEqual(self.run_install(srv)[1], 4)
        self.assertTrue(srv.ran("GUARD-CHECK") and srv.ran("--no-build"))
        self.assertEqual(self.run_install(self.server(**up, **old))[1], 5)        # restarts=0 still counts

    def test_every_exit_5_keeps_the_lock(self):
        down = {"LIVE-CHECK": (0, "down\n")}
        boom = subprocess.TimeoutExpired("ssh", 1800)
        paths = {"the guard failed": dict(down, **{"GUARD-CHECK": (0, "FOUND: x\n")}),
                 "a restore step failed": dict(down, **{"then cp -p ~/demo.backups/": (1, "disk full")}),
                 "the rollback's up failed": dict(down, **{"--no-build": (1, "boom")}),
                 "the old version does not come up": dict(down, **{"OLD-CHECK": (0, "down\n")}),
                 "a timeout in the rollback, server idle": dict(down, **{"--no-build": boom, "pgrep": (0, "IDLE\n")}),
                 "an ssh timeout, a compose command still runs": {"docker compose build": boom,
                                                                 "pgrep": (0, "BUSY\n")},
                 "no recreate, the old container is gone": {"docker compose build": (1, "boom"),
                                                           "OLD-CHECK": (0, "down\n")}}
        for what, answers in paths.items():
            srv = self.server(**answers)
            job, code = self.run_install(srv)
            self.assertEqual(code, 5, what)
            self.assertIn("~/demo.install-lock", srv.folders, what)
            self.assertFalse(srv.ran("mv ~/demo.install-lock"), what)
            self.assertIn("install lock `~/demo.install-lock` stays", job.result, what)
            job, code = self.run_install(srv)                       # the next run stops at the lock:
            self.assertEqual(code, 2, what)                         # no backup of the failed state
            self.assertIn("another install", job.result)
        for answers in ({}, down, {"docker compose build": (1, "boom")}):       # exit 0 and 4 release it
            srv = self.server(**answers)
            self.assertIn(self.run_install(srv)[1], (0, 4))
            self.assertNotIn("~/demo.install-lock", srv.folders)

    def test_an_interrupt_after_the_backup_keeps_the_lock(self):
        for marker in ("docker compose build", "docker compose up -d", "LIVE-CHECK", "--no-build"):
            answers = {marker: KeyboardInterrupt()}
            if marker == "--no-build":                                  # the interrupt hits the rollback
                answers["LIVE-CHECK"] = (0, "down\n")
            srv = self.server(**answers)
            with self.assertRaises(KeyboardInterrupt):
                self.run_install(srv)
            self.assertIn("~/demo.install-lock", srv.folders, marker)
            self.assertFalse(srv.ran("mv ~/demo.install-lock"), marker)
            job, code = self.run_install(self.unstick(srv, marker))     # the next run stops at the lock:
            self.assertEqual(code, 2, marker)                           # no backup of the failed state
            self.assertIn("another install", job.result)
        srv = self.server(**{"PRE-CHECK": KeyboardInterrupt()})         # before the backup: nothing changed,
        with self.assertRaises(KeyboardInterrupt):                      # the lock is released
            self.run_install(srv)
        self.assertNotIn("~/demo.install-lock", srv.folders)

    @staticmethod
    def unstick(srv, marker):
        del srv.answers[marker]
        return srv

    def test_rollback_that_does_not_come_up_is_exit_5(self):
        srv = self.server(**{"LIVE-CHECK": (0, "down\n"), "OLD-CHECK": (0, "down\n")})
        self.assertEqual(self.run_install(srv)[1], 5)

    def test_failed_rollback_step_is_exit_5(self):
        srv = self.server(**{"LIVE-CHECK": (0, "down\n"), "then cp -p ~/demo.backups/": (1, "disk full")})
        job, code = self.run_install(srv)
        self.assertEqual(code, 5, job.result)
        self.assertFalse(srv.ran("--no-build"))
        self.assertIn("ROLLBACK FAILED", job.result)

    def test_timeout_in_the_rollback_is_exit_5_with_a_log(self):
        boom = subprocess.TimeoutExpired("ssh", 1800)
        for marker in ("--no-build", "GUARD-CHECK", "OLD-CHECK"):
            for pgrep in ((0, "BUSY\n"), boom, (0, "IDLE\n")):      # whatever the server says
                srv = self.server(**{"LIVE-CHECK": (0, "down\n"), marker: boom, "pgrep": pgrep})
                job, code = self.run_install(srv)
                self.assertEqual(code, 5, marker)
                self.assertIn("ROLLBACK FAILED", job.result)
                self.assertIn("~/demo.install-lock", srv.folders)        # the lock stays
                self.assertFalse(srv.ran("mv ~/demo.install-lock"))
                self.assertIn("lock", job.result)
                self.assertEqual(self.run_install(srv)[1], 2)            # a second run is refused
        # through main(): the deploy log is written on this exit too
        srv = self.server(**{"LIVE-CHECK": (0, "down\n"), "--no-build": boom, "pgrep": (0, "IDLE\n")})
        logs = os.path.join(self.tmp.name, "logs")
        with mock.patch.object(CI, "run_local", srv), mock.patch.object(CI, "CONFIG", self.cfg), \
                mock.patch.object(CI.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(io.StringIO()):
            code = CI.main(["--project", "demo", "--commit", self.new, "--log-dir", logs])
        self.assertEqual(code, 5)
        (name,) = os.listdir(logs)
        with open(os.path.join(logs, name)) as f:
            self.assertIn("ROLLBACK FAILED", f.read())

    def test_any_error_after_the_backup_rolls_back(self):
        for marker in ("docker compose build", "LIVE-CHECK", "cp -p ~/demo.new-"):
            srv = self.server(**{marker: ValueError("unexpected")})
            job, code = self.run_install(srv)
            self.assertEqual(code, 4, marker)
            self.assertIn("ValueError", job.result)
            self.assertEqual(srv.folders["~/demo"]["run.sh"], b"old\n")

    def test_a_crash_before_the_backup_still_leaves_a_deploy_log(self):
        srv = self.server(**{"PRE-CHECK": ValueError("unexpected")})
        logs = os.path.join(self.tmp.name, "logs")
        with mock.patch.object(CI, "run_local", srv), mock.patch.object(CI, "CONFIG", self.cfg), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            CI.main(["--project", "demo", "--commit", self.new, "--log-dir", logs])
        self.assertEqual(len(os.listdir(logs)), 1)
        self.assertFalse(srv.ran("demo.backups"))
        self.assertNotIn("~/demo.install-lock", srv.folders)
        self.assertFalse([d for d in srv.folders if d.startswith("~/demo.new-")])      # staging moved away

    def test_after_an_ssh_timeout_the_server_state_decides(self):
        boom = subprocess.TimeoutExpired("ssh", 1800)
        for marker in ("docker compose build", "docker compose up -d --force"):
            srv = self.server(**{marker: boom, "pgrep": (0, "BUSY\n")})      # still running there
            job, code = self.run_install(srv)
            self.assertEqual(code, 5, marker)
            self.assertIn("NO ROLLBACK", job.result)
            self.assertFalse(srv.ran("--no-build"))
            self.assertIn("~/demo.install-lock", srv.folders)        # the lock stays
            self.assertFalse(srv.ran("mv ~/demo.install-lock"))
            self.assertEqual(self.run_install(srv)[1], 2)            # so a second run is refused
            srv = self.server(**{marker: boom, "pgrep": boom})               # server does not answer
            self.assertEqual(self.run_install(srv)[1], 5)
            srv = self.server(**{marker: boom, "pgrep": (0, "IDLE\n")})      # stopped: roll back
            job, code = self.run_install(srv)
            self.assertEqual(code, 4, marker)
            self.assertIn("TimeoutExpired", job.result)
            self.assertEqual(srv.folders["~/demo"]["run.sh"], b"old\n")

    def test_build_and_up_have_a_server_side_time_limit(self):
        srv = self.server()
        self.run_install(srv)
        self.assertTrue(srv.ran("timeout 1500 docker compose build"))
        self.assertTrue(srv.ran("timeout 600 docker compose up -d --force-recreate"))

    def test_limits_and_backup_count_come_from_the_config(self):
        self.write_config(build_s=100, up_s=50, keep_backups=2)
        srv = self.server()
        self.assertEqual(self.run_install(srv)[1], 0)
        for text in ("timeout 100 docker compose build", "timeout 50 docker compose up -d", "tail -n +3"):
            self.assertTrue(srv.ran(text), text)
        for bad in ({"build_s": 1800}, {"up_s": 1800}, {"up_s": 0}, {"build_s": "900"},
                    {"keep_backups": 0}, {"keep_backups": True}):
            self.write_config(**bad)
            with self.assertRaises(CI.Refused, msg=str(bad)):
                CI.Install("demo", self.new, config=self.cfg)

    def test_rollback_removes_orphans_and_recreates(self):
        srv = self.server(**{"LIVE-CHECK": (0, "down\n")})
        self.run_install(srv)
        self.assertTrue(srv.ran("docker compose up -d --force-recreate"))
        self.assertTrue(srv.ran("up -d --no-build --force-recreate --remove-orphans"))

    def test_lock_stops_a_second_run_and_is_released(self):
        srv = self.server()
        srv.folders["~/demo.install-lock"] = {}
        job, code = self.run_install(srv)
        self.assertEqual(code, 2)
        self.assertIn("another install", job.result)
        self.assertFalse(srv.ran("demo.backups"))
        self.assertIn("~/demo.install-lock", srv.folders)        # not ours: left alone
        for answers in ({}, {"LIVE-CHECK": (0, "down\n")}, {"PRE-CHECK": (1, "")}):
            srv = self.server(**answers)
            self.run_install(srv)
            self.assertNotIn("~/demo.install-lock", srv.folders, answers)

    def test_old_backups_move_away_after_a_good_install_only(self):
        srv = self.server()
        self.run_install(srv)
        self.assertTrue(srv.ran("cd ~/demo.backups && ls -1d 20* | sort -r | tail -n +4"))
        self.assertTrue(srv.ran('mv "$d" _to_delete/'))
        srv = self.server(**{"LIVE-CHECK": (0, "down\n")})
        self.run_install(srv)
        self.assertFalse(srv.ran("tail -n +4"))

    def test_rollback_guard_stops_the_rollback(self):
        srv = self.server(**{"LIVE-CHECK": (0, "down\n"), "GUARD-CHECK": (0, "FOUND: x\n")})
        job, code = self.run_install(srv)
        self.assertEqual(code, 5)
        self.assertFalse(srv.ran("--no-build"))
        self.assertEqual(srv.folders["~/demo"]["run.sh"], b"new\n")

    def test_first_install_without_version_file_needs_a_baseline(self):
        srv = self.server(version=None)
        self.assertEqual(self.run_install(srv)[1], 2)
        srv = self.server(version=None, **{"LIVE-CHECK": (0, "down\n")})
        job, code = self.run_install(srv, baseline=self.old)
        self.assertEqual(code, 4)
        self.assertNotIn("VERSION", srv.folders["~/demo"])     # the rollback took it out again

    def test_deploy_log_has_steps_but_no_command_output(self):
        srv = self.server(**{"PRE-CHECK": (0, "ready\nTOKEN-LIKE-TEXT\n")})
        job, code = self.run_install(srv)
        path = job.write_log(os.path.join(self.tmp.name, "logs"))
        with open(path) as f:
            text = f.read()
        self.assertIn(self.new, text)
        self.assertIn("docker compose up -d", text)
        self.assertNotIn("TOKEN-LIKE-TEXT", text)


class Refusals(Base):
    def assert_refused_untouched(self, srv, **kw):
        job, code = self.run_install(srv, **kw)
        self.assertEqual(code, 2, job.result)
        for word in ("demo.backups", "compose build", "compose up", "cp -p"):
            self.assertFalse(srv.ran(word), word)
        self.assertEqual(srv.folders["~/demo"]["run.sh"], b"old\n")
        self.assertEqual([k for k in srv.folders if ".new-" in k], [], "staging folder left behind")
        return job

    def test_project_not_in_the_config(self):
        for name in ("other-app", "server", "../demo", ""):
            with self.assertRaises(CI.Refused):
                CI.Install(name, self.new, config=self.cfg)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(CI.main(["--project", "other-app", "--commit", self.new, "--dry-run"]), 2)

    def test_a_config_entry_cannot_add_a_project(self):
        patcher = mock.patch.object(CI, "PROJECTS", REAL_PROJECTS)
        patcher.start()
        self.addCleanup(patcher.stop)
        with open(self.cfg) as f:
            demo = json.load(f)["projects"]["demo"]
        with open(self.cfg, "w") as f:
            json.dump({"projects": {"other-app": demo, "server": demo, "web-proxy": demo, "demo": demo}}, f)
        for name in ("other-app", "server", "web-proxy", "demo"):
            with self.assertRaises(CI.Refused, msg=name) as e:
                CI.Install(name, self.new, config=self.cfg)
            self.assertIn("the owner's yes", str(e.exception))
        with self.assertRaises(CI.Refused) as e:                 # allowed name, no entry yet
            CI.Install("tts-app", self.new, config=self.cfg)
        self.assertIn("no entry", str(e.exception))

    def test_origin_must_match_exactly(self):
        for origin in (self.origin[:-1], self.origin + "-other", "origin-demo", "Someone/origin-demo"):
            self.write_config(origin=origin)
            srv = self.server()
            self.assert_refused_untouched(srv)
            self.assertEqual(srv.cmds, [], origin)
        self.assertEqual(CI.origin_of("https://github.com/owner/mailbox-repo.git"), "owner/mailbox-repo")
        self.assertEqual(CI.origin_of("git" + "@github.com:owner/mailbox-repo"), "owner/mailbox-repo")
        self.assertNotEqual(CI.origin_of("https://github.com/owner/mailbox-repo-other.git"),
                            "owner/mailbox-repo")

    def test_commit_not_on_main(self):
        git(self.repo, "checkout", "-q", "-b", "side")
        side = self.commit({"run.sh": b"unmerged\n"})
        git(self.repo, "push", "-q", "origin", "side")
        srv = self.server()
        job = self.assert_refused_untouched(srv, commit=side)
        self.assertEqual(srv.cmds, [])
        self.assertIn("not on origin/main", job.result)
        with self.assertRaises(CI.Refused):                    # short ids and branch names
            CI.Install("demo", "main", config=self.cfg)

    def test_wrong_repo(self):
        self.write_config(origin="Someone/other-repo")
        srv = self.server()
        self.assert_refused_untouched(srv)
        self.assertEqual(srv.cmds, [])

    def test_hand_change_on_the_server(self):
        srv = self.server()
        srv.folders["~/demo"]["run.sh"] = b"edited by hand\n"
        job, code = self.run_install(srv)
        self.assertEqual(code, 2)
        self.assertIn("run.sh", job.result)
        self.assertFalse(srv.ran("demo.backups"))
        self.assertEqual(srv.folders["~/demo"]["run.sh"], b"edited by hand\n")

    def test_hand_made_override_file_is_refused(self):
        own = (CI.HEADER + "\nservices:\n  worker:\n    image: demo:0123456789ab-20261201-000000\n").encode()
        for foreign in (b"services:\n  worker:\n    volumes:\n      - ./data:/data\n", b"",
                        b"\n" + own, own.replace(b"# written", b"#written")):
            srv = self.server()
            srv.folders["~/demo"][CI.OVERRIDE] = foreign
            before = dict(srv.folders["~/demo"])
            job, code = self.run_install(srv)
            self.assertEqual(code, 2, foreign)
            self.assertIn(f"hand-made {CI.OVERRIDE}", job.result)
            self.assertEqual(srv.folders["~/demo"], before)              # nothing changed
            self.assertEqual(list(srv.folders), ["~/demo"])              # no staging, no backup, no lock left
            for word in ("cat >", "cp -p", "docker compose", "docker exec"):
                self.assertFalse(srv.ran(word), word)
        srv = self.server()                                              # the script's own file passes
        srv.folders["~/demo"][CI.OVERRIDE] = own
        job, code = self.run_install(srv)
        self.assertEqual(code, 0, job.result)
        self.assertEqual(srv.folders[job.bak][CI.OVERRIDE], own)
        self.assertTrue(srv.folders["~/demo"][CI.OVERRIDE].startswith((CI.HEADER + "\n").encode()))
        self.assertIn(job.tag.encode(), srv.folders["~/demo"][CI.OVERRIDE])

    def test_failed_pre_check_switches_nothing(self):
        self.assert_refused_untouched(self.server(**{"PRE-CHECK": (0, "old claude\n")}))
        srv = self.server(**{"PRE-CHECK": (1, "ready\n")})
        job = self.assert_refused_untouched(srv)
        self.assertTrue(srv.ran(f"mv {job.new} ~/_to_delete/"))

    def test_first_failed_check_stops_the_group(self):
        self.write_config(pre_checks=[{"name": "image", "cmd": "IMAGE-CHECK", "expect": ["^ok$"]},
                                      {"name": "costly", "cmd": "PRE-CHECK", "expect": ["^ready$"]}])
        srv = self.server(**{"IMAGE-CHECK": (0, "wrong\n")})
        self.assert_refused_untouched(srv)
        self.assertFalse(srv.ran("PRE-CHECK"))

    def test_down_v_and_other_walls_in_the_config(self):
        for cmd in ("cd ~/demo && docker compose down -v", "docker compose down --volumes",
                    "docker compose down --rmi all -tv", "docker volume rm demo_home",
                    "docker volume prune -f", "docker system prune -af", "rm -rf ~/demo",
                    "sudo docker ps", "cat ~/demo/worker.env", "cat ~/.git-credentials",
                    "docker compose up -d --volumes"):
            for group in ("pre_checks", "rollback_guard", "rollback_checks"):
                self.write_config(**{group: [{"name": "x", "cmd": cmd}]})
                with self.assertRaises(CI.Refused, msg=cmd):
                    CI.Install("demo", self.new, config=self.cfg)
            self.write_config(live={"checks": [{"name": "x", "cmd": cmd}]})
            with self.assertRaises(CI.Refused, msg=cmd):
                CI.Install("demo", self.new, config=self.cfg)
            with self.assertRaises(CI.Refused, msg=cmd):
                CI.wall(cmd)

    def test_config_checks_stay_on_the_project_itself(self):
        bad = ("docker stop other-app", "docker stop demo", "docker exec other-app env", "docker logs other-app",
               "docker run --rm demo:local sh", "docker exec demo sh; docker restart other-app",
               "docker exec -v /:/h demo sh", "docker exec --privileged demo sh",
               "cd ~/other-app && docker compose ps", "docker compose ps",
               "cd ~/demo && docker compose -f /opt/other-app/docker-compose.yml ps",
               "cd ~/demo && docker compose up -d", "cd ~/demo && cd /opt/other-app && docker compose ps",
               "/usr/bin/docker stop other-app", "DOCKER_HOST=x docker ps", "docker inspect demo-evil",
               "docker inspect demo $(docker stop other-app)", "docker logs demo `docker exec other-app env`",
               "echo $(id)", "docker exec other-app env mailbox-worker", "docker exec other-app env demo",
               "docker inspect demo other-app", "docker inspect --format={{.Config.Env}} demo other-app",
               "docker image inspect demo other-app", "docker logs -f other-app demo", "docker logs demo other-app 2>&1",
               "docker logs other-app demo", "docker inspect -f x other-app demo", "docker exec --new-flag v demo sh",
               "docker inspect demo --format=x${IFS}other-app", "docker inspect demo --format={{json.Config.Env}}$IFS'other-app'",
               "V=' other-app'; docker inspect demo --format=x$V", "docker image inspect demo --format=x${IFS}other-app",
               "docker inspect demo --format=x>/tmp/y", "docker logs demo --since=5m${IFS}other-app",
               "docker inspect demo --format=x{,\\ other-app}", "docker logs demo 2> other-app", "docker logs demo 2>&1other-app",
               "docker inspect demo >/dev/null", "docker inspect demo 2>/dev/null", "docker image inspect demo:local >/dev/null",
               "docker exec -iu demo other-app env", "docker exec -tw demo other-app env", "docker exec -ie demo other-app env",
               "docker exec -u demo other-app env", "docker exec --user=demo other-app env", "docker exec -- demo env",
               "docker exec -u worker demo true", "docker exec 'demo' true",
               "docker inspect -f x demo", "docker inspect --format x demo", "docker inspect demo --format x",
               "docker inspect demo -s", "docker inspect demo --size", "docker inspect demo --type=container",
               "docker inspect -- demo", "docker inspect 'demo other-app'", "docker inspect \"demo\" \"other-app\"",
               "docker inspect demo --format='{{.Id}}' other-app", "docker inspect demo --format=x > other-app",
               "docker logs -f demo", "docker logs --since 5m demo", "docker logs demo -n 5",
               "docker logs demo --tail 5", "docker logs demo --follow", "docker logs demo > other-app",
               "docker logs demo --tail=5 other-app", "docker logs demo --since=5m --until=1m",
               "docker image inspect -f x demo", "docker image inspect demo:x other-app",
               "docker image inspect demo-evil:x", "docker logs demo <(docker stop other-app)",
               "docker logs demo > >(docker stop other-app)",
               "docker image inspect demo:local", "docker image inspect demo --format=x", "docker tag demo x")
        for cmd in bad:
            self.write_config(live={"checks": [{"name": "x", "cmd": cmd}]})
            with self.assertRaises(CI.Refused, msg=cmd):
                CI.Install("demo", self.new, config=self.cfg)
        for cmd in ("docker inspect demo --format='{{.State.Status}} restarts={{.RestartCount}}'",
                    "docker inspect demo", "docker inspect demo 2>&1", "docker inspect demo --format='{{json .}}'",
                    "docker logs demo --since=5m 2>&1 | tail -n 3", "docker logs demo --tail=20 --since=1h",
                    "docker logs demo 2>&1 | grep -c x",
                    "docker exec demo claude --help | grep -c -e '--x'",
                    "docker exec demo sh -c \"cd /w && claude -p 'x y' --flag 'A(b *),C(d *)'\"",
                    "docker exec demo true || { cd ~/demo && docker compose run --rm --no-deps worker true; }",
                    "cd ~/demo && docker compose ps", "systemctl --user is-active demo.service"):
            self.write_config(live={"checks": [{"name": "x", "cmd": cmd}]})
            CI.Install("demo", self.new, config=self.cfg)

    def test_a_broken_check_is_refused_at_load(self):
        for check in ({"name": "x", "cmd": "LIVE", "expect": ["(["]}, {"name": "x", "cmd": "LIVE", "forbid": ["*"]},
                      {"cmd": "LIVE"}, {"name": "x"}):
            self.write_config(live={"checks": [check]})
            with self.assertRaises(CI.Refused, msg=str(check)):
                CI.Install("demo", self.new, config=self.cfg)

    def test_walls_let_the_normal_commands_through(self):
        for cmd in ("cd ~/demo && docker compose up -d", "docker compose run --rm --no-deps worker",
                    "docker logs --since 5m demo | tail -n 3", "cp -a ~/demo ~/demo.bak-1",
                    "cd ~/demo && docker compose down"):
            self.assertEqual(CI.wall(cmd), cmd)

    def test_paths_outside_the_project_folder(self):
        for f in ("../other/run.sh", "/etc/passwd", "a/../../b", "~/x", "run.sh;id", "-rf",
                  "worker.env", ".env", "sub/secret.env", "a b"):
            self.write_config(files=[f])
            with self.assertRaises(CI.Refused, msg=f):
                CI.Install("demo", self.new, config=self.cfg)

    def test_no_live_check_means_failed(self):
        self.write_config(live={"checks": []})
        self.assertEqual(self.run_install(self.server())[1], 4)


class DryRunAndConfig(Base):
    def test_dry_run_runs_nothing_and_prints_every_step(self):
        def never(*a, **k):
            raise AssertionError("dry run started a process")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            job = CI.Install("demo", "0" * 40, dry=True, run=never, sleep=never, config=self.cfg)
            self.assertEqual(job.go(), 0)
        text = out.getvalue()
        for step in ("merge-base --is-ancestor", f"cat > ~/demo/{CI.OVERRIDE}", "compose config --images", "cp -p ~/demo/run.sh ",
                     "docker compose build", "docker compose up -d", "PRE-CHECK", "LIVE-CHECK"):
            self.assertIn(step, text)

    def test_the_real_config_is_valid(self):
        self.assertEqual(REAL_PROJECTS, ("mailbox-worker", "tts-app"))
        with mock.patch.object(CI, "PROJECTS", REAL_PROJECTS):
            p = CI.load_project("mailbox-worker")
            with self.assertRaises(CI.Refused) as e:
                CI.check_ok({"name": "x", "cmd": "docker inspect mailbox-worker $(docker stop other-app)"},
                            "mailbox-worker")
            self.assertIn("substitution", str(e.exception))
            with self.assertRaises(CI.Refused):
                CI.load_project("other-app")
        self.assertEqual((p["image"], p["service"]), ("mailbox-worker", "worker"))
        with open(CI.CONFIG) as f:
            text = f.read()
        for word in ("docker tag", "image inspect", ":local", ":pre-"):      # no image name in a check
            self.assertNotIn(word, text)
        self.assertEqual([c["expect"] for c in p["no_recreate_checks"]], [["^running "]])
        self.assertTrue(p["pre_checks"] and p["live"]["checks"] and p["rollback_checks"])
        for group in (p["pre_checks"], p["live"]["checks"], p["rollback_guard"], p["rollback_checks"]):
            for c in group:
                for rx in c.get("expect", []) + c.get("forbid", []):
                    re.compile(rx)


if __name__ == "__main__":
    unittest.main()
