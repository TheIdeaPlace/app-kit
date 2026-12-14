"""The AI-provider layer shared by The Idea Place's apps (TheIdeaPlace/app-kit#51).

- ``secrets``: API keys and other secrets in the system's own store.
- ``keys``: finding a provider's API key, and telling one apart from other text.
- ``prices``: what models cost, from ``prices.json``, and costs as words.

No wx and nothing outside the standard library. Import the module you need:
``from theideaplace_appkit.ai import keys``.
"""
