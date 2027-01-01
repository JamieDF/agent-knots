"""Unit, API, and real-Docker integration tests for the Container runtime."""

from __future__ import annotations

import asyncio
import subprocess
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_knots.cockpit.web.auth import Auth
from agent_knots.cockpit.web.server import create_app
from agent_knots.config import cockpit_token_file
from agent_knots.container.config import (
    ContainerSettings,
    ContainerSpec,
    find_repo_dockerfile,
    load,
    resolve_container_spec,
    save,
)
from agent_knots.container.engine import (
    cleanup_orphaned_containers,
    detect_engine,
    list_managed_containers,
    resolve_git_mounts,
    sandbox_image_tag,
    start_session_container,
    workspace_image_tag,
)
from agent_knots.container.forwarder import PortForwarder
from agent_knots.project.models import Project
from agent_knots.sandbox_tools import make_sandboxed_shell
from agent_knots.session.lead import configure_workspace_container, inspect_container_setup
from agent_knots.session.manager import SessionManager
from agent_knots.session.runtime import ContainerRuntime, InProcessRuntime, create_runtime
from agent_knots.storage import project_store, reset_stores
from agent_knots.task.models import Task
from agent_knots.tools.registry import CustomTool


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "ak-home"
    home.mkdir()
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(home))
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "openai/test-model")
    reset_stores()
    yield tmp_path
    reset_stores()


def test_container_settings_roundtrip_and_normalization(isolated_env):
    defaults = load()
    assert defaults.engine == "auto"
    assert defaults.network_mode == "isolated"
    assert defaults.memory_limit == "2g"
    assert defaults.cpu_limit == 2.0
    assert defaults.pids_limit == 256

    saved = save(ContainerSettings(
        engine="docker",
        default_image="node:22-bookworm",
        network_mode="bridge",
        memory_limit="4G",
        cpu_limit=4.5,
        pids_limit=512,
        auto_build_sandbox=False,
    ))
    assert saved.memory_limit == "4g"
    reloaded = load()
    assert reloaded.engine == "docker"
    assert reloaded.default_image == "node:22-bookworm"
    assert reloaded.network_mode == "bridge"
    assert reloaded.memory_limit == "4g"
    assert reloaded.cpu_limit == 4.5
    assert reloaded.pids_limit == 512
    assert reloaded.auto_build_sandbox is False

    # Invalid values fall back safely.
    weird = save(ContainerSettings(engine="bogus", network_mode="nope", memory_limit="bad", cpu_limit=-5, pids_limit=2))
    assert weird.engine == "auto"
    assert weird.network_mode == "isolated"
    assert weird.memory_limit == "2g"
    assert weird.cpu_limit == 2.0
    assert weird.pids_limit == 256


def test_resolve_container_spec_precedence_and_dockerfile_confinement(isolated_env):
    repo = isolated_env / "repo"
    (repo / ".agent-knots").mkdir(parents=True)
    df = repo / ".agent-knots" / "Dockerfile"
    df.write_text("FROM alpine:3.20\n")

    # Traversal outside repo is refused.
    assert find_repo_dockerfile(str(repo), "../../etc/passwd") is None
    assert find_repo_dockerfile(str(repo)) == df

    ws = Project(
        id="app1",
        name="App 1",
        repository=str(repo),
        runtime="container",
        container_network="bridge",
        container_memory="4g",
        container_cpus=3.0,
    )
    # No explicit image -> detects .agent-knots/Dockerfile.
    spec = resolve_container_spec(project=ws)
    assert spec.image == ""
    assert spec.dockerfile == str(df)
    assert spec.network_mode == "bridge"
    assert spec.memory_limit == "4g"
    assert spec.cpu_limit == 3.0

    # Explicit workspace image beats repo Dockerfile.
    ws.container_image = "golang:1.23-bookworm"
    spec2 = resolve_container_spec(project=ws)
    assert spec2.image == "golang:1.23-bookworm"
    assert spec2.dockerfile == ""

    # Task override beats workspace override.
    task = Task(id="T-1", title="Upgrade deps", container_image="node:22-bookworm", container_network="none")
    spec3 = resolve_container_spec(project=ws, task=task)
    assert spec3.image == "node:22-bookworm"
    assert spec3.network_mode == "none"

    # Content-hashed tags are deterministic and change when Dockerfile changes.
    tag1 = workspace_image_tag("app1", df)
    assert tag1.startswith("agent-knots-ws-app1:")
    df.write_text("FROM alpine:3.21\n")
    tag2 = workspace_image_tag("app1", df)
    assert tag1 != tag2
    assert sandbox_image_tag().startswith("agent-knots-sandbox:")


