"""Check that the configured OpenRouter model currently supports structured JSON."""

from __future__ import annotations

import argparse
import json
import urllib.request

from backend.config import Settings


def main() -> int:
    defaults = Settings(_env_file=None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=defaults.openrouter_model)
    parser.add_argument("--base-url", default=str(defaults.openrouter_base_url))
    args = parser.parse_args()
    with urllib.request.urlopen(f"{args.base_url.rstrip('/')}/models", timeout=20) as response:
        models = json.load(response).get("data", [])
    model = next((item for item in models if item.get("id") == args.model), None)
    if model is None:
        print(f"Configured OpenRouter model is unavailable: {args.model}")
        return 1
    supported = set(model.get("supported_parameters", []))
    missing = {"response_format", "structured_outputs"} - supported
    if missing:
        print(f"Model {args.model} lacks structured-output support: {sorted(missing)}")
        return 1
    pricing = model.get("pricing", {})
    print(
        json.dumps(
            {
                "model": args.model,
                "context_length": model.get("context_length"),
                "pricing": pricing,
                "structured_outputs": True,
                "expiration_date": model.get("expiration_date"),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
