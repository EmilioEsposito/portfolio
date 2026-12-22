"""One isolated conversion for the legacy json_dumps helper. No application imports."""

import ast
import json
import resource
import sys


def main() -> int:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (1, 1))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (64 * 1024 * 1024,) * 2)
    data = sys.stdin.buffer.read(65537)
    if len(data) > 65536:
        return 1
    try:
        value = ast.literal_eval(data.decode())
    except (SyntaxError, ValueError, TypeError):
        result = data  # Preserve non-literal text.
    else:
        result = json.dumps(value, default=str).encode()
    if len(result) > 256 * 1024:
        return 1
    sys.stdout.buffer.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
