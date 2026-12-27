"""Routes behind the "Add" forms on the Sources page. Previews save nothing."""

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import get_args

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from atlas.config import AtlasConfig, Category, OnboardedConfig, load_onboarded
from atlas.onboarding import OnboardingError
from atlas.onboarding.catalog import Catalog
from atlas.onboarding.products import ProductDraft, Selection, preview_product, product_addition
from atlas.onboarding.repositories import FORMATS, SourceChoice, preview_repository, source_addition
from atlas.onboarding.writer import merge_onboarded, save_onboarded
from atlas.store import repository

PREVIEW_CACHE_SECONDS = 30 * 60
PREVIEW_CACHE_SIZE = 20

# Prepares a run while the index lock is held: returns the sources to index and how to undo the preparation.
Prepare = Callable[[], tuple[list[str], Callable[[], None]]]


class ProductRequest(ProductDraft):
    selections: list[Selection] = Field(default_factory=list, max_length=2000)

    @property
    def draft(self) -> ProductDraft:
        return ProductDraft(name=self.name, vendor=self.vendor, aliases=self.aliases)


class RepositoryRequest(BaseModel):
    url: str = Field(max_length=300)


def indexing_disabled() -> bool:
    return os.environ.get("ATLAS_DISABLE_INDEXING", "").strip() in ("1", "true", "yes")


class PreviewCache:
    """Checked repositories, so that saving does not have to clone again."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def put(self, preview: dict) -> None:
        with self._lock:
            self._entries.pop(preview["url"], None)
            self._entries[preview["url"]] = (time.monotonic(), preview)
            while len(self._entries) > PREVIEW_CACHE_SIZE:
                self._entries.pop(next(iter(self._entries)))

    def take(self, url: str) -> dict | None:
        with self._lock:
            saved_at, preview = self._entries.pop(url.strip().rstrip("/").removesuffix(".git"), (0.0, None))
        return preview if preview and time.monotonic() - saved_at < PREVIEW_CACHE_SECONDS else None


def register(
    app: FastAPI,
    config: AtlasConfig,
    db_path: Path,
    start_run: Callable[[Prepare], JSONResponse],
    error_body: Callable[..., JSONResponse],
) -> None:
    catalog = Catalog(config)
    previews = PreviewCache()

    @app.exception_handler(OnboardingError)
    async def on_onboarding_error(_request: object, error: OnboardingError) -> JSONResponse:
        return error_body(400, str(error))

    def require_enabled() -> None:
        if indexing_disabled():
            raise OnboardingError("Adding products and sources is turned off on this deployment.")

    def store():
        connection = repository.connect(db_path)
        repository.init_schema(connection)
        return connection

    def save_and_index(build: Callable[[], tuple[OnboardedConfig, list[str]]]) -> JSONResponse:
        def prepare() -> tuple[list[str], Callable[[], None]]:
            addition, to_index = build()
            if config.config_dir is None:
                raise OnboardingError("This server has no configuration directory to save to.")
            return to_index, save_onboarded(
                config, merge_onboarded(load_onboarded(config.config_dir), addition)
            )

        return start_run(prepare)

    @app.get("/api/onboarding")
    def onboarding() -> dict:
        return {
            "enabled": not indexing_disabled() and config.config_dir is not None,
            "formats": [{"parser": item.parser, "label": item.label} for item in FORMATS],
            "categories": list(get_args(Category)),
            "products": [
                {"name": product.name, "vendor": product.vendor, "aliases": product.aliases}
                for product in config.products
            ],
        }

    @app.post("/api/products/preview")
    def product_preview(draft: ProductDraft) -> dict:
        require_enabled()
        connection = store()
        try:
            return preview_product(config, connection, catalog, draft)
        finally:
            connection.close()

    @app.post("/api/products", status_code=202)
    def add_product(request: ProductRequest) -> JSONResponse:
        require_enabled()

        def build() -> tuple[OnboardedConfig, list[str]]:
            connection = store()
            try:
                return product_addition(config, connection, catalog, request.draft, request.selections)
            finally:
                connection.close()

        return save_and_index(build)

    @app.post("/api/sources/preview")
    def source_preview(request: RepositoryRequest) -> dict:
        require_enabled()
        preview = preview_repository(config, catalog, request.url)
        previews.put(preview)
        return preview

    @app.post("/api/sources", status_code=202)
    def add_source(choice: SourceChoice) -> JSONResponse:
        require_enabled()

        def build() -> tuple[OnboardedConfig, list[str]]:
            preview = previews.take(choice.url) or preview_repository(config, catalog, choice.url)
            return source_addition(config, preview, choice)

        return save_and_index(build)
