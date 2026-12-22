"""
Code execution tools — secure Python via Monty.

Uses pydantic-monty 1.x (a minimal, secure Python interpreter written in Rust)
to let the agent run simple Python code for data manipulation, formatting,
counting, math, etc. — without filesystem or network access.

The interpreter never runs in this process. ``AsyncMonty`` owns a small pool of
``monty`` worker subprocesses (the binary ships in the ``pydantic-monty-runtime``
wheel); each ``run_python`` call checks out a fresh session, feeds it one
snippet, and returns the worker. A worker that crashes or is killed at a limit
is replaced by the pool, so one bad snippet cannot break later calls.

Nothing is mounted and no ``os=`` handler is passed, so the sandbox has no
filesystem, no environment variables, and no network modules. Legacy helpers
run in the sandbox. Only Python literal conversion needs a separate, bounded
interpreter because Monty does not include ast.literal_eval.
"""

import asyncio
import sys
import sysconfig
from pathlib import Path

import logfire
import pydantic_monty
from pydantic_ai import FunctionToolset, RunContext

from api.src.sernia_ai.deps import SerniaDeps

code_toolset = FunctionToolset()

# Cap output to avoid blowing up context
_OUTPUT_CAP = 5_000

# ---------------------------------------------------------------------------
# Resource limits
# ---------------------------------------------------------------------------
# Enforced inside the worker for every call. The agent's snippets are small
# data-shaping jobs over tool output that already fits in a model context, so
# they finish in milliseconds and a few MB; these numbers are generous for that
# work and tight enough that a runaway loop costs seconds, not a stuck run.
#
# - max_feed_duration_secs: execution time for one snippet. Time spent inside a
#   a host call or sleep is not counted, so each has a separate bound.
# - max_memory: sandbox heap. With _MAX_WORKERS workers the worst case is
#   _MAX_WORKERS x 64 MiB on top of the API process.
# - max_recursion_depth: Monty's default, stated so it is visible here.
# - max_suspensions: host round trips, including name lookups and OS calls.
# - max_total_sleep_secs: `time.sleep()` is now importable and the agent has no
#   reason to wait inside a tool call; asking for more raises TimeoutError.
_LIMITS: pydantic_monty.ResourceLimits = {
    "max_feed_duration_secs": 10.0,
    "max_memory": 64 * 1024 * 1024,
    "max_recursion_depth": 1000,
    "max_suspensions": 10_000,
    "max_total_sleep_secs": 5.0,
}

# ---------------------------------------------------------------------------
# Worker pool
# ---------------------------------------------------------------------------
# One pool per process, created on the first run_python call and reused. The
# API shuts it down from its lifespan (api/index.py); a process that exits
# without doing so (pytest, a script) still takes its workers down with it.
_MIN_WORKERS = 1
_MAX_WORKERS = 4
# How long a call waits for a free worker before giving up with an error.
_CHECKOUT_TIMEOUT_SECS = 10.0
# Host-side backstop: a worker that has not answered in this long is killed.
# The in-sandbox time limit normally fires first; this covers an interpreter
# that is wedged somewhere the limit is not checked.
_REQUEST_TIMEOUT_SECS = 30.0

_pool: pydantic_monty.AsyncMonty | None = None
_pool_lock = asyncio.Lock()


def _monty_binary() -> Path:
    """The worker binary installed next to this interpreter.

    Pinned explicitly so a `monty` earlier on PATH, or a MONTY_BIN variable,
    can never be what runs model-written code.
    """
    return Path(sysconfig.get_path("scripts")) / "monty"


async def _get_pool() -> pydantic_monty.AsyncMonty:
    global _pool
    if _pool is None:
        async with _pool_lock:
            if _pool is None:
                pool = pydantic_monty.AsyncMonty(
                    binary_path=_monty_binary(),
                    min_processes=_MIN_WORKERS,
                    max_processes=_MAX_WORKERS,
                    checkout_timeout=_CHECKOUT_TIMEOUT_SECS,
                    request_timeout=_REQUEST_TIMEOUT_SECS,
                )
                await pool.__aenter__()
                _pool = pool
    return _pool