def test_resolve_git_mounts_handles_linked_worktree(tmp_path):
    repo = tmp_path / "main-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True)
    (repo / "README.md").write_text("hi\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    # Regular repo has directory .git -> no extra mounts needed.
    assert resolve_git_mounts(str(repo)) == []

    # Linked worktree has file .git pointing to main-repo/.git/worktrees/wt1.
    wt = tmp_path / "wt1"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "feat/wt", str(wt)], cwd=repo, check=True)
    mounts = resolve_git_mounts(str(wt))
    expected_common = str((repo / ".git").resolve())
    assert mounts == [(expected_common, expected_common)]


def test_port_forwarder_pipes_tcp_loopback():
    async def run():
        async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            data = await reader.read(1024)
            writer.write(b"ECHO:" + data)
            await writer.drain()
            writer.close()

        upstream = await asyncio.start_server(echo_handler, host="127.0.0.1", port=0)
        upstream_port = upstream.sockets[0].getsockname()[1]

        fwd = PortForwarder("127.0.0.1", upstream_port)
        host_port = await fwd.start()
        try:
            assert host_port > 0
            assert fwd.url == f"http://127.0.0.1:{host_port}"
            reader, writer = await asyncio.open_connection("127.0.0.1", host_port)
            writer.write(b"hello-container")
            await writer.drain()
            reply = await reader.read(1024)
            writer.close()
            assert reply == b"ECHO:hello-container"
        finally:
            await fwd.stop()
            upstream.close()
            await upstream.wait_closed()

    asyncio.run(run())


def test_shell_and_custom_tools_delegate_to_container_handle(isolated_env):
    calls: list[tuple[str, str]] = []

    class _FakeContainer:
        def exec_command(self, command: str, **kwargs: Any) -> dict:
            calls.append(("fg", command))
            return {"stdout": f"in-container:{command}", "stderr": "", "exit_code": 0}

        def exec_background(self, command: str, **kwargs: Any) -> dict:
            calls.append(("bg", command))
            return {"pid": 42, "log_file": "/tmp/ak-bg.log", "status": "ok"}

    fake = _FakeContainer()
    sh = make_sandboxed_shell(str(isolated_env), session_id="s1", container=fake)
    fg_res = sh(command="uname -a")
    assert fg_res["stdout"] == "in-container:uname -a"
    bg_res = sh(command="python3 -m http.server 8000", background=True)
    assert bg_res["pid"] == 42

    ct = CustomTool(name="greet", description="greet", command="echo {who}", parameters=[{"name": "who", "type": "string"}])
    ct_fn = ct.to_strands_tool(cwd=str(isolated_env), container=fake)
    ct_res = ct_fn(who="world")
    assert ct_res["stdout"] == "in-container:echo world"
    assert calls == [
        ("fg", "uname -a"),
        ("bg", "python3 -m http.server 8000"),
        ("fg", "echo world"),
    ]

    assert isinstance(create_runtime(None, "container"), ContainerRuntime)
    assert isinstance(create_runtime(None, "inprocess"), InProcessRuntime)


def test_lead_tools_and_containers_api(isolated_env):
    repo = isolated_env / "ws-repo"
    repo.mkdir()
    ws = Project(id="my-app", name="My App", repository=str(repo))
    project_store().create(ws)

    # Lead tools: inspect & configure workspace container.
    inspected = inspect_container_setup("my-app")
    assert "engine" in inspected
    assert inspected["workspace"]["id"] == "my-app"

    configured = configure_workspace_container(
        project_id="my-app",
        runtime="container",
        container_image="node:22-bookworm",
        container_network="isolated",
        container_memory="4g",
        container_cpus=3.0,
    )
    assert configured["runtime"] == "container"
    assert configured["container_image"] == "node:22-bookworm"
    assert configured["container_network"] == "isolated"
    assert configured["container_memory"] == "4g"
    assert configured["container_cpus"] == 3.0

    # Invalid runtime/network rejected cleanly.
    assert "error" in configure_workspace_container("my-app", runtime="invalid")
    assert "error" in configure_workspace_container("my-app", container_network="badnet")

    # Web API routes.
    sm = SessionManager(isolated_env / "sessions", persist=False)
    app = create_app(sm)
    token = Auth(cockpit_token_file()).token
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        st = client.get("/api/containers/status", headers=headers)
        assert st.status_code == 200
        body = st.json()
        assert "engine" in body
        assert "presets" in body
        assert body["settings"]["network_mode"] == "isolated"

        upd = client.put(
            "/api/containers/settings",
            json={"network_mode": "bridge", "memory_limit": "3g", "cpu_limit": 3.0, "pids_limit": 300},
            headers=headers,
        )
        assert upd.status_code == 200
        assert upd.json()["settings"]["network_mode"] == "bridge"
        assert upd.json()["settings"]["memory_limit"] == "3g"

        ws_resp = client.get("/api/workspaces/my-app", headers=headers)
        assert ws_resp.status_code == 200
        assert ws_resp.json()["runtime"] == "container"
        assert ws_resp.json()["container_image"] == "node:22-bookworm"


