
import asyncio

from app.agent.ai_providers.provider_manager import get_provider_manager


def _generate_text(prompt: str, *, json_mode: bool = False) -> str:
    manager = get_provider_manager()
    if json_mode:
        try:
            return manager.generate_text(prompt, json_mode=True)
        except TypeError:
            return manager.generate_text(prompt)
    return manager.generate_text(prompt)


async def generate_gemini_text(prompt: str, *, json_mode: bool = False) -> str:
    return await asyncio.to_thread(
        _generate_text,
        prompt,
        json_mode=json_mode,
    )
