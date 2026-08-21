"""Test-suite-wide guarantees: no real LLM calls, no network."""
import os

os.environ.pop("OPENROUTER_API_KEY", None)