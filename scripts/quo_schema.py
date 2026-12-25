"""Compare the four generated Quo tools with the public schema. Use --write for review."""

import argparse
import json
import sys
from pathlib import Path
from urllib.request import urlopen

URL = "https://openphone-public-api-prod.s3.us-west-2.amazonaws.com/public/openphone-public-api-v1-prod.json"
SNAPSHOT = Path(__file__).resolve().parents[1] / "api/src/sernia_ai/tools/quo_openapi.json"
ROUTES = {
    "/v1/calls": ("get", "listCalls_v1"),
    "/v1/calls/{callId}": ("get", "getCallById_v1"),
    "/v1/contact-custom-fields": ("get", "getContactCustomFields_v1"),
    "/v1/contacts/{id}": ("delete", "deleteContact_v1"),
}


def project(source: dict) -> dict:
    """Preserve tool descriptions and parameter order. Never import new operations."""
    schemas = {}

    def clean(item):
        if isinstance(item, list):
            return [clean(value) for value in item]
        if not isinstance(item, dict):
            return item
        if "$ref" in item:
            prefix = "#/components/schemas/"
            name = item["$ref"].removeprefix(prefix)
            if item["$ref"] != prefix + name or "/" in name:
                raise ValueError("Only local schema references are allowed")
            if name not in schemas:
                schemas[name] = {}  # A schema can refer to itself.
                schemas[name] = clean(source["components"]["schemas"][name])
        result = {k: clean(v) for k, v in item.items() if k not in {"example", "examples"}}
        # Match the original tool descriptions, including first-sentence trimming.
        description = result.get("description")
        if isinstance(description, str) and len(description) > 120:
            period = description.find(". ")
            if 20 < period < 200:
                result["description"] = description[: period + 1]
        return result

    paths = {}
    for path, (method, name) in ROUTES.items():
        op = clean(source["paths"][path][method])
        if op["operationId"] != name:
            raise ValueError(f"Review the operation for {method} {path}")
        if path == "/v1/calls":
            op["parameters"] = [p for p in op["parameters"] if not p.get("deprecated")]
        paths[path] = {method: op}
    return {
        "openapi": source["openapi"],
        "info": {k: source["info"][k] for k in ("title", "version")},
        "paths": paths,
        "components": {
            "schemas": schemas,
            "securitySchemes": source["components"]["securitySchemes"],
        },
        "security": source["security"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    with urlopen(URL, timeout=30) as response:
        current = project(json.load(response))
    if args.write:
        SNAPSHOT.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n")
    elif current != json.loads(SNAPSHOT.read_text()):
        print("Quo's tool contract changed. Run scripts/quo_schema.py --write and review the diff.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
