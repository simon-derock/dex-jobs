"""
LLM layer — initialize all provider clients on import.
"""

from dex.llm import cerebras_client, mistral_client, cloudflare_client, cohere_client


def init_providers():
    """Initialize all LLM providers. Call once at startup."""
    cerebras_client.init()
    mistral_client.init()
    cloudflare_client.init()
    cohere_client.init()