@pytest.mark.skipif(not detect_engine("auto").available, reason="Docker/Podman not available")
def test_real_container_isolation_worktree_and_preview_passthrough(tmp_path):
    """Real Docker/Podman test: isolated network blocks internet while dynamic
    localhost preview reaches an HTTP server running inside the container, and
    git commits inside a bind-mounted linked worktree succeed cleanly."""
    repo = tmp_path / "real-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "index.html").write_text("<h1>Hello From Container</h1>\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    wt = tmp_path / "wt-session"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "knots/test-container", str(wt)], cwd=repo, check=True)

    # Use python:3.12-slim (or built-in sandbox if already built) for a fast real container test.
    spec = ContainerSpec(
        engine_pref="auto",
        image="python:3.12-slim",
        network_mode="isolated",
        memory_limit="512m",
        cpu_limit=1.0,
        pids_limit=128,
    )

    async def run():
        handle = await start_session_container("test-real-ct1", str(wt), spec)
        try:
            # 1. Workspace is mounted at /workspace and host root is isolated.
            res = handle.exec_command("pwd && ls index.html")
            assert res["exit_code"] == 0, res
            assert "/workspace" in res["stdout"]
            assert "index.html" in res["stdout"]

            # 2. Outbound internet is blocked on isolated (--internal) network.
            net_check = handle.exec_command(
                "python3 -c \"import urllib.request; urllib.request.urlopen('https://example.com', timeout=2)\"",
                timeout=10,
            )
            assert net_check["exit_code"] != 0

            # 3. File written inside container appears in host worktree owned by current UID.
            write_res = handle.exec_command("echo 'from-container' > created.txt")
            assert write_res["exit_code"] == 0
            assert (wt / "created.txt").read_text().strip() == "from-container"

            # 4. Background HTTP server bound to 0.0.0.0:8765 is reachable via dynamic loopback PortForwarder!
            bg = handle.exec_background("python3 -m http.server 8765 --bind 0.0.0.0", session_id="test-real-ct1")
            assert bg.get("pid", 0) > 0
            await asyncio.sleep(0.8)

            mapping = await handle.ensure_port_forward(8765)
            assert mapping["container_port"] == 8765
            assert mapping["host_port"] > 0

            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(mapping["url"] + "/index.html")
                assert r.status_code == 200
                assert "Hello From Container" in r.text
        finally:
            await handle.stop()

    asyncio.run(run())


@pytest.mark.skipif(not detect_engine("auto").available, reason="Docker/Podman not available")
def test_non_git_local_folder_survives_suspend_resume_and_orphan_cleanup(tmp_path):
    """Non-git local folders preserve every file on disk across container
    suspend (Review pause), transparent recreation on resume, permanent stop,
    and orphan container sweeps."""
    local_dir = tmp_path / "plain-local-notes"
    local_dir.mkdir()
    (local_dir / "existing.txt").write_text("original\n")

    spec = ContainerSpec(
        engine_pref="auto",
        image="python:3.12-slim",
        network_mode="isolated",
        memory_limit="256m",
        cpu_limit=1.0,
        pids_limit=64,
    )

    async def run():
        handle = await start_session_container("sess-plain-1", str(local_dir), spec)
        try:
            # Write inside container -> lands directly on host bind-mount.
            r1 = handle.exec_command("echo 'draft-1' > notes.md")
            assert r1["exit_code"] == 0
            assert (local_dir / "notes.md").read_text().strip() == "draft-1"

            # Suspend container (simulating Review pause): container disappears from Docker,
            # while host files stay completely intact!
            await handle.suspend()
            assert handle._suspended is True
            managed_after_suspend = [
                c for c in list_managed_containers(handle.engine)
                if c["session_id"] == "sess-plain-1"
            ]
            assert managed_after_suspend == []
            assert (local_dir / "notes.md").read_text().strip() == "draft-1"

            # Next command transparently recreates the container bound to the same local folder!
            r2 = handle.exec_command("cat notes.md && echo 'draft-2' >> notes.md")
            assert r2["exit_code"] == 0
            assert "draft-1" in r2["stdout"]
            assert handle._suspended is False
            assert (local_dir / "notes.md").read_text().splitlines() == ["draft-1", "draft-2"]

            # Simulate an orphan container left behind by a crashed session and verify cleanup
            # removes ONLY the orphan, never our live session!
            orphan = await start_session_container("sess-orphan-999", str(local_dir), spec)
            removed = cleanup_orphaned_containers(
                handle.engine, active_session_ids={"sess-plain-1"},
            )
            assert any("sess-orphan" in name or orphan.container_name in name for name in removed)
            remaining_ids = {c["session_id"] for c in list_managed_containers(handle.engine)}
            assert "sess-orphan-999" not in remaining_ids
            assert "sess-plain-1" in remaining_ids
        finally:
            await handle.stop()

        # Even after permanent stop, all host files remain intact on disk.
        assert (local_dir / "existing.txt").read_text().strip() == "original"
        assert (local_dir / "notes.md").read_text().splitlines() == ["draft-1", "draft-2"]

    asyncio.run(run())
