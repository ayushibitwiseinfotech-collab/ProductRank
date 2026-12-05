"""Safe image processing utilities for generated product photography."""

from __future__ import annotations

import hashlib
import io
import warnings
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError


class ImageProcessingError(Exception):
    """Base exception for image processing failures."""


class ImageValidationError(ImageProcessingError):
    """Raised when image input is invalid or unsafe."""


class ImageProcessor:
    """Validate, resize, convert and compress image data."""

    MIN_DIMENSION = 64
    MAX_DIMENSION = 4472

    @staticmethod
    def open_and_validate(image_bytes: bytes) -> Image.Image:
        """Open validated image bytes and return an independent image."""

        if not image_bytes:
            raise ImageValidationError("Image data is empty.")

        if not isinstance(image_bytes, bytes):
            raise ImageValidationError("Image data must be bytes.")

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)

                with Image.open(io.BytesIO(image_bytes)) as source:
                    width, height = source.size

                    if width < ImageProcessor.MIN_DIMENSION or height < ImageProcessor.MIN_DIMENSION:
                        raise ImageValidationError(
                            "Image dimensions are smaller than minimum allowed "
                            f"({ImageProcessor.MIN_DIMENSION}x{ImageProcessor.MIN_DIMENSION})."
                        )

                    if width > ImageProcessor.MAX_DIMENSION or height > ImageProcessor.MAX_DIMENSION:
                        raise ImageValidationError(
                            "Image dimensions exceed maximum allowed "
                            f"({ImageProcessor.MAX_DIMENSION}x{ImageProcessor.MAX_DIMENSION})."
                        )

                    source.load()
                    image = ImageOps.exif_transpose(source)

                    if "A" in image.getbands():
                        result = image.convert("RGBA")
                    else:
                        result = image.convert("RGB")

                    return result.copy()

        except ImageValidationError:
            raise
        except (
            UnidentifiedImageError,
            OSError,
            ValueError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ) as exc:
            raise ImageValidationError(
                f"Invalid or corrupted image: {exc}"
            ) from exc

    @staticmethod
    def resize_preserving_aspect_ratio(
        image: Image.Image,
        max_dimensions: tuple[int, int] = (1024, 1024),
    ) -> Image.Image:
        """Resize to fit within dimensions without distortion or upscaling."""

        if not isinstance(image, Image.Image):
            raise ImageProcessingError("A valid Pillow image is required.")

        max_width, max_height = max_dimensions

        if max_width <= 0 or max_height <= 0:
            raise ValueError("Maximum dimensions must be positive.")

        result = image.copy()
        result.thumbnail(
            (max_width, max_height),
            Image.Resampling.LANCZOS,
        )
        return result

    @staticmethod
    def generate_thumbnail(
        image: Image.Image,
        thumbnail_dimensions: tuple[int, int] = (256, 256),
    ) -> Image.Image:
        """Generate a thumbnail without changing the original image."""

        return ImageProcessor.resize_preserving_aspect_ratio(
            image,
            thumbnail_dimensions,
        )

    @staticmethod
    def calculate_sha256(data: bytes) -> str:
        """Return the SHA-256 hexadecimal digest of image bytes."""

        return hashlib.sha256(data).hexdigest()

    @staticmethod
    def convert_and_compress(
        image: Image.Image,
        target_format: str = "WEBP",
        quality: int = 85,
        max_file_size_bytes: int | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        """Convert an image and progressively compress it to a size limit."""

        if not isinstance(image, Image.Image):
            raise ImageProcessingError("A valid Pillow image is required.")

        target_format = target_format.upper()

        if target_format not in {"JPEG", "JPG", "WEBP", "PNG"}:
            raise ValueError(f"Unsupported image format: {target_format}")

        if not 1 <= quality <= 100:
            raise ValueError("Quality must be between 1 and 100.")

        if max_file_size_bytes is not None and max_file_size_bytes <= 0:
            raise ValueError("Maximum file size must be positive.")

        output_format = "JPEG" if target_format == "JPG" else target_format
        working = image.copy()

        if output_format == "JPEG":
            if working.mode not in {"RGB", "L"}:
                background = Image.new("RGB", working.size, "white")

                if "A" in working.getbands():
                    alpha = working.getchannel("A")
                    background.paste(working.convert("RGB"), mask=alpha)
                else:
                    background.paste(working.convert("RGB"))

                working = background

        elif output_format == "WEBP":
            if working.mode not in {"RGB", "RGBA"}:
                working = working.convert("RGBA" if "A" in working.getbands() else "RGB")

        elif output_format == "PNG":
            if working.mode not in {"RGB", "RGBA", "L", "LA", "P"}:
                working = working.convert("RGBA" if "A" in working.getbands() else "RGB")

        current_quality = quality
        result = b""

        try:
            while True:
                buffer = io.BytesIO()

                save_options: dict[str, Any] = {}

                if output_format in {"JPEG", "WEBP"}:
                    save_options["quality"] = current_quality

                if output_format == "JPEG":
                    save_options.update(optimize=True, progressive=True)
                elif output_format == "WEBP":
                    save_options.update(method=6)
                elif output_format == "PNG":
                    save_options.update(optimize=True, compress_level=9)

                working.save(buffer, format=output_format, **save_options)
                result = buffer.getvalue()

                if (
                    max_file_size_bytes is None
                    or len(result) <= max_file_size_bytes
                ):
                    break

                if output_format in {"JPEG", "WEBP"} and current_quality > 20:
                    current_quality = max(20, current_quality - 10)
                    continue

                new_width = max(1, int(working.width * 0.85))
                new_height = max(1, int(working.height * 0.85))

                if (new_width, new_height) == working.size:
                    raise ImageProcessingError(
                        "Unable to compress image within the requested file size."
                    )

                resized = working.resize(
                    (new_width, new_height),
                    Image.Resampling.LANCZOS,
                )
                working.close()
                working = resized

            metadata = {
                "format": output_format,
                "width": working.width,
                "height": working.height,
                "mode": working.mode,
                "size_bytes": len(result),
                "sha256": ImageProcessor.calculate_sha256(result),
            }

            return result, metadata

        except ImageProcessingError:
            raise
        except (OSError, ValueError) as exc:
            raise ImageProcessingError(
                f"Image conversion or compression failed: {exc}"
            ) from exc
        finally:
            working.close()
