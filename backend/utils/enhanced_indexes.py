"""
NT Commerce v16 - Enhanced Modules Indexes
Creates ALL indexes for Sections 1-30
"""
from utils.enhanced_products_indexes import create_enhanced_products_indexes
from utils.enhanced_orders_indexes import create_enhanced_orders_indexes
from utils.enhanced_shipping_indexes import create_enhanced_shipping_indexes
from utils.enhanced_channels_indexes import create_enhanced_channels_indexes
from utils.enhanced_leads_indexes import create_enhanced_leads_indexes
from utils.enhanced_promotions_indexes import create_enhanced_promotions_indexes
from utils.enhanced_content_indexes import create_enhanced_content_indexes
from utils.enhanced_customers_indexes import create_enhanced_customers_indexes
from utils.enhanced_notifications_indexes import create_enhanced_notifications_indexes
from utils.enhanced_reviews_indexes import create_enhanced_reviews_indexes
from utils.enhanced_inventory_indexes import create_enhanced_inventory_indexes
from utils.enhanced_financial_indexes import create_financial_indexes
from utils.enhanced_remaining_indexes import create_enhanced_remaining_indexes
from utils.kitchen_recipes_indexes import create_kitchen_recipes_indexes  # p660/F12


async def create_all_enhanced_indexes(db):
    """Create all indexes for enhanced modules."""
    products_results = await create_enhanced_products_indexes(db)
    orders_results = await create_enhanced_orders_indexes(db)
    shipping_results = await create_enhanced_shipping_indexes(db)
    channels_results = await create_enhanced_channels_indexes(db)
    leads_results = await create_enhanced_leads_indexes(db)
    promotions_results = await create_enhanced_promotions_indexes(db)
    content_results = await create_enhanced_content_indexes(db)
    customers_results = await create_enhanced_customers_indexes(db)
    notifications_results = await create_enhanced_notifications_indexes(db)
    reviews_results = await create_enhanced_reviews_indexes(db)
    inventory_results = await create_enhanced_inventory_indexes(db)
    financial_results = await create_financial_indexes(db)
    remaining_results = await create_enhanced_remaining_indexes(db)
    kitchen_results = await create_kitchen_recipes_indexes(db)  # p660/F12
    return {
        "products": products_results, "orders": orders_results,
        "customers": customers_results, "shipping": shipping_results,
        "channels": channels_results, "leads": leads_results,
        "promotions": promotions_results, "content": content_results,
        "notifications": notifications_results, "reviews": reviews_results,
        "inventory": inventory_results, "financial": financial_results,
        "remaining": remaining_results,
        "kitchen_recipes": kitchen_results,  # p660/F12
    }
