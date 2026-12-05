
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.agent.catalog_service import (
    _normalize_product_name,
    _product_title_query_from_message,
    match_products_by_name,
    search_products_by_name,
)


PRODUCTS = [
    {
        "id": "gid://shopify/Product/100001",
        "title": "Hanging Pot",
        "status": "ACTIVE",
    },
    {
        "id": "gid://shopify/Product/100002",
        "title": "Hibiscus Plant",
        "status": "ACTIVE",
    },
    {
        "id": "gid://shopify/Product/100003",
        "title": "Silver Pots",
        "status": "DRAFT",
    },
    {
        "id": "gid://shopify/Product/100004",
        "title": "Patio Pink Rose Plant",
        "status": "ACTIVE",
    },
]


def make_client(products=None):
    client = SimpleNamespace(shop_domain="greenroot.myshopify.com")
    client.search_products_by_title = AsyncMock(
        side_effect=lambda query: [
            product
            for product in (products or PRODUCTS)
            if query.casefold() in product["title"].casefold()
        ]
    )
    client.get_product_by_id = AsyncMock(
        side_effect=lambda product_id: next(
            (
                product for product in (products or PRODUCTS)
                if product["id"].endswith(str(product_id))
            ),
            None,
        )
    )
    return client


# --------------------------------------------------
# 1. PRODUCT NAME NORMALIZATION
# --------------------------------------------------

def test_normalize_product_name():
    assert _normalize_product_name("Hanging Pot") == "hanging pot"


def test_normalize_product_name_case_insensitive():
    assert _normalize_product_name("HANGING POT") == "hanging pot"


def test_normalize_product_name_extra_spaces():
    assert _normalize_product_name("  Silver   Pots  ") == "silver pots"


def test_normalize_product_name_special_characters():
    assert _normalize_product_name("Pink-Rose Plant!") == "pink rose plant"


# --------------------------------------------------
# 2. PRODUCT TITLE EXTRACTION
# --------------------------------------------------

def test_extract_product_named_title():
    result = _product_title_query_from_message(
        "Find product named Hanging Pot"
    )
    assert result == "hanging pot"


def test_extract_quoted_product_title():
    result = _product_title_query_from_message(
        'Find product called "Silver Pots"'
    )
    assert result == "silver pots"


def test_extract_product_title_from_normal_message():
    result = _product_title_query_from_message(
        "Please find Hanging Pot"
    )
    assert result == "hanging pot"


def test_empty_message_returns_empty_query():
    assert _product_title_query_from_message("") == ""


# --------------------------------------------------
# 3. EXACT PRODUCT MATCHING
# --------------------------------------------------

def test_exact_product_title_match():
    result = match_products_by_name(PRODUCTS, ["Hanging Pot"])

    assert len(result) == 1
    assert result[0]["product_id"] == "gid://shopify/Product/100001"
    assert result[0]["product_title"] == "Hanging Pot"


def test_exact_match_is_case_insensitive():
    result = match_products_by_name(PRODUCTS, ["HANGING POT"])

    assert result[0]["product_title"] == "Hanging Pot"


def test_exact_match_returns_numeric_product_id():
    result = match_products_by_name(PRODUCTS, ["Silver Pots"])

    assert result[0]["numeric_product_id"] == "100003"


# --------------------------------------------------
# 4. PARTIAL PRODUCT MATCHING
# --------------------------------------------------

def test_partial_product_title_match():
    result = match_products_by_name(
        PRODUCTS,
        ["Patio Pink Rose"],
    )

    assert result[0]["product_title"] == "Patio Pink Rose Plant"


def test_partial_match_case_insensitive():
    result = match_products_by_name(
        PRODUCTS,
        ["hibiscus"],
    )

    assert result[0]["product_title"] == "Hibiscus Plant"


# --------------------------------------------------
# 5. MISSING PRODUCT
# --------------------------------------------------

def test_missing_product_returns_not_found():
    result = match_products_by_name(
        PRODUCTS,
        ["Unknown Product"],
    )

    assert result[0]["not_found"] is True
    assert result[0]["lookup_status"] == "zero_matches"


def test_empty_product_catalog_returns_not_found():
    result = match_products_by_name(
        [],
        ["Hanging Pot"],
    )

    assert result[0]["not_found"] is True


# --------------------------------------------------
# 6. DUPLICATE PRODUCT TITLES
# --------------------------------------------------

def test_duplicate_titles_return_ambiguous_result():
    duplicate_products = [
        {
            "id": "gid://shopify/Product/200001",
            "title": "Hanging Pot",
        },
        {
            "id": "gid://shopify/Product/200002",
            "title": "Hanging Pot",
        },
    ]

    result = match_products_by_name(
        duplicate_products,
        ["Hanging Pot"],
    )

    assert result[0]["ambiguous"] is True
    assert len(result[0]["matches"]) == 2


