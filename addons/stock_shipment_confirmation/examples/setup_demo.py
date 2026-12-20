"""Run once in Odoo shell on the demo database, with Sales and Inventory installed."""
from odoo import Command


def prepare(env):
    existing = env.ref("__import__.shipment_confirm_demo_order", raise_if_not_found=False)
    if existing:
        return existing

    sku = "DEMO-OFFICE-CHAIR"
    reference = "WH/OUT/DEMO-CHAIRS"
    if env["product.product"].with_context(active_test=False).search_count([("default_code", "=", sku)]) or env["stock.picking"].search_count([("name", "=", reference)]):
        raise ValueError("The sample SKU or delivery reference is already in use. Choose a fresh demo database.")
    warehouse = env["stock.warehouse"].search([
        ("company_id", "=", env.company.id), ("delivery_steps", "=", "ship_only"),
        ("out_type_id.create_backorder", "!=", "never"),
    ], limit=1)
    if not warehouse:
        raise ValueError("The example needs a one-step warehouse that allows backorders.")
    customer = env["res.partner"].create({"name": "Fictional Office Furniture Buyer"})
    product = env["product.product"].create({
        "name": "Sample office chair", "default_code": sku, "is_storable": True,
    })
    env["stock.quant"]._update_available_quantity(product, warehouse.lot_stock_id, 10)
    order = env["sale.order"].create({
        "partner_id": customer.id, "warehouse_id": warehouse.id,
        "order_line": [Command.create({"product_id": product.id, "product_uom_qty": 10, "price_unit": 25})],
    })
    order.action_confirm()
    delivery = order.picking_ids.ensure_one()
    delivery.name = reference
    delivery.action_assign()
    if delivery.state != "assigned":
        raise ValueError("The ten example chairs could not be reserved.")
    env["ir.model.data"].create({
        "module": "__import__", "name": "shipment_confirm_demo_order", "model": order._name,
        "res_id": order.id, "noupdate": True,
    })
    return order


order = prepare(env)
env.cr.commit()
print(f"Sales order {order.name} · Open Inventory > Operations > Deliveries and search WH/OUT/DEMO-CHAIRS")
