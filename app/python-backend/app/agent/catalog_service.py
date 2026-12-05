"""Application services for catalog audit and product recommendations."""

from datetime import datetime, timezone
import logging
import re
import unicodedata

import httpx

from app.agent.auditor import audit_products, audit_product
from app.agent.recommender import generate_product_suggestions
from app.shopify.client import (
    ShopifyProductScanError,
    ShopifyProductSearchError,
    classify_shopify_search_error,
)


logger = logging.getLogger(__name__)


_PRODUCT_QUERY_WORDS = {
    "a", "an", "and", "are", "about", "admin", "all", "can", "change",
    "changed", "changes", "check", "compare", "description", "descriptions",
    "details", "did", "do", "find", "for", "from", "give", "good", "has",
    "have", "how", "i", "image", "images", "in", "inspect", "is", "it",
    "me", "missing", "my", "of", "on", "only", "please", "product", "products",
    "proposal", "proposals", "readiness", "search", "seo", "show", "status",
    "suggest", "suggestion", "suggestions", "tell", "the", "this", "to",
    "update", "updated", "what", "where", "with", "you", "could", "does",
    "should", "would", "right", "correct", "ready", "wrong",
    "thanks", "thank", "hello", "hey", "hi", "there", "yes", "no", "ok",
    "okay", "sure", "want", "looking", "look", "need", "see", "view", "get",
    "buy", "love", "like", "think", "know",
    "first", "second", "third", "fourth", "fifth", "next", "previous",
    "remaining", "selected", "last",
    "called", "named", "titled", "shopify", "exact", "id", "type",
    "detail", "its", "their", "anything", "actual", "tag",
    "without","numeric", "issue", "issues", "isuue", "isuues","improve", "improvement", 
    "improvements","improving", "problem", "problems",
"quality", "better", "enhance", "enhancement",
    "prepare", "preparing", "using", "use", "used", "make", "draft", "create", "generate", "generating",
    "generated", "generation",
    "prompt", "prompts", "prompting",
    "photo", "photos", "photograph", "photographs", "photography", "picture", "pictures", "shot", "shots",
    "reference", "references", "referencing",
    "review", "reviews", "reviewing", "reviewed",
    "not", "don't", "dont", "never",
    "upload", "uploads", "uploading", "uploaded",
    "as", "by", "candidate", "candidates", "existing",
}