def test_duplicate_results_include_product_ids():
    duplicate_products = [
        {
            "id": "gid://shopify/Product/200001",
            "title": "Silver Pots",
        },
        {
            "id": "gid://shopify/Product/200002",
            "title": "Silver Pots",
        },
    ]

    result = match_products_by_name(
        duplicate_products,
        ["Silver Pots"],
    )

    ids = {
        item["product_id"]
        for item in result[0]["matches"]
    }

    assert ids == {
        "gid://shopify/Product/200001",
        "gid://shopify/Product/200002",
    }


# --------------------------------------------------
# 7. INVALID PRODUCT DATA
# --------------------------------------------------

def test_product_without_id_is_ignored():
    products = [
        {"title": "Hanging Pot"},
    ]

    result = match_products_by_name(
        products,
        ["Hanging Pot"],
    )

    assert result[0]["not_found"] is True


def test_product_without_title_is_ignored():
    products = [
        {"id": "gid://shopify/Product/300001"},
    ]

    result = match_products_by_name(
        products,
        ["Hanging Pot"],
    )

    assert result[0]["not_found"] is True


# --------------------------------------------------
# 8. PRODUCT ID LOOKUP
# --------------------------------------------------

@pytest.mark.asyncio
async def test_lookup_product_by_numeric_id():
    client = make_client()

    result = await search_products_by_name(
        [],
        client,
        None,
        message="100001",
    )

    assert result[0]["numeric_product_id"] == "100001"
    assert result[0]["product_title"] == "Hanging Pot"
    client.get_product_by_id.assert_awaited_once_with("100001")


@pytest.mark.asyncio
async def test_lookup_product_by_product_id_message():
    client = make_client()

    result = await search_products_by_name(
        [],
        client,
        None,
        message="product ID 100002",
    )

    assert result[0]["product_title"] == "Hibiscus Plant"


@pytest.mark.asyncio
async def test_missing_product_id_returns_not_found():
    client = make_client()

    result = await search_products_by_name(
        [],
        client,
        None,
        message="999999",
    )

    assert result[0]["not_found"] is True


# --------------------------------------------------
# 9. LIVE PRODUCT TITLE SEARCH (MOCKED)
# --------------------------------------------------

@pytest.mark.asyncio
async def test_search_hanging_pot():
    client = make_client()

    result = await search_products_by_name(
        ["Hanging Pot"],
        client,
        None,
    )

    assert result[0]["product_title"] == "Hanging Pot"


@pytest.mark.asyncio
async def test_search_hibiscus_plant():
    client = make_client()

    result = await search_products_by_name(
        ["Hibiscus Plant"],
        client,
        None,
    )

    assert result[0]["product_title"] == "Hibiscus Plant"


@pytest.mark.asyncio
async def test_search_silver_pots():
    client = make_client()

    result = await search_products_by_name(
        ["Silver Pots"],
        client,
        None,
    )

    assert result[0]["product_title"] == "Silver Pots"


@pytest.mark.asyncio
async def test_search_patio_pink_rose_plant():
    client = make_client()

    result = await search_products_by_name(
        ["Patio Pink Rose Plant"],
        client,
        None,
    )

    assert result[0]["product_title"] == "Patio Pink Rose Plant"


@pytest.mark.asyncio
async def test_search_is_case_insensitive():
    client = make_client()

    result = await search_products_by_name(
        ["HANGING POT"],
        client,
        None,
    )

    assert result[0]["product_title"] == "Hanging Pot"


@pytest.mark.asyncio
async def test_search_uses_message_product_name():
    client = make_client()

    result = await search_products_by_name(
        [],
        client,
        None,
        message="Find product named Hanging Pot",
    )

    assert result[0]["product_title"] == "Hanging Pot"


@pytest.mark.asyncio
async def test_no_title_query_returns_query_unavailable():
    client = make_client()

    result = await search_products_by_name(
        [],
        client,
        None,
    )

    assert result[0]["lookup_status"] == "query_unavailable"


@pytest.mark.asyncio
async def test_repeated_queries_are_searched_once():
    client = make_client()

    await search_products_by_name(
        ["Hanging Pot", "hanging pot"],
        client,
        None,
    )

    assert client.search_products_by_title.await_count == 1


@pytest.mark.asyncio
async def test_product_search_does_not_modify_products():
    client = make_client()

    await search_products_by_name(
        ["Hanging Pot"],
        client,
        None,
    )

    assert not hasattr(client, "update_product_fields")
    assert not hasattr(client, "update_product_description")
#python -m pytest tests/test_04_catalog_product_resolution.py -v