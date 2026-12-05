"""
Focused tests for Phase 1: Local AI Image Generation Foundation.

Verifies:
- Safe image loading and validation.
- Rejection of invalid, corrupt, or truncated images.
- Aspect-ratio preservation during resizing (no distortion).
- Thumbnail generation.
- Conversion to WebP and JPEG with color mode normalization.
- Step-wise compression within size constraints.
- SHA-256 content hashing.
- Store-isolated local filesystem paths.
- Rejection of path traversal and invalid store domains / product IDs.
- Duplicate filename collision prevention.
- Missing-file handling.

Uses small synthetic test images generated in-memory via Pillow.
Zero model weights, zero Shopify calls, zero MongoDB modifications.
"""

import hashlib
import io
from pathlib import Path

import pytest
from PIL import Image

from app.services.image_generation.config import config
from app.services.image_generation.processor import (
    ImageProcessingError,
    ImageProcessor,
    ImageValidationError,
)
from app.services.image_generation.storage import (
    ImageStorage,
    ImageStorageError,
    StorageSecurityError,
)


def create_synthetic_image(
    width: int = 500,
    height: int = 300,
    color: tuple[int, int, int] = (100, 150, 200),
    fmt: str = "PNG",
) -> bytes:
    """Helper to create a small in-memory test image."""
    img = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def create_rgba_synthetic_image(
    width: int = 400,
    height: int = 400,
    fmt: str = "PNG",
) -> bytes:
    """Helper to create an RGBA image with transparency."""
    img = Image.new("RGBA", (width, height), color=(255, 0, 0, 128))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


# -------------------------------------------------------------
# 1. Image Validation Tests
# -------------------------------------------------------------

def test_open_and_validate_valid_image():
    raw_bytes = create_synthetic_image(400, 300, fmt="PNG")
    img = ImageProcessor.open_and_validate(raw_bytes)
    assert img.size == (400, 300)
    assert img.mode in ("RGB", "RGBA")
    img.close()


def test_open_and_validate_rejects_empty_bytes():
    with pytest.raises(ImageValidationError, match="empty"):
        ImageProcessor.open_and_validate(b"")


def test_open_and_validate_rejects_corrupted_bytes():
    corrupted = b"NOT_AN_IMAGE_HEADER_DATA_123456789"
    with pytest.raises(ImageValidationError, match="Invalid or corrupted"):
        ImageProcessor.open_and_validate(corrupted)


def test_open_and_validate_rejects_sub_minimum_dimensions():
    # Min dimension is 64x64
    tiny_bytes = create_synthetic_image(32, 32, fmt="PNG")
    with pytest.raises(ImageValidationError, match="smaller than minimum allowed"):
        ImageProcessor.open_and_validate(tiny_bytes)


def test_open_and_validate_rejects_excessive_dimensions():
    # Max dimension is 4472
    with pytest.raises(ImageValidationError, match="exceed maximum allowed"):
        # Create image with dummy header stating 5000x5000
        big_img = Image.new("RGB", (5000, 100), color=(0, 0, 0))
        buf = io.BytesIO()
        big_img.save(buf, format="PNG")
        ImageProcessor.open_and_validate(buf.getvalue())


# -------------------------------------------------------------
# 2. Aspect-Ratio Preservation & Thumbnail Tests
# -------------------------------------------------------------

def test_resize_preserving_aspect_ratio_landscape():
    # 800 x 400 (aspect ratio 2.0)
    img = Image.new("RGB", (800, 400), color=(50, 50, 50))
    resized = ImageProcessor.resize_preserving_aspect_ratio(img, max_dimensions=(400, 400))
    
    # Must fit within (400, 400) while keeping 2.0 ratio: (400, 200)
    assert resized.size == (400, 200)
    assert round(resized.width / resized.height, 2) == 2.0
    img.close()
    resized.close()


def test_resize_preserving_aspect_ratio_portrait():
    # 300 x 600 (aspect ratio 0.5)
    img = Image.new("RGB", (300, 600), color=(50, 50, 50))
    resized = ImageProcessor.resize_preserving_aspect_ratio(img, max_dimensions=(400, 400))
    
    # Must fit within (400, 400) while keeping 0.5 ratio: (200, 400)
    assert resized.size == (200, 400)
    assert round(resized.width / resized.height, 2) == 0.5
    img.close()
    resized.close()


def test_resize_no_upscaling_when_already_smaller():
    img = Image.new("RGB", (200, 150), color=(50, 50, 50))
    resized = ImageProcessor.resize_preserving_aspect_ratio(img, max_dimensions=(1024, 1024))
    # Dimensions remain 200 x 150
    assert resized.size == (200, 150)
    img.close()
    resized.close()


def test_generate_thumbnail():
    img = Image.new("RGB", (1000, 800), color=(20, 20, 20))
    thumb = ImageProcessor.generate_thumbnail(img, thumbnail_dimensions=(256, 256))
    
    # 1000 x 800 scaled to fit 256 x 256 -> ratio 1.25 -> (256, 205)
    assert thumb.width <= 256
    assert thumb.height <= 256
    assert thumb.size == (256, 205)
    img.close()
    thumb.close()


# -------------------------------------------------------------
# 3. Format Conversion & Compression Tests
# -------------------------------------------------------------