def _normalize_product_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    normalized = "".join(
        character for character in normalized
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", " ", normalized.casefold()).strip()


def _product_title_query_from_message(message: str) -> str:
    if not message:
        return ""

    quoted_title = re.search(
        r"\bproduct\s+(?:named|called|titled)\s+['\"“”](.+?)['\"“”]",
        message or "",
        re.IGNORECASE,
    )
    if quoted_title:
        return _normalize_product_name(quoted_title.group(1))

    named_title = re.search(
        r"\bproduct\s+(?:named|called|titled)\s+(.+?)"
        r"(?=\s*[.!?;]|$)",
        message or "",
        re.IGNORECASE,
    )
    if named_title:
        return _normalize_product_name(named_title.group(1))

    # Pattern: "for <product>" (stopping before instruction clauses or punctuation)
    for_match = re.search(
        r"\b(?:for|on|about)\s+(?:(?:the|this|my)\s+)?([a-zA-Z0-9\s\-]+?)(?=\s*(?:\b(?:using|with|as|based on|show|review|do not|don'?t|without)\b|[.!?;]|$))",
        message,
        re.IGNORECASE,
    )
    if for_match:
        cand = for_match.group(1).strip()
        cand_norm = _normalize_product_name(cand)
        cand_tokens = [
            t for t in cand_norm.split()
            if t not in _PRODUCT_QUERY_WORDS and not t.isdigit()
        ]
        if cand_tokens:
            return " ".join(cand_tokens)

    value = _normalize_product_name(message)
    value = re.sub(r"\b(?:gid shopify product|shopify product id|product id)\b", " ", value)
    tokens = [
        token for token in value.split()
        if token not in _PRODUCT_QUERY_WORDS
        and not token.isdigit()
    ]
    return " ".join(tokens)


def match_products_by_name(products: list[dict], names: list[str]) -> list[dict]:
    """Resolve requested names only when the Shopify catalog match is unambiguous."""
    matches = []
    seen = set()
    for requested_name in names:
        query = _normalize_product_name(requested_name)
        if not query:
            continue
        exact = []
        partial = []
        query_tokens = query.split()
        for product in products:
            if not isinstance(product, dict) or not product.get("id"):
                continue
            title = _normalize_product_name(product.get("title"))
            if not title:
                continue
            if title == query:
                exact.append(product)
            elif (
                query in title
                or all(
                    any(title_token.startswith(query_token) for title_token in title.split())
                    for query_token in query_tokens
                )
            ):
                partial.append(product)
        candidates = exact if exact else partial
        unique = {
            str(item["id"]): item
            for item in candidates
            if str(item["id"]) not in seen
        }
        if len(unique) == 1:
            product_id, product = next(iter(unique.items()))
            seen.add(product_id)
            matches.append({
                "requested_name": requested_name,
                "product_id": product_id,
                "product_gid": product_id,
                "numeric_product_id": product_id.rstrip("/").split("/")[-1],
                "product_title": product.get("title") or "Untitled product",
                "product": product,
            })
        elif len(unique) > 1:
            matches.append({
                "requested_name": requested_name,
                "ambiguous": True,
                "matches": [
                    {
                        "product_id": str(item["id"]),
                        "product_gid": str(item["id"]),
                        "numeric_product_id": (
                            str(item["id"]).rstrip("/").split("/")[-1]
                        ),
                        "product_title": item.get("title") or "Untitled product",
                    }
                    for item in unique.values()
                ],
            })
        else:
            # Check for candidate suggestions based on token overlap
            suggestion_candidates = []
            if query_tokens:
                for product in products:
                    if not isinstance(product, dict) or not product.get("id"):
                        continue
                    p_title = _normalize_product_name(product.get("title"))
                    if not p_title:
                        continue
                    p_tokens = set(p_title.split())
                    overlap = [
                        qt for qt in query_tokens
                        if any(pt.startswith(qt) or qt.startswith(pt) for pt in p_tokens)
                    ]
                    if len(overlap) >= 1:
                        suggestion_candidates.append((len(overlap), product))
                suggestion_candidates.sort(key=lambda x: x[0], reverse=True)

            suggestion_products = [item[1] for item in suggestion_candidates[:5]]
            match_entry = {
                "requested_name": requested_name,
                "not_found": True,
                "lookup_status": "zero_matches",
            }
            if suggestion_products:
                match_entry["suggestions"] = [
                    {
                        "product_id": str(p["id"]),
                        "product_gid": str(p["id"]),
                        "numeric_product_id": str(p["id"]).rstrip("/").split("/")[-1],
                        "product_title": p.get("title") or "Untitled product",
                        "product": p,
                    }
                    for p in suggestion_products
                ]
            matches.append(match_entry)
    return matches


async def search_products_by_name(
    names: list[str],
    shopify_client,
    settings,
    message: str | None = None,
):
    product_search = getattr(shopify_client, "search_products_by_title", None)
    get_product = getattr(shopify_client, "get_product_by_id", None)

    if message:
        product_id_matches = re.findall(
        r"(?:\bgid://shopify/product/|"
        r"\b(?:(?:shopify\s+)?product\s+|numeric\s+)?id\s*[:#]?\s*)"
        r"(\d{6,})\b",
        message,
        re.IGNORECASE,
    )
        
        # Accept a numeric Shopify product ID at the start of a longer instruction.
        leading_product_id = re.match(r"^\s*(\d{6,})(?=\s|$)", message)
        if leading_product_id:
            product_id_matches.append(leading_product_id.group(1))

        # Continue supporting a message containing only the numeric product ID.
        standalone_product_id = re.fullmatch(r"\s*(\d{6,})\s*", message)
        if standalone_product_id:
            product_id_matches.append(standalone_product_id.group(1))
        if product_id_matches:
            logger.info(
                "Starting Shopify product ID lookup",
                extra={
                    "search_function": "search_products_by_name",
                    "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                },
            )
            results = []
            for requested_id in dict.fromkeys(product_id_matches):
                product = None
                if callable(get_product):
                    try:
                        product = await get_product(requested_id)
                    except ValueError:
                        pass
                    except httpx.HTTPError as exc:
                        logger.error(
                            "Shopify product ID lookup failed",
                            extra={
                                "search_function": "search_products_by_name",
                                "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                                "products_retrieved": len(results),
                                "matching_products": 0,
                                "graphql_errors": False,
                                "pagination_complete": False,
                            },
                        )
                        raise ShopifyProductSearchError(
                            "Shopify product lookup failed because the Shopify API could not be reached.",
                            error_type="network",
                        ) from exc
                    except RuntimeError as exc:
                        error_type = classify_shopify_search_error(str(exc))
                        graphql_errors = error_type == "graphql"
                        logger.error(
                            "Shopify product ID lookup failed",
                            extra={
                                "search_function": "search_products_by_name",
                                "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                                "products_retrieved": len(results),
                                "matching_products": 0,
                                "graphql_errors": graphql_errors,
                                "error_type": error_type,
                                "pagination_complete": False,
                            },
                        )
                        raise ShopifyProductSearchError(
                            (
                                "Shopify product lookup is missing required product permissions."
                                if error_type == "permissions"
                                else "Shopify authentication failed during product lookup."
                                if error_type == "authentication"
                                else "Shopify returned GraphQL errors during product lookup."
                                if graphql_errors
                                else "Shopify product lookup failed because the Shopify API returned an error."
                            ),
                            error_type=error_type,
                            graphql_errors=graphql_errors,
                        ) from exc
                else:
                    raise ShopifyProductSearchError(
                        "Shopify exact product lookup is unavailable.",
                        error_type="unavailable",
                    )

                if product:
                    product_gid = str(product["id"])
                    results.append({
                        "product_id": product_gid,
                        "product_gid": product_gid,
                        "numeric_product_id": (
                            product_gid.rstrip("/").split("/")[-1]
                        ),
                        "product_title": product.get("title") or "Untitled product",
                        "product": product,
                    })
                else:
                    results.append({
                        "requested_name": f"product ID {requested_id}",
                        "not_found": True,
                        "lookup_status": "zero_matches",
                    })
            logger.info(
                "Shopify product ID lookup completed",
                extra={
                    "search_function": "search_products_by_name",
                    "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                    "products_retrieved": len(results),
                    "matching_products": sum(
                        1 for item in results if item.get("product_id")
                    ),
                    "graphql_errors": False,
                    "pagination_complete": True,
                },
            )
            return results

    queries = list(names or [])
    if not queries and message:
        from app.agent.workflows.product_matcher import extract_explicit_product_names
        extracted = extract_explicit_product_names(message)
        if extracted:
            queries = extracted
        else:
            message_query = _product_title_query_from_message(message)
            if message_query:
                queries = [message_query]
    elif queries and message:
        # Preserve existing explicit queries
        pass

    # Clean queries to remove instruction words and clauses
    cleaned_queries = []
    for q in queries:
        q_str = str(q or "").strip()
        q_str = re.sub(
            r"\b(?:using|with|as|based on|where|which|from|show|review|upload|without|do not|don'?t|and do not)\b.*$",
            "",
            q_str,
            flags=re.IGNORECASE,
        ).strip()
        q_str = re.split(r"[.!?;\n]", q_str)[0].strip()
        q_tokens = [
            t for t in _normalize_product_name(q_str).split()
            if t not in _PRODUCT_QUERY_WORDS and not t.isdigit()
        ]
        if q_tokens:
            cleaned_queries.append(" ".join(q_tokens))
        elif q_str:
            cleaned_queries.append(q_str)
    queries = cleaned_queries

    if callable(product_search) and queries:
        matches = []
        seen_queries = set()
        products_retrieved = 0
        search_diagnostics = []
        for requested_name in queries:
            normalized_query = _normalize_product_name(requested_name)
            if not normalized_query or normalized_query in seen_queries:
                continue
            seen_queries.add(normalized_query)
            products = await product_search(requested_name)
            # If 0 products found and requested_name has multiple terms, try relaxed fallback search
            if not products and len(normalized_query.split()) > 1:
                q_terms = [t for t in normalized_query.split() if t not in _PRODUCT_QUERY_WORDS]
                if len(q_terms) >= 2:
                    relaxed_query = " ".join(q_terms[:2])
                    try:
                        products = await product_search(relaxed_query)
                    except Exception:
                        products = []
            products_retrieved += len(products)
            diagnostics = getattr(products, "diagnostics", {})
            search_diagnostics.append(diagnostics)
            try:
                matches.extend(match_products_by_name(products, [requested_name]))
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                logger.exception(
                    "Python could not match Shopify product search results",
                    extra={
                        "search_function": "search_products_by_name",
                        "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                        "requested_name": requested_name,
                        "products_retrieved": len(products),
                        "python_matches": 0,
                        "pagination_complete": (
                            getattr(products, "diagnostics", {})
                            .get("pagination_complete", False)
                        ),
                    },
                )
                raise ShopifyProductSearchError(
                    "Python could not safely match Shopify product search results.",
                    error_type="matching",
                ) from exc
            logger.info(
                "Python Shopify product title matching completed",
                extra={
                    "search_function": "search_products_by_name",
                    "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                    "requested_name": requested_name,
                    "graphql_search_query": diagnostics.get("graphql_search_queries"),
                    "product_status_scope": diagnostics.get("status_scope"),
                    "shopify_results": len(products),
                    "python_matches": sum(
                        len(item.get("matches", []))
                        if item.get("ambiguous")
                        else 1
                        for item in matches[-1:]
                        if item.get("product_id") or item.get("ambiguous")
                    ),
                    "pages_fetched": diagnostics.get("pages_fetched"),
                    "graphql_errors": diagnostics.get("graphql_errors", []),
                    "graphql_warnings": diagnostics.get("graphql_warnings", []),
                    "pagination_complete": diagnostics.get(
                        "pagination_complete",
                        True,
                    ),
                },
            )
        matched_products = sum(
            len(item.get("matches", []))
            if item.get("ambiguous")
            else 1
            for item in matches
            if item.get("product_id") or item.get("ambiguous")
        )
        logger.info(
            "Shopify product title matching completed",
            extra={
                "search_function": "search_products_by_name",
                "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                "products_retrieved": products_retrieved,
                "python_matches": matched_products,
                "graphql_search_query": [
                    query
                    for diagnostic in search_diagnostics
                    for query in diagnostic.get("graphql_search_queries", [])
                ],
                "product_status_scope": [
                    scope
                    for diagnostic in search_diagnostics
                    for scope in diagnostic.get("status_scope", [])
                ],
                "pages_fetched": sum(
                    diagnostic.get("pages_fetched", 0)
                    for diagnostic in search_diagnostics
                ),
                "graphql_errors": [
                    error
                    for diagnostic in search_diagnostics
                    for error in diagnostic.get("graphql_errors", [])
                ],
                "graphql_warnings": [
                    warning
                    for diagnostic in search_diagnostics
                    for warning in diagnostic.get("graphql_warnings", [])
                ],
                "pagination_complete": all(
                    diagnostic.get("pagination_complete", True)
                    for diagnostic in search_diagnostics
                ),
            },
        )
        return matches
    if callable(product_search):
        logger.warning(
            "Shopify product title search skipped because no title query was extracted",
            extra={
                "search_function": "search_products_by_name",
                "shop_domain": getattr(shopify_client, "shop_domain", "unknown"),
                "products_retrieved": 0,
                "matching_products": 0,
                "graphql_errors": False,
                "pagination_complete": False,
            },
        )
        return [{
            "requested_name": "",
            "lookup_status": "query_unavailable",
        }]

    raise ShopifyProductSearchError(
        "Shopify product title search is unavailable.",
        error_type="unavailable",
    )


async def run_product_audit(
    shopify_client,
    audit_collection,
    settings,
    progress_callback=None,
    application_id: str | None = None,
):
    scan_error = None
    try:
        scan = await shopify_client.scan_all_products(
            progress_callback=progress_callback,
        )
    except ShopifyProductScanError as exc:
        products = exc.products
        scan_metadata = exc.scan_metadata
        scan_error = str(exc)
    except Exception as exc:
        products = []
        scan_metadata = {"scan_complete": False, "pagination_complete": False}
        scan_error = f"Shopify product retrieval failed: {type(exc).__name__}"
    else:
        products = scan["products"]
        scan_metadata = scan["scan_metadata"]

    inspection_failed = False
    try:
        report = audit_products(products)
    except Exception as exc:
        inspection_failed = True
        report = {
            "total_products": len(products),
            "issues_count": 0,
            "products_without_issues": 0,
            "results": [],
        }
        scan_error = scan_error or f"Catalog audit processing failed: {type(exc).__name__}"

    report.update(scan_metadata)
    report["scanned_count"] = len(products)
    if scan_error:
        report["scan_complete"] = False
        report["scan_error"] = scan_error

    scan_complete = report.get("scan_complete") is True
    issues_count = int(report.get("issues_count") or 0)
    if inspection_failed or (scan_error and len(products) == 0):
        audit_status = "failed"
    elif len(products) > 0 and (scan_error or not scan_complete):
        audit_status = "partial"
    elif len(products) == 0 and scan_complete and not scan_error:
        audit_status = "empty_catalog"
    elif len(products) > 0 and scan_complete and issues_count == 0:
        audit_status = "completed_with_no_issues"
    elif len(products) > 0 and scan_complete:
        audit_status = "completed"
    else:
        audit_status = "failed"

    report["audit_status"] = audit_status
    report["scan_status"] = (
        "complete"
        if audit_status in {"completed", "completed_with_no_issues", "empty_catalog"}
        else audit_status
    )
    if audit_status in {"failed", "empty_catalog"}:
        report["catalog_health_score"] = None
        report["health_score"] = None
    report["created_at"] = datetime.now(timezone.utc)
    resolved_store = getattr(shopify_client, "shop_domain", None) or settings.SHOPIFY_STORE_DOMAIN
    saved_report = {
        **report,
        "record_type": "catalog_audit",
        "store": resolved_store,
    }
    if application_id is not None:
        saved_report["application_id"] = str(application_id).strip()
    result = audit_collection.insert_one(saved_report)
    report["audit_id"] = str(result.inserted_id)
    return report


async def get_product_readiness(product_id: str, shopify_client):
    product = await shopify_client.get_product_by_id(product_id)
    return audit_product(product)


async def get_product_details(product_id: str, shopify_client):
    product = await shopify_client.get_product_by_id(product_id)
    product_gid = str(product["id"])
    product_details = {
        **product,
        "product_gid": product_gid,
        "numeric_product_id": product_gid.rstrip("/").split("/")[-1],
    }
    return {
        "product": product_details,
        "readiness": audit_product(product),
    }


async def get_product_suggestions(product_id: str, shopify_client):
    product = await shopify_client.get_product_by_id(product_id)
    audit = audit_product(product)
    suggestions = await generate_product_suggestions(product)
    return {
        "product_id": product["id"],
        "product_title": product["title"],
        "audit": audit,
        "suggestions": suggestions,
    }
