"""Configuration for Shopify staged image uploads."""


class ImageGenerationConfig:
    """Limits and supported formats for staged Shopify image uploads."""

    MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024

    SUPPORTED_IMAGE_FORMATS = {
        ".webp": "image/webp",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
    }


config = ImageGenerationConfig()
