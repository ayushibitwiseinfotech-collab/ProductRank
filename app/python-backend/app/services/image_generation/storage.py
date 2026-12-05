"""Secure local filesystem storage for generated product images.

This service is separate from the application's existing GridFS storage.
It does not access MongoDB, Shopify, or GridFS.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any


class ImageStorageError(Exception):
    """Base exception for image storage failures."""


class StorageSecurityError(ImageStorageError):
    """Raised when a storage path or identifier is unsafe."""


class ImageStorage:
    """Store and retrieve generated images in store-isolated directories."""

    URL_PREFIX = "/static/generated_images"

    FORMAT_EXTENSIONS = {
        "WEBP": ".webp",
        "JPG": ".jpg",
        "JPEG": ".jpg",
        "PNG": ".png",
    }

    def __init__(self, root_dir: str | Path | None = None):
        self.root_dir = Path(root_dir or "generated_images").expanduser().resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_store_domain(store_domain: str) -> str:
        """Validate and normalize a store hostname."""

        if not isinstance(store_domain, str):
            raise StorageSecurityError("Invalid store domain.")

        domain = store_domain.strip().lower()

        if (
            not domain
            or "/" in domain
            or "\\" in domain
            or ".." in domain
            or "://" in domain
            or domain.startswith(".")
            or domain.endswith(".")
        ):
            raise StorageSecurityError("Invalid store domain or path traversal.")

        labels = domain.split(".")

        if len(labels) < 2 or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in labels
        ):
            raise StorageSecurityError("Invalid store domain.")

        return domain

    @staticmethod
    def _normalize_product_id(product_id: str | int) -> str:
        """Normalize a numeric ID or Shopify Product GID."""

        value = str(product_id).strip()

        gid_match = re.fullmatch(
            r"gid://shopify/Product/([0-9]+)",
            value,
            flags=re.IGNORECASE,
        )

        if gid_match:
            value = gid_match.group(1)

        if not re.fullmatch(r"[0-9]+", value):
            if ".." in value or "/" in value or "\\" in value:
                raise StorageSecurityError("Path traversal detected in product ID.")
            raise StorageSecurityError("Invalid product ID.")

        return value

    @staticmethod
    def _validate_filename(filename: str) -> str:
        """Reject paths and unsafe filenames."""

        if not isinstance(filename, str):
            raise StorageSecurityError("Invalid image filename.")

        filename = filename.strip()

        if (
            not filename
            or filename in {".", ".."}
            or ".." in filename
            or "/" in filename
            or "\\" in filename
            or Path(filename).is_absolute()
            or not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9]+)?", filename)
        ):
            raise StorageSecurityError("Path traversal or invalid filename detected.")

        return filename

    def _safe_product_directory(
        self,
        store_domain: str,
        product_id: str | int,
    ) -> tuple[str, str, Path]:
        """Build a directory and verify it remains inside the storage root."""

        store = self._validate_store_domain(store_domain)
        product = self._normalize_product_id(product_id)

        directory = (self.root_dir / store / product).resolve()

        if not directory.is_relative_to(self.root_dir):
            raise StorageSecurityError("Path traversal detected.")

        return store, product, directory

    def get_product_directory(
        self,
        store_domain: str,
        product_id: str | int,
    ) -> Path:
        """Return the safe directory for a store and product."""

        _, _, directory = self._safe_product_directory(
            store_domain,
            product_id,
        )
        return directory

    def save_image(
        self,
        store_domain: str,
        product_id: str | int,
        image_bytes: bytes,
        format_name: str = "WEBP",
        custom_filename: str | None = None,
    ) -> dict[str, Any]:
        """Save an image without overwriting an existing file."""

        if not isinstance(image_bytes, bytes) or not image_bytes:
            raise ImageStorageError("Image data must be non-empty bytes.")

        format_key = str(format_name).upper()

        if format_key not in self.FORMAT_EXTENSIONS:
            raise ImageStorageError(f"Unsupported image format: {format_name}")

        extension = self.FORMAT_EXTENSIONS[format_key]

        store, product, directory = self._safe_product_directory(
            store_domain,
            product_id,
        )

        directory.mkdir(parents=True, exist_ok=True)

        if custom_filename:
            base_name = self._validate_filename(custom_filename)
            supplied_extension = Path(base_name).suffix.lower()

            if supplied_extension:
                base_name = Path(base_name).stem
        else:
            base_name = "generated_image"

        if not re.fullmatch(r"[A-Za-z0-9_-]+", base_name):
            raise StorageSecurityError("Invalid image filename.")

        candidate = f"{base_name}{extension}"
        counter = 0

        while True:
            if counter:
                candidate = f"{base_name}_{counter}{extension}"

            candidate = self._validate_filename(candidate)
            file_path = (directory / candidate).resolve()

            if not file_path.is_relative_to(directory.resolve()):
                raise StorageSecurityError("Path traversal detected.")

            try:
                with file_path.open("xb") as image_file:
                    image_file.write(image_bytes)
                break
            except FileExistsError:
                counter += 1

        url_path = (
            f"{self.URL_PREFIX}/{store}/{product}/{candidate}"
        )

        return {
            "store": store,
            "product_id": product,
            "url_path": url_path,
            "absolute_path": str(file_path),
            "filename": candidate,
        }

    def get_image_file_path(
        self,
        store_domain: str,
        product_id: str | int,
        filename: str,
    ) -> Path:
        """Return an existing image path after validating ownership and path."""

        safe_filename = self._validate_filename(filename)

        _, _, directory = self._safe_product_directory(
            store_domain,
            product_id,
        )

        file_path = (directory / safe_filename).resolve()

        if not file_path.is_relative_to(directory.resolve()):
            raise StorageSecurityError("Path traversal detected.")

        if not file_path.is_file():
            raise FileNotFoundError(
                f"Image file not found: {safe_filename}"
            )

        return file_path

    def verify_file_ownership(
        self,
        store_domain: str,
        url_path: str,
    ) -> bool:
        """Check whether a generated-image URL belongs to the given store."""

        expected_store = self._validate_store_domain(store_domain)

        if not isinstance(url_path, str):
            return False

        try:
            parsed = PurePosixPath(url_path)

            if parsed.is_absolute() is False:
                return False

            parts = parsed.parts

            if len(parts) != 6:
                return False

            if parts[1] != "static" or parts[2] != "generated_images":
                return False

            url_store = self._validate_store_domain(parts[3])
            self._normalize_product_id(parts[4])
            self._validate_filename(parts[5])

            return url_store == expected_store

        except (StorageSecurityError, TypeError, ValueError):
            return False

    def list_product_images(
        self,
        store_domain: str,
        product_id: str | int,
    ) -> list[dict[str, Any]]:
        """List image files belonging to one product."""

        _, _, directory = self._safe_product_directory(
            store_domain,
            product_id,
        )

        if not directory.is_dir():
            return []

        allowed_extensions = set(self.FORMAT_EXTENSIONS.values())
        results: list[dict[str, Any]] = []

        for file_path in sorted(directory.iterdir()):
            if not file_path.is_file():
                continue

            if file_path.suffix.lower() not in allowed_extensions:
                continue

            resolved = file_path.resolve()

            if not resolved.is_relative_to(directory.resolve()):
                continue

            results.append({
                "filename": file_path.name,
                "absolute_path": str(resolved),
                "size_bytes": resolved.stat().st_size,
            })

        return results
