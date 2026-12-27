"""Free, OpenAI-compatible model providers. Settings come from the .env file."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from openai import AsyncOpenAI

HERE = Path(__file__).parent
ENV_FILE = HERE / ".env" if (HERE / ".env").exists() else HERE.parent / ".env"


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    key_name: str
    model: str
    signup: str
    # Reasoning settings are not standardised, so each provider spells its own.
    effort: dict = field(default_factory=dict)


PROVIDERS = {
    "nvidia": Provider("NVIDIA Build", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY",
                       "nvidia/nemotron-3.5-super-vl-120b-a12b", "https://build.nvidia.com",
                       {"none": {"reasoning_effort": "none"}, "low": {"reasoning_effort": "low"}, "high": {"reasoning_effort": "high"}}),
    "openrouter": Provider("OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
                           "nvidia/nemotron-3.5-super-vl:free", "https://openrouter.ai/keys",
                           {"none": {"reasoning": {"enabled": False}}, "low": {"reasoning": {"effort": "low"}}, "high": {"reasoning": {"effort": "high"}}}),
}


@dataclass(frozen=True)
class Settings:
    provider: Provider
    key: str
    user_model: str
    lead_model: str

    def client(self) -> AsyncOpenAI:
        # Free tiers are often busy, so the SDK gets extra retries with backoff.
        return AsyncOpenAI(api_key=self.key, base_url=self.provider.base_url, max_retries=5, timeout=180)


def load() -> Settings:
    """Read .env again each time, so a new key works without restarting the app."""
    load_dotenv(ENV_FILE, override=True)
    name = os.getenv("CROWDTEST_PROVIDER", "nvidia").strip().lower()
    if name not in PROVIDERS:
        raise ValueError(f"CROWDTEST_PROVIDER in .env must be one of: {', '.join(PROVIDERS)}.")
    p = PROVIDERS[name]
    return Settings(p, os.getenv(p.key_name, "").strip(),
                    os.getenv("CROWDTEST_USER_MODEL", "").strip() or p.model,
                    os.getenv("CROWDTEST_LEAD_MODEL", "").strip() or p.model)
