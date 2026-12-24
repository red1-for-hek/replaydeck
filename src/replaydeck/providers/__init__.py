"""The model APIs replaydeck can record."""

from replaydeck.providers.anthropic import Anthropic
from replaydeck.providers.base import Provider
from replaydeck.providers.ollama import Ollama
from replaydeck.providers.openai_compat import OpenAICompat
from replaydeck.providers.openai_responses import OpenAIResponses

PROVIDERS: tuple[Provider, ...] = (
    OpenAICompat(),
    OpenAIResponses(),
    Anthropic(),
    Ollama(),
)


def find_provider(method: str, path: str) -> Provider | None:
    """Choose the provider for a request, or ``None`` if the endpoint is not supported."""
    if method != "POST":
        return None
    return next((provider for provider in PROVIDERS if path.endswith(provider.path)), None)


__all__ = ["PROVIDERS", "Provider", "find_provider"]