def test_convert_and_compress_to_webp():
    img = Image.new("RGB", (300, 300), color=(200, 100, 50))
    webp_bytes, meta = ImageProcessor.convert_and_compress(img, target_format="WEBP", quality=80)
    
    assert len(webp_bytes) > 0
    assert meta["format"] == "WEBP"
    assert meta["width"] == 300
    assert meta["height"] == 300
    assert "sha256" in meta
    assert len(meta["sha256"]) == 64
    
    # Verify the produced bytes are valid WebP
    with Image.open(io.BytesIO(webp_bytes)) as probe:
        assert probe.format == "WEBP"
    img.close()


def test_convert_and_compress_rgba_to_jpeg_composites_cleanly():
    # RGBA image converted to JPEG should composite onto white background without error
    rgba_bytes = create_rgba_synthetic_image(200, 200)
    img = ImageProcessor.open_and_validate(rgba_bytes)
    
    jpeg_bytes, meta = ImageProcessor.convert_and_compress(img, target_format="JPEG", quality=85)
    assert meta["format"] == "JPEG"
    assert meta["mode"] == "RGB"
    
    with Image.open(io.BytesIO(jpeg_bytes)) as probe:
        assert probe.format == "JPEG"
        assert probe.mode == "RGB"
    img.close()


def test_compression_respects_max_file_size():
    img = Image.new("RGB", (400, 400), color=(150, 150, 150))
    # Set an artificially small max_file_size_bytes to test step-wise compression
    compressed_bytes, meta = ImageProcessor.convert_and_compress(
        img,
        target_format="JPEG",
        max_file_size_bytes=10000,
    )
    assert len(compressed_bytes) <= 10000
    img.close()


def test_calculate_sha256():
    data = b"Shopify Commerce Readiness Agent Image Data"
    expected = hashlib.sha256(data).hexdigest()
    hash1 = ImageProcessor.calculate_sha256(data)
    hash2 = ImageProcessor.calculate_sha256(data)
    assert hash1 == hash2
    assert len(hash1) == 64
    assert hash1 == expected


# -------------------------------------------------------------
# 4. Storage & Tenant Isolation Tests
# -------------------------------------------------------------

def test_storage_save_and_retrieve_file(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    store = "test-nursery.myshopify.com"
    product_id = "gid://shopify/Product/987654321"
    
    sample_bytes = create_synthetic_image(200, 200, fmt="PNG")
    
    result = storage.save_image(
        store_domain=store,
        product_id=product_id,
        image_bytes=sample_bytes,
        format_name="WEBP",
    )
    
    assert result["store"] == "test-nursery.myshopify.com"
    assert result["product_id"] == "987654321"
    assert result["url_path"].startswith("/static/generated_images/test-nursery.myshopify.com/987654321/")
    assert result["url_path"].endswith(".webp")
    assert Path(result["absolute_path"]).is_file()
    
    # Retrieve path
    retrieved_path = storage.get_image_file_path(store, "987654321", result["filename"])
    assert retrieved_path.is_file()
    assert str(retrieved_path) == result["absolute_path"]


def test_storage_prevents_duplicate_filename_overwrite(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    store = "plants.myshopify.com"
    pid = "12345"
    sample_bytes = create_synthetic_image(150, 150)
    
    # Save with identical custom filename twice
    res1 = storage.save_image(store, pid, sample_bytes, custom_filename="custom_test.webp")
    res2 = storage.save_image(store, pid, sample_bytes, custom_filename="custom_test.webp")
    
    assert res1["filename"] == "custom_test.webp"
    # Second save should automatically rename to avoid overwrite
    assert res2["filename"] != "custom_test.webp"
    assert "custom_test_1.webp" in res2["filename"]
    assert Path(res1["absolute_path"]).exists()
    assert Path(res2["absolute_path"]).exists()


def test_storage_rejects_path_traversal_in_store_domain(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    with pytest.raises(StorageSecurityError):
        storage.get_product_directory("../../etc", "12345")


def test_storage_rejects_path_traversal_in_product_id(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    with pytest.raises(StorageSecurityError, match="Path traversal"):
        storage.get_product_directory("store.myshopify.com", "../../../system32")


def test_storage_rejects_path_traversal_in_filename(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    with pytest.raises(StorageSecurityError, match="Path traversal"):
        storage.get_image_file_path("store.myshopify.com", "12345", "../../secret.txt")


def test_storage_missing_file_raises_not_found(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    with pytest.raises(FileNotFoundError, match="not found"):
        storage.get_image_file_path("store.myshopify.com", "12345", "nonexistent_file.webp")


def test_storage_verify_file_ownership(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    store_a = "store-a.myshopify.com"
    store_b = "store-b.myshopify.com"
    
    url_a = "/static/generated_images/store-a.myshopify.com/101/img1.webp"
    assert storage.verify_file_ownership(store_a, url_a) is True
    assert storage.verify_file_ownership(store_b, url_a) is False


def test_storage_list_product_images(tmp_path):
    storage = ImageStorage(root_dir=tmp_path)
    store = "store-demo.myshopify.com"
    pid = "555"
    
    img_data = create_synthetic_image(100, 100)
    storage.save_image(store, pid, img_data, custom_filename="img_alpha.webp")
    storage.save_image(store, pid, img_data, custom_filename="img_beta.webp")
    
    images = storage.list_product_images(store, pid)
    assert len(images) == 2
    filenames = [img["filename"] for img in images]
    assert "img_alpha.webp" in filenames
    assert "img_beta.webp" in filenames
