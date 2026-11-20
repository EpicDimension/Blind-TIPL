"""Expose durable PID service jobs over MCP stdio."""

from functools import partial
from http.client import HTTPException
import sys
from typing import Annotated

from .client import Client, ClientError
from .protocol import MAX_RESULT_PAGE_LENGTH, RESULT_PAGE_LENGTH, identifier, job_id_segment, validate_bundle


def run_mcp(url, token):
    if sys.version_info < (3, 11):
        raise RuntimeError("the MCP adapter requires Python 3.11 or newer")
    try:
        from anyio import CapacityLimiter, to_thread
        from mcp.server import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError
        from mcp.types import ToolAnnotations
        from pydantic import Field
    except ImportError as error:
        raise RuntimeError('install the MCP adapter with python -m pip install ".[mcp]"') from error

    client = Client(url, token)
    server = MCPServer(
        "PID System",
        instructions="Submit a compiler .xd bundle, keep its job ID, then read its result. "
                     "Jobs remain in the PID service after this MCP connection closes.",
    )
    limiter = CapacityLimiter(4)
    Offset = Annotated[int, Field(strict=True, ge=0)]
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
    service_errors = {
        400: "invalid request",
        401: "invalid project token",
        404: "job not found in this project",
        409: "idempotency key already used for a different bundle",
        429: "project queue is full",
    }

    async def request(operation, *args, retry_hint="", **kwargs):
        try:
            return await to_thread.run_sync(partial(operation, *args, **kwargs), limiter=limiter)
        except ClientError as error:
            if error.status == 0:
                raise ToolError(f"Could not read a PID service response.{retry_hint}") from None
            if error.status == 404 and operation == client.result_page and str(error) == "unknown route":
                raise ToolError("Update the PID service to enable result pages.") from None
            reason = service_errors.get(error.status)
            if reason is not None:
                raise ToolError(f"PID service HTTP {error.status}: {reason}") from None
            raise ToolError(f"PID service request failed (HTTP {error.status}).{retry_hint}") from None
        except (HTTPException, OSError, ValueError):
            raise ToolError(f"Could not read a PID service response.{retry_hint}") from None

    def checked_id(value, label, validate=job_id_segment):
        try:
            return validate(value)
        except ValueError:
            raise ToolError(f"Invalid {label}. Use 1 to 128 ASCII letters, digits, '.', '_' or '-'.") from None

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True))
    async def pid_submit(
        entry: Annotated[str, Field(description="Relative path to the entry .xd file")],
        files: Annotated[dict[str, str], Field(description="Relative paths mapped to source text")],
        optimize: Annotated[bool, Field(strict=True)] = True,
        key: Annotated[str | None, Field(description="Optional project-scoped idempotency key")] = None,
    ) -> dict[str, object]:
        """Queue a compiler script bundle and return its durable job ID and status."""
        try:
            bundle = validate_bundle({"entry": entry, "files": files, "optimize": optimize})
        except ValueError as error:
            raise ToolError(str(error)) from None
        if key is not None:
            checked_id(key, "idempotency key", identifier)
            retry = " Retry with the same bundle and idempotency key to recover its ID."
        else:
            retry = " Submission may already have reached the service."
        return await request(client.submit, bundle, key=key, retry_hint=retry)

    @server.tool(annotations=read_only)
    async def pid_status(job_id: str) -> dict[str, object]:
        """Read the current state of a job in this project."""
        return await request(client.job, checked_id(job_id, "job ID"))

    @server.tool(annotations=read_only)
    async def pid_result(
        job_id: str,
        wait_ms: Annotated[int, Field(strict=True, ge=0, le=1000)] = 500,
        stdout_offset: Offset | None = 0,
        stderr_offset: Offset | None = 0,
        limit: Annotated[int, Field(strict=True, ge=1, le=MAX_RESULT_PAGE_LENGTH)] = RESULT_PAGE_LENGTH,
    ) -> dict[str, object]:
        """Wait briefly for a job. Read terminal stdout and stderr in pages of Unicode characters.

        Send the returned stdout_next_offset and stderr_next_offset for further pages.
        A null offset skips an exhausted stream. Pending jobs return only status.
        """
        return await request(client.result_page, checked_id(job_id, "job ID"), wait_ms=wait_ms,
                             stdout_offset=stdout_offset, stderr_offset=stderr_offset, limit=limit)

    @server.tool(annotations=ToolAnnotations(idempotentHint=True, openWorldHint=True))
    async def pid_cancel(job_id: str) -> dict[str, object]:
        """Request cancellation of a job in this project and return its status."""
        return await request(client.cancel, checked_id(job_id, "job ID"))

    with client.read_session():
        server.run(transport="stdio")
    return 0
