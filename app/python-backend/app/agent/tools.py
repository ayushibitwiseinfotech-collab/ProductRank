from app.agent.service import (
    run_product_audit,
    get_product_details,
    get_product_suggestions,
    create_description_proposal,
)


async def audit_catalog_tool(
    progress_callback=None,
    *,
    shopify_client=None,
    application_id=None,
):
    """Inspect the Shopify product catalog for the authenticated store."""
    return await run_product_audit(
        progress_callback=progress_callback,
        shopify_client=shopify_client,
        application_id=application_id,
    )


async def inspect_product_tool(product_id: str, *, shopify_client=None):
    """Return Shopify product details and its readiness assessment."""
    return await get_product_details(product_id, shopify_client=shopify_client)


async def get_suggestions_tool(product_id: str, *, shopify_client=None):
    """Generate AI improvement suggestions for one product."""
    return await get_product_suggestions(product_id, shopify_client=shopify_client)


async def prepare_proposal_tool(
    product_id: str,
    *,
    shopify_client=None,
    shop_domain=None,
    application_id=None,
):
    """Prepare a proposal without updating Shopify."""
    return await create_description_proposal(
        product_id,
        application_id=application_id,
        shopify_client=shopify_client,
        shop_domain=shop_domain,
    )
