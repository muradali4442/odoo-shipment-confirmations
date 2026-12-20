import csv
import io
import re

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class ShipmentReceipt(models.Model):
    _name = "stock.shipment.receipt"
    _description = "Applied warehouse shipment confirmation"
    _rec_name = "reference"

    reference = fields.Char(required=True)
    picking_id = fields.Many2one("stock.picking", required=True, ondelete="restrict")
    company_id = fields.Many2one(related="picking_id.company_id", store=True)
    quantities = fields.Json(required=True)

    _unique_reference = models.Constraint("UNIQUE(company_id, reference)", "Shipment reference already applied.")
    _unique_delivery = models.Constraint("UNIQUE(picking_id)", "Delivery already confirmed.")


class ShipmentImport(models.TransientModel):
    _name = "stock.shipment.import"
    _description = "Review warehouse shipment confirmation"

    picking_id = fields.Many2one("stock.picking", required=True, readonly=True)
    upload = fields.Binary(string="Confirmation CSV", required=True, attachment=False)
    filename = fields.Char()
    preview = fields.Text(compute="_compute_preview")
    can_apply = fields.Boolean(compute="_compute_preview")

    def _parse(self, picking):
        raw = self.upload.content
        if not raw or len(raw) > 1024 * 1024:
            raise UserError(self.env._("Choose a nonempty CSV of at most 1 MiB."))
        if b"\x00" in raw:
            raise UserError(self.env._("The CSV contains a null character."))
        quantities = {}
        reference = None
        try:
            rows = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
            if next(rows, []) != ["shipment_ref", "delivery_ref", "sku", "ordered_qty", "shipped_qty"]:
                raise UserError(self.env._("Expected header: shipment_ref,delivery_ref,sku,ordered_qty,shipped_qty."))
            for row in rows:
                if len(row) != 5:
                    raise UserError(self.env._("CSV line %s must have five columns.", rows.line_num))
                ref, delivery, sku, demand, shipped = (cell.strip() for cell in row)
                if not 1 <= len(ref) <= 128 or not sku or delivery != picking.name or (reference and ref != reference):
                    raise UserError(self.env._("Check shipment reference, delivery and SKU on line %s.", rows.line_num))
                if sku in quantities:
                    raise UserError(self.env._("SKU %s occurs twice in the file.", sku))
                if not all(re.fullmatch(r"[0-9]{1,9}", n) for n in (demand, shipped)):
                    raise UserError(self.env._("Use nonnegative whole-unit quantities for SKU %s.", sku))
                quantities[sku] = [int(demand), int(shipped)]
                reference = ref
        except (UnicodeDecodeError, csv.Error) as error:
            raise UserError(self.env._("Upload a valid UTF-8 comma-separated CSV.")) from error
        if not any(sent for _, sent in quantities.values()):
            raise UserError(self.env._("The confirmation must ship at least one unit."))
        return reference, quantities

    def _plan(self, picking):
        picking.ensure_one().check_access("write")
        if not self.env.user.has_group("stock.group_stock_manager"):
            raise AccessError(self.env._("Only inventory administrators can import shipments."))
        if picking.picking_type_code != "outgoing" or picking.location_dest_id.usage != "customer":
            raise UserError(self.env._("Choose an outgoing delivery to a customer."))
        reference, quantities = self._parse(picking)
        receipt = self.env["stock.shipment.receipt"].search([
            ("company_id", "=", picking.company_id.id), ("reference", "=", reference),
        ], limit=1)
        if receipt:
            if receipt.picking_id != picking or receipt.quantities != quantities or picking.state != "done":
                raise UserError(self.env._("This shipment reference was used for different delivery data."))
            return receipt.reference, quantities, []
        if picking.state != "assigned":
            raise UserError(self.env._("The delivery must be Ready before a new confirmation can be applied."))

        units = self.env.ref("uom.product_uom_unit")
        moves = picking.move_ids.filtered(lambda m: m.state not in ("done", "cancel"))
        by_sku = {}
        for move in moves:
            sku = move.product_id.default_code
            if not sku or sku in by_sku:
                raise UserError(self.env._("Every open move needs a distinct internal reference."))
            if (move.uom_id != units or move.product_id.uom_id != units or move.product_id.store_by != "quantity"
                    or move.picked
                    or any(line.package_id or line.result_package_id or line.owner_id for line in move.move_line_ids)):
                raise UserError(self.env._("SKU %s needs manual processing. Use ordinary, unpackaged, unpicked stock in Units.", sku))
            by_sku[sku] = move
        unknown = quantities.keys() - by_sku.keys()
        if unknown:
            raise UserError(self.env._("Unknown SKU on this delivery: %s", ", ".join(sorted(unknown))))
        missing = by_sku.keys() - quantities.keys()
        if missing:
            raise UserError(self.env._("Include every delivery SKU, even if it shipped zero: %s", ", ".join(sorted(missing))))
        plan = []
        for sku, (ordered, shipped) in quantities.items():
            move = by_sku[sku]
            if ordered != move.product_uom_qty or shipped > ordered or shipped > move.quantity:
                raise UserError(self.env._("Check ordered, shipped and reserved quantities for SKU %s.", sku))
            if shipped < ordered and picking.picking_type_id.create_backorder == "never":
                raise UserError(self.env._("This operation type does not allow backorders. Review the partial shipment manually."))
            plan.append((move, shipped))
        return reference, quantities, plan

    @api.depends("upload", "picking_id")
    def _compute_preview(self):
        for wizard in self:
            wizard.preview = False
            wizard.can_apply = False
            if not wizard.upload or not wizard.picking_id:
                continue
            try:
                reference, quantities, plan = wizard._plan(wizard.picking_id)
            except UserError as error:
                wizard.preview = str(error)
            else:
                wizard.can_apply = True
                wizard.preview = "\n".join(
                    self.env._("%(sku)s: %(ordered)s ordered · %(sent)s shipped · %(left)s remaining",
                               sku=sku, ordered=ordered, sent=sent, left=ordered - sent)
                    for sku, (ordered, sent) in quantities.items()
                ) if plan else self.env._("Shipment %s has already been applied. Open the original delivery.", reference)

    def action_apply(self):
        self.ensure_one().check_access("write")
        # Only the reviewer's identity and selected companies carry into native stock validation.
        wizard = self.with_context({}, allowed_company_ids=self.env.companies.ids, lang=self.env.lang)
        picking = wizard.picking_id
        picking.check_access("write")
        picking.lock_for_update()
        reference, quantities, plan = wizard._plan(picking)
        if plan:
            try:
                with self.env.cr.savepoint():
                    # The receipt and stock moves commit together. The unique reference also
                    # serializes competing imports targeting different deliveries.
                    wizard.env["stock.shipment.receipt"].sudo().create({
                        "reference": reference, "picking_id": picking.id, "quantities": quantities,
                    })
                    for move, shipped in plan:
                        move.quantity = shipped
                    # The review explicitly asks the manager to backorder the balance.
                    result = picking.with_context(skip_backorder=True).button_validate()
                    if picking.state != "done":
                        raise UserError(self.env._("Odoo requires another validation step. Process this delivery manually."))
                    picking._message_log(body=self.env._("Warehouse shipment %s applied.", reference))
                    if isinstance(result, dict):
                        return result
            except UniqueViolation:
                raise UserError(self.env._("Another import already used this delivery or shipment reference. Reopen it and retry.")) from None
        return {"type": "ir.actions.act_window", "res_model": "stock.picking", "res_id": picking.id,
                "view_mode": "form", "target": "current"}
