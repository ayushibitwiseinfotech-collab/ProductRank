"""
Unit and integration tests for LocalImageGenerator engine.

Verifies:
- Lazy model loading (weights not loaded on boot or init).
- Proactive memory guard and InsufficientMemoryError.
- Explicit mock mode functionality without weight downloads.
- Real mode strict error handling (ModelNotInstalledError without silent fallback).
- Single-worker concurrency lock and GenerationBusyError.
- Prompt and dimension validation (InvalidPromptError, ValueError).
- Integration with store-isolated storage and processor.
- Seed reproducibility.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import pytest

from app.services.image_generation.config import config
from app.services.image_generation.generator import (
    GenerationBusyError,
    GenerationResult,
    ImageGenerationEngineError,
    InsufficientMemoryError,
    InvalidPromptError,
    LocalImageGenerator,
    ModelNotInstalledError,
    check_memory_safety,
    get_available_system_memory_gb,
)
from app.services.image_generation.storage import ImageStorage


@pytest.fixture
def temp_storage(tmp_path: Path) -> ImageStorage:
    """Fixture providing an isolated ImageStorage rooted in a temporary directory."""
    return ImageStorage(root_dir=tmp_path / "storage")


@pytest.fixture
def mock_generator(temp_storage: ImageStorage, tmp_path: Path) -> LocalImageGenerator:
    """Fixture providing a LocalImageGenerator in mock mode with isolated storage."""
    return LocalImageGenerator(
        model_dir=tmp_path / "models",
        mode="mock",
        min_ram_gb=1.0,
        storage=temp_storage,
    )


# ---------------------------------------------------------------------------
# Lazy Loading and Status Tests
# ---------------------------------------------------------------------------

def test_lazy_loading_initial_state(mock_generator: LocalImageGenerator) -> None:
    """Model pipeline must remain None upon initialization and not load prematurely."""
    assert mock_generator._pipeline is None
    assert mock_generator.is_loaded() is False
    assert mock_generator.is_mock_mode() is True


def test_model_installed_check_missing_dir(tmp_path: Path) -> None:
    """Missing model directory returns False for is_model_installed."""
    gen = LocalImageGenerator(model_dir=tmp_path / "nonexistent", mode="local")
    assert gen.is_model_installed() is False


def test_model_installed_check_with_files(tmp_path: Path) -> None:
    """Model directory with model_index.json returns True for is_model_installed."""
    model_dir = tmp_path / "fake_model"
    model_dir.mkdir(parents=True)
    (model_dir / "model_index.json").write_text("{}", encoding="utf-8")

    gen = LocalImageGenerator(model_dir=model_dir, mode="local")
    assert gen.is_model_installed() is True


# ---------------------------------------------------------------------------
# Memory Guard Tests
# ---------------------------------------------------------------------------

def test_get_available_system_memory_returns_positive() -> None:
    """Available memory check returns a positive float representing GB."""
    ram_gb = get_available_system_memory_gb()
    assert isinstance(ram_gb, float)
    assert ram_gb > 0.0


def test_memory_guard_raises_on_insufficient_ram() -> None:
    """Setting an impossibly high RAM requirement triggers InsufficientMemoryError."""
    with pytest.raises(InsufficientMemoryError) as exc_info:
        check_memory_safety(min_required_gb=99999.0)
    assert "Insufficient available RAM" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Strict Real Mode Handling (No Silent Fallback)
# ---------------------------------------------------------------------------

def test_real_mode_raises_when_weights_missing(tmp_path: Path) -> None:
    """Real mode must raise ModelNotInstalledError when weights are missing, never silent mock."""
    gen = LocalImageGenerator(model_dir=tmp_path / "empty_models", mode="local", min_ram_gb=0.1)
    with pytest.raises(ModelNotInstalledError) as exc_info:
        gen.load_model()
    assert "Local AI model weights not found" in str(exc_info.value)


@pytest.mark.asyncio
async def test_real_mode_generate_raises_when_weights_missing(
    tmp_path: Path, temp_storage: ImageStorage
) -> None:
    """Calling generate() in real mode without weights raises ModelNotInstalledError."""
    gen = LocalImageGenerator(
        model_dir=tmp_path / "empty_models",
        mode="local",
        min_ram_gb=0.1,
        storage=temp_storage,
    )
    with pytest.raises(ModelNotInstalledError):
        await gen.generate(
            prompt="E-commerce studio photograph of wooden chair",
            store_domain="test-store.myshopify.com",
            product_id="12345",
        )


# ---------------------------------------------------------------------------
# Prompt and Dimension Validation Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_empty_prompt_raises_invalid_prompt_error(mock_generator: LocalImageGenerator) -> None:
    """Empty or whitespace-only prompt raises InvalidPromptError."""
    with pytest.raises(InvalidPromptError):
        await mock_generator.generate(
            prompt="   ",
            store_domain="test-store.myshopify.com",
            product_id="12345",
        )


@pytest.mark.asyncio
async def test_invalid_dimensions_raises_value_error(mock_generator: LocalImageGenerator) -> None:
    """Dimensions outside permitted range raise ValueError."""
    with pytest.raises(ValueError):
        await mock_generator.generate(
            prompt="Valid prompt",
            store_domain="test-store.myshopify.com",
            product_id="12345",
            width=32,  # Below min 64
        )


# ---------------------------------------------------------------------------
# Mock Mode Generation & Persistence Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_mock_generation_produces_valid_image(mock_generator: LocalImageGenerator) -> None:
    """Mock generation creates a valid image file, saves it, and returns full metadata."""
    result = await mock_generator.generate(
        prompt="Commercial e-commerce studio hero photograph of Ceramic Mug",
        store_domain="nordic-crafts.myshopify.com",
        product_id="892182",
        negative_prompt="blurry, text, logo",
        width=512,
        height=512,
        seed=42,
        output_format="WEBP",
    )

    assert isinstance(result, GenerationResult)
    assert result.mock_mode is True
    assert result.width == 512
    assert result.height == 512
    assert result.format == "WEBP"
    assert result.mime_type == "image/webp"
    assert result.file_size_bytes > 0
    assert len(result.sha256) == 64
    assert result.static_url.startswith("/static/generated_images/nordic-crafts.myshopify.com/892182/")
    assert result.image_path.is_file()
    assert result.generation_time_ms > 0

    # Ensure result dictionary serialization
    d = result.to_dict()
    assert d["filename"] == result.filename
    assert d["static_url"] == result.static_url


@pytest.mark.asyncio
async def test_mock_generation_seed_reproducibility(mock_generator: LocalImageGenerator) -> None:
    """Same seed produces identical synthetic mock images and SHA256 hashes."""
    res1 = await mock_generator.generate(
        prompt="Identical prompt for seed test",
        store_domain="seed-test.myshopify.com",
        product_id="100",
        seed=1337,
    )
    res2 = await mock_generator.generate(
        prompt="Identical prompt for seed test",
        store_domain="seed-test.myshopify.com",
        product_id="200",
        seed=1337,
    )

    assert res1.sha256 == res2.sha256
    assert res1.file_size_bytes == res2.file_size_bytes


# ---------------------------------------------------------------------------
# Concurrency Lock Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_single_worker_concurrency_lock(mock_generator: LocalImageGenerator) -> None:
    """When a generation is in progress, a concurrent generation with wait_for_lock=False raises GenerationBusyError."""
    # Simulate a running task holding the lock
    await mock_generator._lock.acquire()
    try:
        with pytest.raises(GenerationBusyError) as exc_info:
            await mock_generator.generate(
                prompt="Another prompt",
                store_domain="test.myshopify.com",
                product_id="123",
                wait_for_lock=False,
            )
        assert "currently running" in str(exc_info.value)
    finally:
        mock_generator._lock.release()


# ---------------------------------------------------------------------------
# Unload Model Test
# ---------------------------------------------------------------------------

def test_unload_model_cleans_pipeline(mock_generator: LocalImageGenerator) -> None:
    """Unload model removes pipeline instance and resets state."""
    mock_generator._pipeline = "dummy_pipeline_object"
    assert mock_generator.is_loaded() is True

    mock_generator.unload_model()
    assert mock_generator.is_loaded() is False
    assert mock_generator._pipeline is None
