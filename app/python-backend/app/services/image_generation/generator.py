"""Local and mock image generation engine.

Mock mode uses Pillow and requires no model downloads.
Local mode requires previously installed model weights.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from app.services.image_generation.processor import ImageProcessor
from app.services.image_generation.storage import ImageStorage


class ImageGenerationEngineError(Exception):
    """Base exception for image generation failures."""


class InsufficientMemoryError(ImageGenerationEngineError):
    """Raised when insufficient system memory is available."""


class InvalidPromptError(ImageGenerationEngineError):
    """Raised when a generation prompt is invalid."""


class ModelNotInstalledError(ImageGenerationEngineError):
    """Raised when local model weights are unavailable."""


class GenerationBusyError(ImageGenerationEngineError):
    """Raised when another generation is already running."""


@dataclass
class GenerationResult:
    """Metadata returned after generating and saving an image."""

    filename: str
    image_path: Path
    static_url: str
    width: int
    height: int
    format: str
    mime_type: str
    file_size_bytes: int
    sha256: str
    generation_time_ms: int
    mock_mode: bool
    seed: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "image_path": str(self.image_path),
            "static_url": self.static_url,
            "width": self.width,
            "height": self.height,
            "format": self.format,
            "mime_type": self.mime_type,
            "file_size_bytes": self.file_size_bytes,
            "sha256": self.sha256,
            "generation_time_ms": self.generation_time_ms,
            "mock_mode": self.mock_mode,
            "seed": self.seed,
        }


def get_available_system_memory_gb() -> float:
    """Return available physical memory in GB without requiring psutil."""

    try:
        import psutil

        return float(psutil.virtual_memory().available / (1024 ** 3))
    except ImportError:
        pass

    if os.name == "nt":
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)

        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(
            ctypes.byref(status)
        ):
            raise ImageGenerationEngineError(
                "Unable to determine available system memory."
            )

        return float(status.ullAvailPhys / (1024 ** 3))

    try:
        available_pages = os.sysconf("SC_AVPHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")

        return float(
            available_pages * page_size / (1024 ** 3)
        )
    except (ValueError, OSError, AttributeError) as exc:
        raise ImageGenerationEngineError(
            "Unable to determine available system memory."
        ) from exc


def check_memory_safety(min_required_gb: float = 4.0) -> float:
    """Check available RAM before attempting to load a real model."""

    if min_required_gb <= 0:
        raise ValueError("Minimum RAM requirement must be positive.")

    available = get_available_system_memory_gb()

    if available < min_required_gb:
        raise InsufficientMemoryError(
            "Insufficient available RAM: "
            f"{available:.2f} GB available; "
            f"{min_required_gb:.2f} GB required."
        )

    return available


class LocalImageGenerator:
    """Generate product images using mock or locally installed models."""

    MIN_DIMENSION = 64
    MAX_DIMENSION = 4472

    MIME_TYPES = {
        "WEBP": "image/webp",
        "JPEG": "image/jpeg",
        "JPG": "image/jpeg",
        "PNG": "image/png",
    }

    def __init__(
        self,
        model_dir: str | Path | None = None,
        mode: str = "local",
        min_ram_gb: float = 4.0,
        storage: ImageStorage | None = None,
    ):
        normalized_mode = str(mode).strip().lower()

        if normalized_mode not in {"mock", "local"}:
            raise ValueError("Mode must be either 'mock' or 'local'.")

        if min_ram_gb <= 0:
            raise ValueError("Minimum RAM requirement must be positive.")

        self.model_dir = Path(
            model_dir or "models"
        ).expanduser().resolve()

        self.mode = normalized_mode
        self.min_ram_gb = float(min_ram_gb)
        self.storage = storage or ImageStorage()

        # Models are never loaded during initialization.
        self._pipeline = None

        # One generation job at a time.
        self._lock = asyncio.Lock()

    def is_mock_mode(self) -> bool:
        return self.mode == "mock"

    def is_loaded(self) -> bool:
        return self._pipeline is not None

    def is_model_installed(self) -> bool:
        return (
            self.model_dir.is_dir()
            and (self.model_dir / "model_index.json").is_file()
        )

    def load_model(self) -> None:
        """Load an existing local Diffusers model on explicit request."""

        if self.is_mock_mode():
            return

        if self.is_loaded():
            return

        if not self.is_model_installed():
            raise ModelNotInstalledError(
                "Local AI model weights not found. "
                f"Expected model_index.json in: {self.model_dir}"
            )

        check_memory_safety(self.min_ram_gb)

        try:
            import torch
            from diffusers import DiffusionPipeline

            pipeline = DiffusionPipeline.from_pretrained(
                str(self.model_dir),
                local_files_only=True,
                torch_dtype=(
                    torch.float16
                    if torch.cuda.is_available()
                    else torch.float32
                ),
            )

            if torch.cuda.is_available():
                pipeline = pipeline.to("cuda")

            self._pipeline = pipeline

        except ImportError as exc:
            raise ImageGenerationEngineError(
                "Real image generation requires PyTorch and Diffusers. "
                "Install compatible local dependencies before enabling local mode."
            ) from exc
        except Exception as exc:
            raise ImageGenerationEngineError(
                f"Unable to load the installed local image model: {exc}"
            ) from exc

    def unload_model(self) -> None:
        """Release the loaded model pipeline."""

        pipeline = self._pipeline
        self._pipeline = None

        if pipeline is not None:
            del pipeline

            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except ImportError:
                pass

    @staticmethod
    def _resolve_seed(prompt: str, seed: int | None) -> int:
        """Create a stable seed when one is not supplied."""

        if seed is not None:
            return int(seed) % (2 ** 32)

        digest = hashlib.sha256(
            prompt.encode("utf-8")
        ).digest()

        return int.from_bytes(digest[:4], "big")

    @staticmethod
    def _create_mock_image(
        prompt: str,
        width: int,
        height: int,
        seed: int,
    ) -> Image.Image:
        """Create a deterministic synthetic product-photo placeholder."""

        import random

        rng = random.Random(seed)

        hue = rng.randint(0, 359)

        # Deterministic neutral studio background.
        background_value = 232 + rng.randint(0, 18)

        image = Image.new(
            "RGB",
            (width, height),
            (background_value, background_value, background_value),
        )

        draw = ImageDraw.Draw(image)

        center_x = width // 2
        center_y = height // 2

        radius = max(16, min(width, height) // 5)

        # Simple synthetic product silhouette.
        product_color = (
            40 + (hue % 150),
            65 + ((hue * 2) % 140),
            90 + ((hue * 3) % 130),
        )

        draw.ellipse(
            (
                center_x - radius,
                center_y - radius,
                center_x + radius,
                center_y + radius,
            ),
            fill=product_color,
            outline=(45, 55, 65),
            width=max(1, width // 300),
        )

        # Soft studio-style ground shadow.
        shadow_width = int(radius * 2.4)

        draw.ellipse(
            (
                center_x - shadow_width // 2,
                center_y + radius + 8,
                center_x + shadow_width // 2,
                center_y + radius + max(12, radius // 3),
            ),
            fill=(190, 190, 190),
        )

        # Small deterministic decorative details.
        for _ in range(8):
            x = rng.randint(0, width - 1)
            y = rng.randint(0, height - 1)

            draw.point(
                (x, y),
                fill=(210, 210, 210),
            )

        return image

    @staticmethod
    def _generate_local_image(
        pipeline: Any,
        prompt: str,
        negative_prompt: str | None,
        width: int,
        height: int,
        seed: int,
    ) -> Image.Image:
        """Generate using an already-loaded local Diffusers pipeline."""

        try:
            import torch

            generator_device = (
                "cuda" if torch.cuda.is_available() else "cpu"
            )

            torch_generator = torch.Generator(
                device=generator_device
            ).manual_seed(seed)

            result = pipeline(
                prompt=prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                generator=torch_generator,
            )

            if not result.images:
                raise ImageGenerationEngineError(
                    "The local model returned no image."
                )

            return result.images[0].convert("RGB")

        except ImageGenerationEngineError:
            raise
        except Exception as exc:
            raise ImageGenerationEngineError(
                f"Local image generation failed: {exc}"
            ) from exc

    async def generate(
        self,
        prompt: str,
        store_domain: str,
        product_id: str | int,
        negative_prompt: str | None = None,
        width: int = 1024,
        height: int = 1024,
        seed: int | None = None,
        output_format: str = "WEBP",
        wait_for_lock: bool = True,
    ) -> GenerationResult:
        """Generate an image and save it to isolated local storage."""

        if not isinstance(prompt, str) or not prompt.strip():
            raise InvalidPromptError(
                "A non-empty image generation prompt is required."
            )

        prompt = prompt.strip()

        if not isinstance(width, int) or not isinstance(height, int):
            raise ValueError("Image dimensions must be integers.")

        if not (
            self.MIN_DIMENSION <= width <= self.MAX_DIMENSION
            and self.MIN_DIMENSION <= height <= self.MAX_DIMENSION
        ):
            raise ValueError(
                f"Image dimensions must be between "
                f"{self.MIN_DIMENSION} and {self.MAX_DIMENSION} pixels."
            )

        output_format = str(output_format).upper()

        if output_format not in self.MIME_TYPES:
            raise ValueError(
                f"Unsupported output format: {output_format}"
            )

        if seed is not None and not isinstance(seed, int):
            raise ValueError("Seed must be an integer or None.")

        if self.mode == "local":
            if not self.is_model_installed():
                raise ModelNotInstalledError(
                    "Local AI model weights not found. "
                    f"Expected model_index.json in: {self.model_dir}"
                )

        if wait_for_lock:
            await self._lock.acquire()
        else:
            if self._lock.locked():
                raise GenerationBusyError(
                    "Image generation is currently running."
                )

            await self._lock.acquire()

        started = time.perf_counter()

        try:
            resolved_seed = self._resolve_seed(prompt, seed)

            if self.is_mock_mode():
                image = await asyncio.to_thread(
                    self._create_mock_image,
                    prompt,
                    width,
                    height,
                    resolved_seed,
                )
            else:
                self.load_model()

                image = await asyncio.to_thread(
                    self._generate_local_image,
                    self._pipeline,
                    prompt,
                    negative_prompt,
                    width,
                    height,
                    resolved_seed,
                )

            try:
                image_bytes, metadata = await asyncio.to_thread(
                    ImageProcessor.convert_and_compress,
                    image,
                    output_format,
                )
            finally:
                image.close()

            format_name = metadata["format"]

            saved = await asyncio.to_thread(
                self.storage.save_image,
                store_domain,
                product_id,
                image_bytes,
                format_name,
            )

            elapsed_ms = max(
                1,
                int((time.perf_counter() - started) * 1000),
            )

            return GenerationResult(
                filename=saved["filename"],
                image_path=Path(saved["absolute_path"]),
                static_url=saved["url_path"],
                width=metadata["width"],
                height=metadata["height"],
                format=format_name,
                mime_type=self.MIME_TYPES[format_name],
                file_size_bytes=len(image_bytes),
                sha256=ImageProcessor.calculate_sha256(image_bytes),
                generation_time_ms=elapsed_ms,
                mock_mode=self.is_mock_mode(),
                seed=resolved_seed,
            )

        finally:
            self._lock.release()

