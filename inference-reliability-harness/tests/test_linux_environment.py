import asyncio
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from reliability_harness import _linux_scope, environment, net, sglang, streaming
from reliability_harness._linux_scope import owns_connection
from reliability_harness.environment import Environment, Target
from reliability_harness.sglang import kill_group, kill_rank, schedulers


class TargetBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_commit_mismatch_refuses_to_spawn(self):
        selected = "a" * 40
        with TemporaryDirectory() as root:
            cwd = Path(root) / selected
            cwd.mkdir()
            (cwd / ".harness-git-commit").write_text("b" * 40)
            env = Environment({"adapter": "linux", "launch": {"endpoint": "http://127.0.0.1:8000",
                              "git_commit": selected, "cwd": root + "/{git_commit}",
                              "env": {"PYTHONPATH": root + "/{git_commit}"}, "argv": ["engine", "{git_commit}"]},
                              "ready": {"path": "/health"}})
            self.assertEqual(Path(env.launch["cwd"]), cwd)
            self.assertEqual(Path(env.launch["env"]["PYTHONPATH"]), cwd)
            self.assertEqual(env.launch["argv"], ["engine", selected])
            with patch("subprocess.Popen") as spawn:
                with self.assertRaisesRegex(ValueError, "expected Git commit"):
                    _linux_scope.execute("spawn", env.launch)
                spawn.assert_not_called()

    def test_invalid_template_reports_field_before_start(self):
        with self.assertRaisesRegex(ValueError, r"engine_template.launch.env.PORT"):
            Environment({"adapter": "linux", "launch": {"endpoint": "http://127.0.0.1", "env": {"PORT": 3}},
                         "ready": {"path": "/health"}})

    async def test_cancelled_http_observation_closes_the_outstanding_connection(self):
        received = asyncio.Event()
        closed = asyncio.Event()

        async def withhold_response(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            received.set()
            await reader.read()
            writer.close()
            await writer.wait_closed()
            closed.set()

        server = await asyncio.start_server(withhold_response, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            request = asyncio.create_task(net.http_request(Target(f"http://127.0.0.1:{port}"), "GET", "/health"))
            await asyncio.wait_for(received.wait(), 3)
            request.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await request
            await asyncio.wait_for(closed.wait(), 3)


@unittest.skipUnless(sys.platform == "linux", "requires Linux process groups and /proc")
class LinuxOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_commit_selects_worktree_served_by_managed_process(self):
        with TemporaryDirectory() as root:
            repo = Path(root, "repo")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)

            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

            for version in ("old", "new"):
                (repo / "version").write_text(version)
                git("add", "version")
                git("-c", "user.name=Test", "-c", "user.email=test@localhost",
                    "-c", "commit.gpgsign=false", "commit", "-qm", version)
                commit = git("rev-parse", "HEAD")
                git("worktree", "add", "-q", "--detach", str(Path(root, commit)), commit)
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                env = Environment({"adapter": "linux", "launch": {"endpoint": f"http://127.0.0.1:{port}",
                                  "git_commit": commit, "cwd": root + "/{git_commit}",
                                  "argv": [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"]},
                                  "ready": {"path": "/version", "timeout": 10}})
                try:
                    target = await env.initialize()
                    self.assertEqual((await net.http_request(target, "GET", "/version"))["body"], version)
                    self.assertEqual(env.observations[0]["git_commit"], commit)
                finally:
                    await env.release()

    async def test_group_injection_targets_all_tp_workers_and_tolerates_only_exited_members(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        service = (
            "import http.server,subprocess\n"
            "for name in ('DP7_TP0', 'DP7_TP1', 'DP8_TP0'):\n"
            "    subprocess.Popen(['sglang::scheduler_'+name, '60'], executable='/bin/sleep')\n"
            f"http.server.HTTPServer(('127.0.0.1',{port}),http.server.BaseHTTPRequestHandler).serve_forever()"
        )
        env = Environment({"adapter": "linux", "launch": {"endpoint": f"http://127.0.0.1:{port}",
                           "argv": [sys.executable, "-c", service]}, "ready": {"path": "/", "status_code": 501,
                                                                               "timeout": 10}})
        self.addAsyncCleanup(env.release)
        target = await env.initialize()
        ctx = SimpleNamespace(target=target)
        before = await schedulers({}, ctx)
        peers = [r for r in before["rows"] if r["dp_rank"] == 7]
        self.assertEqual(len(peers), 2)
        member = next(m for m in await target.scope("members") if m["pid"] == peers[0]["pid"])
        with self.assertRaisesRegex(RuntimeError, "changed or no longer belongs"):
            await target.scope("signal_process", member={**member, "start_time": member["start_time"] - 1},
                               signal="SIGKILL", allow_exited=True)
        result = await kill_group({"dp_rank": 7}, ctx)
        self.assertEqual(result["rows"], peers)
        self.assertEqual(result["signalled_pids"], [r["pid"] for r in peers])
        self.assertEqual((await schedulers({}, ctx))["rows"], [r for r in before["rows"] if r["dp_rank"] == 8])
        self.assertEqual(await target.scope("signal_process", member=member, signal="SIGKILL", allow_exited=True),
                         {"signal": None})

    def release_fixture(self, process_token):
        child = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, start_new_session=True,
                                 env={**os.environ, "RELIABILITY_HARNESS_GROUP": process_token})
        self.addCleanup(child.wait, 3)
        self.addCleanup(child.stdin.close)
        env = Environment({"adapter": "linux", "launch": {"endpoint": "http://localhost"},
                           "ready": {"path": "/"}})
        target = Target("http://localhost", pgid=child.pid, token="release-test")

        async def scope(action, **fields):
            return _linux_scope.execute(action, {"pgid": child.pid, "token": target.token, **fields})

        target.scope = scope
        env.owned = env.target = target
        return env, child

    async def test_release_when_last_member_exits_during_owner_check(self):
        env, child = self.release_fixture("release-test")
        read_owner = _linux_scope.has_owner

        def exit_before_owner_read(pid, token):
            self.assertEqual(pid, child.pid)
            child.stdin.close()
            child.wait(3)
            return read_owner(pid, token)

        with patch.object(_linux_scope, "has_owner", side_effect=exit_before_owner_read) as checked, \
             patch.object(os, "killpg") as send:
            result = await env.release()
        checked.assert_called_once()
        send.assert_not_called()
        self.assertEqual(result["remaining"], 0)
        self.assertIsNone(env.owned)

    async def test_release_never_signals_or_reports_success_for_a_live_foreign_group(self):
        env, child = self.release_fixture("some-other-session")
        clock = SimpleNamespace(monotonic=iter((0, 1, 12, 12, 13, 20)).__next__)
        with patch.object(environment, "time", clock), patch.object(asyncio, "sleep", new=AsyncMock()), \
             patch.object(os, "killpg") as send:
            with self.assertRaisesRegex(RuntimeError, "could not be verified"):
                await env.release()
        send.assert_not_called()
        self.assertIsNone(child.poll())
        self.assertIsNotNone(env.owned)
        self.assertEqual(env.observations, [])

    async def test_replacement_listener_receives_no_requests_after_ready(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        # The managed process stops listening after its health probe but stays alive.
        probe_once = (
            "import socket, time\n"
            f"with socket.create_server(('127.0.0.1', {port})) as listener:\n"
            "    peer, _ = listener.accept()\n"
            "    with peer:\n"
            "        peer.recv(4096)\n"
            "        peer.sendall(b'HTTP/1.0 200 OK\\r\\nContent-Length: 0\\r\\n\\r\\n')\n"
            "time.sleep(30)"
        )
        env = Environment({"adapter": "linux", "launch": {"endpoint": f"http://127.0.0.1:{port}",
                           "argv": [sys.executable, "-c", probe_once]}, "ready": {"path": "/", "timeout": 10}})
        self.addAsyncCleanup(env.release)
        target = await env.initialize()
        received = asyncio.Queue()

        async def replacement(reader, writer):
            await received.put(await reader.readline())
            writer.close()
            await writer.wait_closed()

        ctx = SimpleNamespace(target=target)
        server = await asyncio.start_server(replacement, "127.0.0.1", port)
        async with server:
            for handler, args in ((sglang.submit_scale_down, {"removed_dp_ranks": [1]}),
                                  (streaming.start, {"text": "go", "max_new_tokens": 5}),
                                  (streaming.abort, {"rid": "test"})):
                with self.subTest(handler=handler.__name__):
                    with self.assertRaisesRegex(RuntimeError, "does not belong"):
                        await handler(args, ctx)
                    self.assertEqual(await asyncio.wait_for(received.get(), 3), b"")

    def test_owned_listener_with_foreign_accepted_socket_is_rejected(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with socket.create_connection(listener.getsockname()) as client:
                accepted, _ = listener.accept()
                with accepted, subprocess.Popen(
                    [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                    stdin=subprocess.PIPE, pass_fds=(accepted.fileno(),),
                ) as foreign:
                    accepted.close()
                    # Only the child holds the server end of this connection.
                    group = [{"pid": os.getpid()}]
                    self.assertFalse(owns_connection(group, client.getpeername(), client.getsockname()))
                    group.append({"pid": foreign.pid})
                    self.assertTrue(owns_connection(group, client.getpeername(), client.getsockname()))

    async def test_foreign_http_listener_is_rejected_only_for_managed_target(self):
        requests = []

        async def healthy(reader, writer):
            if await reader.readline():
                requests.append("GET")
                writer.write(b"HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(healthy, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            endpoint = f"http://127.0.0.1:{port}"
            template = {"adapter": "linux", "launch": {"endpoint": endpoint}, "ready": {"path": "/health"}}
            borrowed = Environment(template)
            await borrowed.initialize()
            self.assertEqual(requests, ["GET"])
            await borrowed.release()

            # The group is alive but has never opened a listener.
            target = Target(endpoint, token="foreign-listener-test")
            target.pgid = (await target.scope("spawn", port=0, argv=["/bin/sleep", "30"], env={}))["pgid"]
            managed = Environment(template)
            managed.owned = managed.target = target
            self.addAsyncCleanup(managed.release)
            with self.assertRaisesRegex(RuntimeError, "listener does not belong"):
                await managed.ensure("require_ready")
            self.assertEqual(requests, ["GET"])

    async def test_same_rank_in_another_service_survives_kill_restart_and_release(self):
        def template():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            service = (
                "import http.server,subprocess;"
                "subprocess.Popen(['sglang::scheduler_DP1_TP1_EP1','120'],executable='/bin/sleep');"
                f"http.server.HTTPServer(('127.0.0.1',{port}),http.server.BaseHTTPRequestHandler).serve_forever()"
            )
            return {"adapter": "linux",
                    "launch": {"endpoint": f"http://127.0.0.1:{port}", "argv": [sys.executable, "-c", service]},
                    "ready": {"path": "/", "status_code": 501, "timeout": 10}}

        a, b = Environment(template()), Environment(template())
        self.addAsyncCleanup(a.release)
        self.addAsyncCleanup(b.release)
        first, other = await asyncio.gather(a.initialize(), b.initialize())
        first_ctx, other_ctx = SimpleNamespace(target=first), SimpleNamespace(target=other)
        one = await schedulers({}, first_ctx)
        two = await schedulers({}, other_ctx)
        self.assertEqual((one["count"], two["count"]), (1, 1))
        member = next(row for row in await first.scope("members") if row["pid"] == one["rows"][0]["pid"])
        stale = {**member, "start_time": member["start_time"] - 1}
        for invalid in (stale, {**member, "title": "different process"}):
            with self.assertRaisesRegex(RuntimeError, "changed or no longer belongs"):
                await first.scope("signal_process", member=invalid, signal="SIGKILL")
        sent = await kill_rank({"dp_rank": 1}, first_ctx)
        self.assertEqual(sent["pid"], one["rows"][0]["pid"])
        self.assertEqual((await schedulers({}, first_ctx))["count"], 0)
        self.assertEqual((await schedulers({}, other_ctx))["rows"], two["rows"])
        new = await a.ensure("restart")
        self.assertNotEqual(first.pgid, new.pgid)
        self.assertNotEqual((await schedulers({}, SimpleNamespace(target=new)))["rows"][0]["pid"], sent["pid"])
        self.assertEqual((await a.release())["remaining"], 0)
        self.assertEqual((await schedulers({}, other_ctx))["rows"], two["rows"])