async def warm_code_sandbox() -> None:
    """Start the pool and run one snippet, raising if the sandbox cannot run.

    Called at API startup on hosted environments so a deploy whose image cannot
    run the worker binary fails its health check instead of going live.
    """
    pool = await _get_pool()
    async with pool.checkout(limits=_LIMITS) as session:
        await session.feed_run(_PRELUDE)
        if await session.feed_run("1 + 1") != 2:
            raise RuntimeError("run_python sandbox returned a wrong result for 1 + 1")


async def shutdown_code_sandbox() -> None:
    """Stop the worker pool. A later run_python call starts a new one."""
    global _pool
    pool, _pool = _pool, None
    if pool is not None:
        await pool.__aexit__(None, None, None)


# A separate feed preserves the snippet's line numbers and final expression.
_PRELUDE = Path(__file__).with_name("code_prelude.py").read_text(encoding="utf-8")
_LITERAL_WORKER = Path(__file__).with_name("literal_json_worker.py")
_LITERAL_BYTES = 64 * 1024
_LITERAL_CALLS = 32
_LITERAL_TIMEOUT = 2.0


async def _literal_json(s: str) -> str:
    """Convert Python literal text to JSON. Monty has no ast.literal_eval."""
    if not isinstance(s, str):
        raise TypeError("json_dumps expects Python literal text")
    if len(s) > _LITERAL_BYTES or len(data := s.encode()) > _LITERAL_BYTES:
        raise ValueError("json_dumps input exceeds 64 KiB")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-S",
        str(_LITERAL_WORKER),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={},
    )
    try:
        output, _ = await process.communicate(data)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        raise ValueError("json_dumps exceeded a resource limit or could not encode this value")
    return output.decode()


_EXTERNAL_FUNCTIONS = {"_literal_json": _literal_json}


