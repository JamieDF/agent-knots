"""Dynamic loopback TCP port forwarder for container localhost previews.

Binds an ephemeral port on `127.0.0.1:0` and forwards raw TCP streams to
`(container_ip, container_port)`. Using a real loopback origin rather than
a path-prefixed HTTP proxy preserves root-relative asset URLs (`/assets/...`),
Vite/Next.js HMR WebSockets, and avoids host port collisions when multiple
containerized agents run dev servers on the same container port (e.g. 5173).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

logger = logging.getLogger(__name__)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class PortForwarder:
    """Forwards `127.0.0.1:<host_port>` -> `<target_host>:<target_port>`."""

    def __init__(self, target_host: str, target_port: int) -> None:
        self.target_host = target_host
        self.target_port = int(target_port)
        self.host_port: int = 0
        self._server: asyncio.AbstractServer | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.host_port}"

    async def start(self) -> int:
        if self._server is not None:
            return self.host_port

        async def _handle(
            client_reader: asyncio.StreamReader,
            client_writer: asyncio.StreamWriter,
        ) -> None:
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(self.target_host, self.target_port),
                    timeout=5.0,
                )
            except Exception as exc:
                logger.debug(
                    "Preview forwarder could not reach %s:%s: %s",
                    self.target_host, self.target_port, exc,
                )
                with contextlib.suppress(Exception):
                    client_writer.close()
                return

            t1 = asyncio.create_task(_pipe(client_reader, upstream_writer))
            t2 = asyncio.create_task(_pipe(upstream_reader, client_writer))
            try:
                await asyncio.gather(t1, t2, return_exceptions=True)
            finally:
                for t in (t1, t2):
                    if not t.done():
                        t.cancel()

        self._server = await asyncio.start_server(_handle, host="127.0.0.1", port=0)
        sock = self._server.sockets[0]
        self.host_port = int(sock.getsockname()[1])
        return self.host_port

    async def stop(self) -> None:
        if self._server is None:
            return
        srv = self._server
        self._server = None
        srv.close()
        with contextlib.suppress(Exception):
            await srv.wait_closed()

    def to_dict(self) -> dict[str, object]:
        return {
            "container_port": self.target_port,
            "host_port": self.host_port,
            "url": self.url,
        }
