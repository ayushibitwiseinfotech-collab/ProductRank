
import asyncio
import ipaddress
import json
import re
import socket
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx

from app.agent.ai_providers.provider_manager import get_provider_manager
from app.agent.ai_providers.provider_errors import ProviderGenerationError
from app.core.config import settings


# --------------------------------------------------
# WEBSITE SOURCE INSPECTION
# --------------------------------------------------

class PageTextParser(HTMLParser):
    """Extract readable text from HTML pages."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip_content = False

    def handle_starttag(self, tag, attrs):
        if tag.lower() in ("script", "style", "noscript", "svg"):
            self.skip_content = True

    def handle_endtag(self, tag):
        if tag.lower() in ("script", "style", "noscript", "svg"):
            self.skip_content = False

    def handle_data(self, data):
        if not self.skip_content:
            text = data.strip()

            if text:
                self.parts.append(text)


def _is_safe_public_url(url):
    """
    Reject local, private and non-standard destinations.

    Note: DNS validation alone does not fully prevent DNS
    rebinding. Production deployment should also enforce
    outbound network restrictions.
    """

    try:
        parsed = urlparse(url)

        if parsed.scheme not in ("http", "https"):
            return False

        if not parsed.hostname:
            return False

        if parsed.username or parsed.password:
            return False

        if parsed.port not in (None, 80, 443):
            return False

        hostname = parsed.hostname.lower()

        if (
            hostname == "localhost"
            or hostname.endswith(".localhost")
            or hostname.endswith(".local")
        ):
            return False

        addresses = socket.getaddrinfo(
            hostname,
            parsed.port or (
                443 if parsed.scheme == "https" else 80
            ),
            type=socket.SOCK_STREAM,
        )

        if not addresses:
            return False

        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])

            if not ip.is_global:
                return False

        return True

    except (ValueError, OSError, socket.gaierror):
        return False


async def _inspect_source_page(source):
    """Fetch and extract text from one public research source."""

    url = source.get("url", "")

    result = {
        **source,
        "fetch_status": "unavailable",
        "page_content": "",
    }

    if not isinstance(url, str):
        result["fetch_status"] = "blocked"
        return result

    if not _is_safe_public_url(url):
        result["fetch_status"] = "blocked"
        return result

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=False,
            trust_env=False,
            headers={
                "User-Agent": "ShopifyCommerceReadinessAgent/1.0"
            },
        ) as http_client:

            response = await http_client.get(url)

        if response.status_code != 200:
            return result

        content_type = response.headers.get(
            "content-type", ""
        ).lower()

        if "text/html" not in content_type:
            return result

        parser = PageTextParser()
        parser.feed(response.text)

        page_text = " ".join(parser.parts)

        result["page_content"] = page_text[:12000]

        result["fetch_status"] = (
            "inspected"
            if result["page_content"]
            else "empty"
        )

    except (httpx.HTTPError, ValueError):
        pass

    return result


async def inspect_research_sources(sources):
    """
    Inspect research source webpages.

    Returns source dictionaries containing:
    - title
    - url
    - fetch_status
    - page_content
    """

    if not isinstance(sources, list):
        return []

    results = await asyncio.gather(
        *[
            _inspect_source_page(source)
            for source in sources
            if isinstance(source, dict)
        ]
    )

    return results


# --------------------------------------------------
# EXTRACT GOOGLE SEARCH SOURCES
# --------------------------------------------------

def _extract_sources(response):
    sources = []

    candidates = getattr(response, "candidates", None) or []

    if not candidates:
        return sources

    metadata = getattr(
        candidates[0],
        "grounding_metadata",
        None,
    )

    if not metadata:
        return sources

    chunks = getattr(
        metadata,
        "grounding_chunks",
        None,
    ) or []

    for chunk in chunks:

        web_source = getattr(chunk, "web", None)

        if not web_source:
            continue

        url = getattr(web_source, "uri", None)
        title = getattr(web_source, "title", None)

        if url and url.startswith(("https://", "http://")):

            sources.append({
                "title": title or "Untitled source",
                "url": url,
            })

    unique_sources = []
    seen_urls = set()

    for source in sources:

        if source["url"] not in seen_urls:

            seen_urls.add(source["url"])
            unique_sources.append(source)

    return unique_sources


# --------------------------------------------------
# GEMINI REQUEST WITH TEMPORARY ERROR RETRIES
# --------------------------------------------------

def _generate_with_retry(prompt, use_google_search=False):
    from app.services.ai_usage_service import ai_usage_scope

    with ai_usage_scope(sub_feature="Evidence & Tag Research"):
        return get_provider_manager().generate_gemini_research(
            prompt,
            use_google_search=use_google_search,
        )


# --------------------------------------------------
# PRODUCT RESEARCH
# --------------------------------------------------

def _research_product(product_facts):
    from app.agent.system_instructions import build_research_instructions

    prompt = build_research_instructions(product_facts)

    try:

        # FIRST: Google Search grounded research.
        response = _generate_with_retry(
            prompt,
            use_google_search=True,
        )

        raw_text = (getattr(response, "text", None) or "").strip()
        report = {}
        try:
            start = raw_text.find("{")
            end = raw_text.rfind("}")
            if start != -1 and end != -1:
                report = json.loads(raw_text[start:end + 1])
        except (json.JSONDecodeError, TypeError):
            report = {}
        return {
            "research_summary": (
                report.get("research_summary")
                if isinstance(report.get("research_summary"), str)
                else raw_text
            ),
            "keywords": report.get("keywords") if isinstance(report.get("keywords"), list) else [],
            "metrics": {
                "search_volume": "unavailable",
                "keyword_difficulty": "unavailable",
                "trend_statistics": "unavailable",
                "competitor_rankings": "unavailable",
            },
            "research_timestamp": datetime.now(timezone.utc).isoformat(),
            "sources": _extract_sources(response),
            "research_model": (
                getattr(response, "model_version", None)
                or settings.GEMINI_MODEL
            ),
            "research_status": "completed",
        }

    except Exception as exc:

        error_message = str(exc).upper()

        quota_error = (
            isinstance(exc, ProviderGenerationError)
            and exc.quota_exhausted
        ) or (
            not isinstance(exc, ProviderGenerationError)
            and (
                "exceeded your current quota" in error_message.lower()
                or "quota exceeded" in error_message.lower()
            )
        )

        # Only fall back when Google Search quota is exhausted.
        if not quota_error:
            raise

        print(
            "Google Search grounding quota exceeded. "
            "Trying normal Gemini generation without web research."
        )

        # SECOND: Normal Gemini generation using Shopify data.
        fallback_prompt = prompt.replace(
            "Research this exact product using Google Search.",
            (
                "Analyze the Shopify product data provided below. "
                "You do not have external web search access."
            ),
        ).replace(
            "Only state facts that have support from the search results.",
            (
                "Only state facts directly supported by the supplied "
                "Shopify product data. Clearly label missing information "
                "as unverified. Do not invent specifications or sources."
            ),
        )

        fallback_response = _generate_with_retry(
            fallback_prompt,
            use_google_search=False,
        )

        return {
            "research_summary": fallback_response.text,
            "keywords": [],
            "metrics": {
                "search_volume": "unavailable",
                "keyword_difficulty": "unavailable",
                "trend_statistics": "unavailable",
                "competitor_rankings": "unavailable",
            },
            "research_timestamp": datetime.now(timezone.utc).isoformat(),
            "sources": [],
            "research_model": (
                getattr(fallback_response, "model_version", None)
                or settings.GEMINI_MODEL
            ),
            "research_status": "fallback_no_external_research",
            "research_note": (
                "Google Search grounding was unavailable because "
                "of a Gemini quota limit. This report uses Shopify "
                "product data only and has no external web sources."
            ),
        }


# --------------------------------------------------
# ASYNC RESEARCH FUNCTION
# --------------------------------------------------
async def research_product(product_facts):
    research = await asyncio.to_thread(
        _research_product,
        product_facts,
    )

    if (
        research.get("research_status") == "completed"
        and research.get("sources")
    ):
        research["sources"] = await inspect_research_sources(
            research["sources"]
        )

    return research


_PRICE_PATTERN = re.compile(
    r"(?<![\w.])(?P<currency>USD|CAD|AUD|NZD|EUR|GBP|[$€£])?\s*"
    r"(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?![\d.])",
    re.IGNORECASE,
)


def _price_mentions(value):
    mentions = []
    for match in _PRICE_PATTERN.finditer(str(value or "")):
        try:
            amount = Decimal(match.group("amount").replace(",", ""))
        except InvalidOperation:
            continue
        currency = (match.group("currency") or "").upper()
        mentions.append((currency, amount))
    return mentions


def _pricing_source_url(url):
    return str(url or "").strip().rstrip("/").casefold()


def _verified_competitor_prices(competitor_prices, sources):
    inspected_sources = {
        _pricing_source_url(source.get("url")): str(source.get("page_content") or "")
        for source in sources
        if isinstance(source, dict)
        and source.get("fetch_status") == "inspected"
        and source.get("page_content")
        and source.get("url")
    }
    verified = []
    for item in competitor_prices:
        if not isinstance(item, dict):
            continue
        page_content = inspected_sources.get(_pricing_source_url(item.get("url")))
        listed_prices = _price_mentions(item.get("price"))
        page_prices = _price_mentions(page_content)
        if not page_content or not listed_prices:
            continue
        if not any(
            listed_amount == page_amount
            and (not listed_currency or not page_currency or listed_currency == page_currency)
            for listed_currency, listed_amount in listed_prices
            for page_currency, page_amount in page_prices
        ):
            continue
        verified.append(item)
    return verified


def _observed_competitor_range(competitor_prices):
    prices = [
        mention
        for item in competitor_prices
        for mention in _price_mentions(item.get("price"))
    ]
    currencies = {currency for currency, _ in prices}
    if not prices or len(currencies) != 1:
        return "unavailable", None

    currency = next(iter(currencies))
    amounts = [amount for _, amount in prices]
    minimum, maximum = min(amounts), max(amounts)
    prefix = f"{currency} " if currency and currency not in {"$", "€", "£"} else currency
    observed_range = (
        f"{prefix}{minimum:.2f} - {prefix}{maximum:.2f}"
        if minimum != maximum
        else f"{prefix}{minimum:.2f}"
    )
    return observed_range, (currency, minimum, maximum)


def _suggested_range_is_evidence_bounded(value, observed):
    if not observed:
        return False
    currency, minimum, maximum = observed
    suggestions = _price_mentions(value)
    if not suggestions or any(
        amount < minimum
        or amount > maximum
        or (suggestion_currency and currency and suggestion_currency != currency)
        for suggestion_currency, amount in suggestions
    ):
        return False
    return True


def _research_product_pricing_sync(product_facts):
    from datetime import datetime, timezone
    from app.agent.system_instructions import build_price_research_instructions

    prompt = build_price_research_instructions(product_facts)
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        response = _generate_with_retry(prompt, use_google_search=True)
        raw_text = (getattr(response, "text", None) or "").strip()
        parsed = {}
        try:
            start = raw_text.find("{")
            end = raw_text.rfind("}")
            if start != -1 and end != -1:
                parsed = json.loads(raw_text[start:end + 1])
        except Exception:
            parsed = {}
        return {
            "research_status": "completed",
            "research_timestamp": now_iso,
            "sources": _extract_sources(response),
            "competitor_prices": parsed.get("competitor_prices") or [],
            "competitor_price_range": parsed.get("competitor_price_range") or "unavailable",
            "suggested_price_range": parsed.get("suggested_price_range") or "unavailable",
            "market_positioning": parsed.get("market_positioning") or "unavailable",
            "pricing_opportunities": parsed.get("pricing_opportunities") or [],
            "research_summary": parsed.get("summary") or raw_text,
        }
    except Exception:
        return {
            "research_status": "fallback_no_external_research",
            "research_timestamp": now_iso,
            "sources": [],
            "competitor_prices": [],
            "metrics": {
                "search_volume": "unavailable",
                "keyword_difficulty": "unavailable",
                "trend_statistics": "unavailable",
                "competitor_rankings": "unavailable",
            },
            "competitor_prices": [],
            "competitor_price_range": "unavailable",
            "suggested_price_range": "unavailable",
            "market_positioning": "unavailable",
            "pricing_opportunities": [],
            "research_summary": (
                "External competitor price research was unavailable; "
                "displaying current Shopify price only."
            ),
        }


async def research_product_pricing(product_facts):
    pricing = await asyncio.to_thread(_research_product_pricing_sync, product_facts)
    if pricing.get("research_status") == "completed":
        pricing["sources"] = await inspect_research_sources(
            pricing.get("sources") or []
        )
        verified_prices = _verified_competitor_prices(
            pricing.get("competitor_prices") or [],
            pricing["sources"],
        )
        observed_range, observed_values = _observed_competitor_range(verified_prices)
        pricing["competitor_prices"] = verified_prices
        pricing["competitor_price_range"] = observed_range
        if not _suggested_range_is_evidence_bounded(
            pricing.get("suggested_price_range"),
            observed_values,
        ):
            pricing["suggested_price_range"] = "unavailable"
        if not verified_prices:
            pricing["market_positioning"] = "unavailable"
            pricing["pricing_opportunities"] = []
            pricing["research_summary"] = (
                "No comparable competitor prices could be verified from inspected source pages."
            )
    return pricing