class _PrintBuffer:
    """Print sink that keeps the first `limit` characters and drops the rest.

    The tool only ever returns `_OUTPUT_CAP` characters, so there is no reason
    to hold megabytes of output from a print loop in the API process.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._parts: list[str] = []
        self._size = 0

    def __call__(self, _stream: str, text: str) -> None:
        room = self._limit - self._size
        if room > 0:
            kept = text[:room]
            self._parts.append(kept)
            self._size += len(kept)

    @property
    def text(self) -> str:
        return "".join(self._parts)


async def _execute(
    session: pydantic_monty.AsyncMontySession, code: str, printed: _PrintBuffer
) -> object:
    # A coroutine registered with feed_run would require an explicit await in
    # old skills. Resume the synchronous helper with its asynchronously obtained
    # value instead. Monty handles all OS calls and unknown names as usual.
    state = await session.feed_start(code, print_callback=printed)
    calls = 0
    remaining = _LITERAL_TIMEOUT
    loop = asyncio.get_running_loop()
    while not isinstance(state, pydantic_monty.MontyComplete):
        if (
            isinstance(state, pydantic_monty.AsyncFunctionSnapshot)
            and not state.is_os_function
            and state.function_name in _EXTERNAL_FUNCTIONS
        ):
            calls += 1
            started = loop.time()
            try:
                if calls > _LITERAL_CALLS:
                    raise ValueError("Too many json_dumps calls. Use json.dumps on native objects.")
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining):
                    value = await _EXTERNAL_FUNCTIONS[state.function_name](
                        *state.args, **state.kwargs
                    )
            except (TypeError, ValueError) as exc:
                result = {"exception": exc}
            except TimeoutError:
                result = {"exception": TimeoutError("json_dumps exceeded its time limit")}
            else:
                result = {"return_value": value}
            remaining -= loop.time() - started
            state = await state.resume(result)
        else:
            state = await state.resume_auto()
    return state.output


def _describe_error(exc: pydantic_monty.MontyError) -> str:
    """One line for the model: `ErrorType: message`, plus the line when known."""
    if isinstance(exc, pydantic_monty.MontyCrashedError):
        if exc.timed_out:
            return (
                f"TimeoutError: the sandbox did not respond within {_REQUEST_TIMEOUT_SECS:g}s "
                "and was stopped"
            )
        return "the sandbox process crashed while running this code; it has been restarted"

    if isinstance(exc, pydantic_monty.MontySyntaxError | pydantic_monty.MontyRuntimeError):
        message = exc.display(format="type-msg")
        # The first feed contains the helpers. Report the line calling a
        # helper in the user's snippet, not its definition in the prelude.
        frames = [frame for frame in exc.traceback() if frame.filename != "<python-input-0>"]
        if frames:
            return f"{message} (line {frames[-1].line})"
        return message
    return str(exc)


@code_toolset.tool
async def run_python(
    ctx: RunContext[SerniaDeps],
    code: str,
) -> str:
    """Execute Python code in a secure sandbox and return the result.

    Use this for data manipulation, string formatting, math, counting, sorting,
    filtering, date calculations, or any computation on data from other tools.

    The code runs in Monty — a minimal secure Python interpreter. It supports
    core Python (variables, functions, loops, list/dict comprehensions, f-strings,
    slicing, math, dataclasses, simple classes without inheritance). No filesystem
    or network access. Each call is limited to 10 seconds of execution and 64 MB
    of memory.

    Output: The last expression value AND any print() output are both returned.
    Use print() for multi-line results (e.g. inside loops). If your code has
    no final expression, print() is the only way to produce output.

    Standard-library imports work: json, re, math, datetime, decimal, csv,
    collections, itertools, functools, random, hashlib, base64, copy, bisect,
    time, typing. Not available: zoneinfo, statistics, string, and all
    third-party packages (no pandas, numpy, requests). `datetime.now()` is UTC.

    These helper functions are also available directly (no imports needed):

    **Datetime**:
    - now_iso() → current datetime as ISO string
    - parse_date("2025-06-15") → ISO datetime string
    - format_date(iso, "%Y-%m-%d") → formatted string
    - days_between(iso_a, iso_b) → integer days as string (b minus a, floored)
    - hours_between(iso_a, iso_b) → decimal hours as string (b minus a, e.g. "19.6")
    - add_days(iso, "30") → ISO string with days added
    - epoch_to_iso("1719446400000") → ISO string from epoch milliseconds
    - iso_to_epoch(iso) → epoch milliseconds as string

    **JSON**:
    - json_loads(s) → Python representation as text
    - json_dumps(s) → JSON string from Python literal text (64 KiB, 32 calls).
      Prefer import json and json.dumps(obj) for native objects and loops.

    **Regex**:
    - re_findall(pattern, string) → list of matches as text
    - re_sub(pattern, repl, string) → substituted string

    **Math**:
    - math_fn("sqrt", "144") → "12.0" (also: ceil, floor, log, pow, etc.)

    Args:
        code: Python code to execute. The return value of the last expression is captured.
    """
    printed = _PrintBuffer(_OUTPUT_CAP + 1)
    try:
        pool = await _get_pool()
        # A fresh session per call: nothing carries over between calls, and a
        # session that hit a limit is never fed again.
        async with pool.checkout(limits=_LIMITS) as session:
            await session.feed_run(_PRELUDE)
            result = await _execute(session, code, printed)
    except pydantic_monty.MontyCrashedError as e:
        logfire.warn(f"run_python worker lost: {e}", timed_out=e.timed_out)
        return f"Code execution error: {_describe_error(e)}"
    except pydantic_monty.MontyError as e:
        logfire.info(f"run_python MontyError: {e}")
        return f"Code execution error: {_describe_error(e)}"
    except Exception as e:
        # Not the snippet's fault: the pool could not start, or no worker came
        # free in time. Still returned as text so the run can carry on.
        logfire.exception("run_python sandbox unavailable")
        return f"Code execution error: sandbox unavailable ({type(e).__name__}: {e})"

    # Build output: captured print() lines + final expression value
    parts: list[str] = []
    if printed.text:
        parts.append(printed.text.rstrip("\n"))
    if result is not None:
        parts.append(str(result))
    output = "\n".join(parts) if parts else "(no return value)"

    if len(output) > _OUTPUT_CAP:
        output = output[:_OUTPUT_CAP] + "\n...(truncated)"
    return output
