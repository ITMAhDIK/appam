"""Explicit live smoke test for the configured managed AI provider.

Run from backend/orchestrator:
  python ../../scripts/check_ai_provider.py
The script never prints credentials or prompts.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "orchestrator"))
from ai_engine import AIConfigurationError, AIProviderError, call_model

async def main():
    try:
        text, model = await call_model(
            system_prompt="Reply with exactly: APPAM_PROVIDER_OK",
            user_prompt="Connectivity check. Reply with exactly: APPAM_PROVIDER_OK",
            agent_role="product",
        )
    except AIConfigurationError as exc:
        print(f"CONFIGURATION_ERROR: {exc}")
        return 2
    except AIProviderError as exc:
        print(f"PROVIDER_ERROR: {exc}")
        return 3
    print(f"Provider reachable. Configured model: {model}")
    print(f"Response received: {bool(text.strip())}")
    return 0

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
